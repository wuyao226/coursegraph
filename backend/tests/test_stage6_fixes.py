"""阶段六顺手修的几处缺陷的回归测试。

它们都不在阶段六的任务清单里，是通读代码或写路由测试时撞见的：
- 设置中心保存不落库（请求不带 decay_days 时其余字段被静默丢弃）；
- 追问轮判分对着第一题打分；
- XMind 嵌图宽高比失真；
- 急救清单空态误报「全部已掌握」。
"""
import io
import json
import zipfile

from app.models.entities import (
    Course,
    KnowledgeNode,
    MasteryState,
    QuizMessage,
    QuizSession,
)
from app.schemas.pipeline import QuizJudge
from app.services import tutor


# ---------- 设置中心：保存必须落库 ----------

def test_settings_put_persists_without_decay_days(isolated_app):
    """decay_days 省略 = 不修改，但其余字段必须照常保存（曾被提交前的 refresh 冲掉）。"""
    c, S = isolated_app
    body = {
        "base_url": "https://api.example.test/v1", "api_key": "sk-test-123",
        "model_strong": "S-NEW", "model_flash": "F-NEW", "model_vision": "none",
        "routing_mode": "local_only", "local_vlm_url": "http://127.0.0.1:11434",
        "local_vlm_model": "qwen2.5vl:3b", "local_text_model": "qwen2.5:3b", "deidentify": False,
    }
    r = c.put("/api/settings", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["routing_mode"] == "local_only" and out["deidentify"] is False
    assert out["effective"]["base_url"] == body["base_url"]
    assert out["effective"]["model_strong"] == "S-NEW" and out["effective"]["model_flash"] == "F-NEW"
    assert out["effective"]["model_vision"] == ""            # none = 关闭云端视觉模型
    assert out["effective"]["local_vlm_model"] == "qwen2.5vl:3b"
    assert out["api_key_set"] and "api_key" not in out          # 只回「是否已配置」，不回显密钥
    # 衰减天数未被这条请求改动（仍是 env 默认）
    from app.core.config import settings as env_settings

    assert out["decay_days"] == env_settings.decay_days

    db = S()
    from app.models.entities import AppSettings

    row = db.get(AppSettings, 1)
    assert row.routing_mode == "local_only" and row.model_strong == "S-NEW"
    assert row.api_key == "sk-test-123" and row.decay_days in (0, None)  # 没被改动
    db.close()

    # 带 decay_days 的保存两条路都通
    r = c.put("/api/settings", json={**body, "api_key": "", "decay_days": 3})
    assert r.status_code == 200 and r.json()["decay_days"] == 3
    assert r.json()["effective"]["model_strong"] == "S-NEW"  # 留空 = 保持不变
    assert r.json()["routing_mode"] == "local_only"


# ---------- 费曼抽查：追问轮对着追问判分 ----------

async def test_followup_round_is_judged_against_latest_question(db, monkeypatch):
    course = Course(id="c-tutor", name="计算机网络", data_dir="/nonexistent")
    node = KnowledgeNode(course_id=course.id, title="TCP三次握手", kind="point", content="", sources=[])
    db.add_all([course, node])
    db.flush()
    session = QuizSession(node_id=node.id, status="active")
    db.add_all([MasteryState(node_id=node.id), session])
    db.flush()
    for role, content in (
        ("assistant", "为什么不能两次握手？"),
        ("user", "因为会建立无效连接。"),
        ("judge", "partial"),
        ("assistant", "资源浪费的具体后果是什么？"),  # 第一轮答错后的追问
    ):
        db.add(QuizMessage(session_id=session.id, role=role, content=content))
    db.commit()

    prompts: list[str] = []

    async def fake_chat_json(db_, role, system, user, schema, **kw):
        prompts.append(user)
        return QuizJudge(points=1, terms=1, logic=1, verdict="partial")

    monkeypatch.setattr(tutor, "chat_json", fake_chat_json)
    monkeypatch.setattr(tutor, "_textbook_excerpt", lambda *a, **k: "（教材原文）")
    result = await tutor.judge_answer(db, course, node, session, "服务端会一直等待，白白占用资源。")

    assert result["total"] == 3 and len(prompts) == 1
    assert "题目：资源浪费的具体后果是什么？" in prompts[0]   # 对着追问判分
    assert "为什么不能两次握手" not in prompts[0].split("学生回答")[0]


# ---------- XMind 嵌图：等比缩放 ----------

def test_fit_image_size_keeps_aspect_ratio():
    from app.export.xmind import IMAGE_MAX_BOX, fit_image_size

    assert fit_image_size(1440, 900) == {"width": 450, "height": 281}      # 宽图：等比缩小
    assert fit_image_size(300, 1200) == {"width": 112, "height": 450}      # 高图：按高度封顶
    assert fit_image_size(300, 200) == {"width": 300, "height": 200}       # 小图：只缩不放
    assert fit_image_size(IMAGE_MAX_BOX, IMAGE_MAX_BOX) == {"width": 450, "height": 450}
    assert fit_image_size(None, None) == {"width": 300, "height": 200}     # 缺尺寸：保守默认
    assert fit_image_size(0, 100) == {"width": 300, "height": 200}


def test_xmind_embeds_wide_figure_undistorted(db, tmp_path):
    from app.export.xmind import build_xmind

    # 图要真的在磁盘上才会被引用：content.json 的 xap: 引用、manifest 的条目、包里的文件三者一致
    # （图文件不在了就不引用，不留一个 XMind 打开时找不到的资源）
    from PIL import Image

    (tmp_path / "resources").mkdir(parents=True)
    Image.new("RGB", (60, 40), "teal").save(tmp_path / "resources" / "ppt_p05_fig1.png")
    course = Course(id="c-xmind", name="计算机网络", chapter="第3章", data_dir=str(tmp_path))
    chapter = KnowledgeNode(course_id=course.id, title="第3章", kind="chapter")
    db.add_all([course, chapter])
    db.flush()
    db.add(KnowledgeNode(
        course_id=course.id, parent_id=chapter.id, title="握手流程图", kind="figure",
        image={"src": "resources/ppt_p05_fig1.png", "width": 1440, "height": 900},
        sources=[{"type": "ppt", "ppt_page": 5}],
    ))
    db.commit()
    with zipfile.ZipFile(io.BytesIO(build_xmind(db, course))) as zf:
        content = json.loads(zf.read("content.json"))
        manifest = json.loads(zf.read("manifest.json"))
        packed = zf.read("resources/ppt_p05_fig1.png")
    # 只有一章：章就是中心主题，图节点是它的直接子节点
    image = content[0]["rootTopic"]["children"]["attached"][0]["image"]
    assert image["src"] == "xap:resources/ppt_p05_fig1.png"
    assert image["width"] == 450 and image["height"] == 281   # 原先是 450×900（被压扁）
    assert "resources/ppt_p05_fig1.png" in manifest["file-entries"]
    assert packed == (tmp_path / "resources" / "ppt_p05_fig1.png").read_bytes()   # 图片真的进了包


# ---------- 急救清单：只收红黄，空态不说「全部已掌握」 ----------

def test_cram_lists_only_quizzed_weak_points(isolated_app):
    c, S = isolated_app
    course = c.post("/api/courses", json={"name": "急救清单"}).json()
    db = S()
    chapter = KnowledgeNode(course_id=course["id"], title="第3章", kind="chapter")
    db.add(chapter)
    db.flush()
    for title, state in (("未学的知识点", "unseen"), ("答错的知识点", "weak"), ("半对的知识点", "reviewing")):
        node = KnowledgeNode(course_id=course["id"], parent_id=chapter.id, title=title, kind="point", sources=[])
        db.add(node)
        db.flush()
        db.add(MasteryState(node_id=node.id, state=state, streak=0))
    db.commit()
    db.close()

    body = c.get(f"/api/courses/{course['id']}/cram").json()
    assert body["total"] == 2 and sorted(i["title"] for i in body["items"]) == ["半对的知识点", "答错的知识点"]
    # 课程卡的未学计数仍在：前端据此在空态里提示「还有 N 个未学知识点」，而不是报全部掌握
    stats = next(x for x in c.get("/api/courses").json() if x["id"] == course["id"])["stats"]
    assert stats["counts"]["unseen"] == 1 and stats["counts"]["weak"] == 1
