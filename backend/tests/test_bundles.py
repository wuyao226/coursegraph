"""样板课打包与导入测试（P6 · 6.3）。

样板课的全部价值在「原样还原」：知识树的形状、掌握度、抽查记录、审计日志、教材原文缓存和嵌入图，
导入后都要能直接用；启动时的自动导入必须幂等，坏包不能拖垮服务。
"""
import io
import json
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker

import app.models.entities  # noqa: F401
from app.core.database import Base
from app.models.entities import (
    AuditChangeLog,
    Course,
    IngestJob,
    KnowledgeNode,
    MasteryHistory,
    MasteryState,
    QuizMessage,
    QuizSession,
)
from app.services import bundles

# 用当前时刻而不是写死的日期：遗忘衰减窗口是 7 天，写死 2026-11-26 的测试从 12-03 起就会把
# 「已掌握」正常降成「待巩固」而失败（定时炸弹）。各条记录的时间戳用同一时刻，便于排序断言。
NOW = datetime.now(timezone.utc)
LEARNING_FILES = [   # 进包的课程数据（相对课程数据目录）
    "audio/transcript.json",
    "resources/ppt_p05_fig1.png",
    "textbook/pages/page_0215.txt",
    "textbook/pages/page_0216.txt",
    "textbook/toc.json",
]
BUILD_ONLY_FILES = ["slides/slide_01.png", "vision/page_01.json", "uploads/deck.pptx"]  # 只在建库时用


def _build_course(db, data_dir: Path) -> Course:
    """一门「学到一半」的小课：章→节→知识点→图，带掌握度、抽查历史与对话、建库任务、审计日志、数据文件。"""
    course = Course(id="src000000001", name="计算机网络", chapter="第3章 传输层", data_dir=str(data_dir))
    chapter = KnowledgeNode(id="ch0000000001", course_id=course.id, title="第3章 传输层", kind="chapter")
    section = KnowledgeNode(id="se0000000001", course_id=course.id, parent_id=chapter.id, title="3.2 TCP", kind="section")
    p1 = KnowledgeNode(
        id="p10000000001", course_id=course.id, parent_id=section.id, title="TCP三次握手", kind="point",
        priority=1, labels=["高频考点", "真题出现"], exam_hints=["必考：简答题"],
        sources=[{"type": "ppt", "ppt_page": 5},
                 {"type": "textbook", "chapter": "第3章", "start_page": 215, "end_page": 216}],
    )
    p2 = KnowledgeNode(
        id="p20000000001", course_id=course.id, parent_id=section.id, title="为什么不能两次握手", kind="point",
        content="防止已失效的连接请求导致资源浪费", pending_review=True, audited=False,
        gate_errors=["引文不属实：「原文里没有的话」未见于所引页"],
        sources=[{"type": "ppt", "ppt_page": 5}, {"type": "audio", "time": "02:38"}],
    )
    fig = KnowledgeNode(
        id="fi0000000001", course_id=course.id, parent_id=p1.id, title="握手流程图", kind="figure",
        content="分步拆解见子节点", image={"src": "resources/ppt_p05_fig1.png", "width": 560, "height": 320},
        sources=[{"type": "ppt", "ppt_page": 5}],
    )
    db.add_all([course, chapter, section, p1, p2, fig])
    db.flush()
    db.add_all([
        MasteryState(node_id=p1.id, state="mastered", streak=2, last_quiz_at=NOW, updated_at=NOW),
        MasteryState(node_id=p2.id, state="weak", streak=0, last_quiz_at=NOW, updated_at=NOW),
    ])
    db.add(MasteryHistory(course_id=course.id, node_id=p1.id, verdict="pass", score=6, created_at=NOW))
    session = QuizSession(id="qs0000000001", node_id=p1.id, status="closed", hint_level=1, created_at=NOW)
    db.add(session)
    db.flush()
    db.add_all([
        QuizMessage(session_id=session.id, role="assistant", content="为什么不能两次握手？", created_at=NOW),
        QuizMessage(session_id=session.id, role="judge", content="pass",
                    result={"verdict": "pass", "misses": []}, created_at=NOW),
    ])
    db.add(IngestJob(
        id="jb0000000001", course_id=course.id, chapter_name="第3章 传输层", status="done",
        stages=[{"key": "ingest", "status": "done"}], total_pages=6,
        alignment=[{"title": "3.2 TCP", "slide_pages": [4, 5, 6], "textbook_start": 214, "textbook_end": 216}],
        created_at=NOW, finished_at=NOW,
    ))
    db.add(AuditChangeLog(
        job_id="jb0000000001", node_title="TCP三次握手", action="rewrite", before_title="旧标题",
        after_title="TCP三次握手", reason="收紧表述", evidence_pages="215", created_at=NOW,
    ))
    for rel in LEARNING_FILES + BUILD_ONLY_FILES:
        f = data_dir / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"content of {rel}", encoding="utf-8")
    db.commit()
    return course


def _fresh_db(tmp_path: Path, name: str):
    engine = create_engine(f"sqlite:///{(tmp_path / name).as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()


def _nodes(db, course_id: str) -> list[KnowledgeNode]:
    return list(db.execute(select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)).scalars())


def _shape(db, course_id: str) -> dict:
    """{标题: (kind, 父标题, 掌握度)}。"""
    by_id = {n.id: n for n in _nodes(db, course_id)}
    return {
        n.title: (n.kind, by_id[n.parent_id].title if n.parent_id else None,
                  n.mastery.state if n.mastery else None)
        for n in by_id.values()
    }


EXPECTED_SHAPE = {
    "第3章 传输层": ("chapter", None, None),
    "3.2 TCP": ("section", "第3章 传输层", None),
    "TCP三次握手": ("point", "3.2 TCP", "mastered"),
    "为什么不能两次握手": ("point", "3.2 TCP", "weak"),
    "握手流程图": ("figure", "TCP三次握手", None),
}


# ---------- 打包 ----------

def test_pack_writes_only_what_learning_needs(db, tmp_path):
    course = _build_course(db, tmp_path / "src")
    out = tmp_path / "out" / "sample.zip"
    info = bundles.pack_course(db, course, out, bundle_key="cn-transport-ch3")
    assert info == {"path": str(out), "bundle_key": "cn-transport-ch3", "nodes": 5, "files": 5,
                    "bytes": out.stat().st_size}
    assert 0 < info["bytes"] < 50_000  # 没有幻灯片渲染图，包很小

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        meta = json.loads(zf.read("bundle.json"))
        assert zf.read("data/textbook/pages/page_0215.txt").decode() == "content of textbook/pages/page_0215.txt"
    assert names[0] == "bundle.json"
    assert sorted(names[1:]) == sorted(meta["files"]) == [f"data/{rel}" for rel in LEARNING_FILES]
    assert meta["format"] == bundles.FORMAT and meta["version"] == bundles.FORMAT_VERSION
    assert (meta["course"]["name"], meta["course"]["chapter"], meta["course"]["is_medical"]) == (
        "计算机网络", "第3章 传输层", False)
    assert [len(meta[k]) for k in ("nodes", "mastery", "history", "sessions", "messages", "jobs", "audit_logs")] == [
        5, 2, 1, 1, 2, 1, 1]
    assert meta["jobs"][0]["alignment"][0]["slide_pages"] == [4, 5, 6]


def test_bundle_key_is_stable_and_ascii():
    assert bundles.make_bundle_key("Operating Systems", "Ch2") == "operating-systems-ch2"
    # 中文课程名里只剩一个 ASCII 的「3」：没有区分度，退回内容哈希
    key = bundles.make_bundle_key("计算机网络", "第3章 传输层")
    assert key.startswith("course-") and len(key) == len("course-") + 12
    assert key == bundles.make_bundle_key("计算机网络", "第3章 传输层")
    assert key != bundles.make_bundle_key("计算机网络", "第4章 网络层")
    assert bundles.make_bundle_key("计算机网络", "") != key


# ---------- 导入 ----------

def test_import_restores_everything_with_fresh_ids(db, tmp_path):
    course = _build_course(db, tmp_path / "src")
    out = tmp_path / "sample.zip"
    bundles.pack_course(db, course, out)
    db2 = _fresh_db(tmp_path, "other.db")

    t0 = time.perf_counter()
    restored = bundles.import_bundle(db2, out, tmp_path / "store")
    assert time.perf_counter() - t0 < 2.0  # 「秒级可见可学」：导入只是解压写库

    assert (restored.name, restored.chapter, restored.bundle_key) == (
        "计算机网络", "第3章 传输层", bundles.make_bundle_key("计算机网络", "第3章 传输层"))
    assert restored.is_medical is False
    assert restored.id != course.id and restored.data_dir == str(tmp_path / "store" / restored.id)

    assert _shape(db2, restored.id) == EXPECTED_SHAPE
    nodes = _nodes(db2, restored.id)
    assert not {n.id for n in nodes} & {"src000000001", "ch0000000001", "se0000000001", "p10000000001",
                                        "p20000000001", "fi0000000001"}   # 主键全部重新生成
    by_title = {n.title: n for n in nodes}
    p1, p2, figure = by_title["TCP三次握手"], by_title["为什么不能两次握手"], by_title["握手流程图"]
    assert p1.priority == 1 and p1.labels == ["高频考点", "真题出现"] and p1.exam_hints == ["必考：简答题"]
    assert p1.sources[1] == {"type": "textbook", "chapter": "第3章", "start_page": 215, "end_page": 216}
    assert p1.mastery.streak == 2 and p2.mastery.state == "weak"
    assert p2.pending_review is True and p2.audited is False and p2.gate_errors
    assert figure.image == {"src": "resources/ppt_p05_fig1.png", "width": 560, "height": 320}

    history = list(db2.execute(select(MasteryHistory)).scalars())
    assert [(h.course_id, h.node_id, h.verdict, h.score) for h in history] == [(restored.id, p1.id, "pass", 6)]
    sessions = list(db2.execute(select(QuizSession)).scalars())
    messages = list(db2.execute(select(QuizMessage).order_by(QuizMessage.id)).scalars())
    assert len(sessions) == 1 and sessions[0].node_id == p1.id and sessions[0].status == "closed"
    assert [m.role for m in messages] == ["assistant", "judge"]
    assert {m.session_id for m in messages} == {sessions[0].id} and messages[1].result["verdict"] == "pass"

    job = db2.execute(select(IngestJob)).scalars().one()
    assert job.course_id == restored.id and job.alignment[0]["textbook_start"] == 214
    logs = list(db2.execute(select(AuditChangeLog)).scalars())   # 审计日志仍挂在重建的建库任务上
    assert [(lg.job_id, lg.reason, lg.evidence_pages) for lg in logs] == [(job.id, "收紧表述", "215")]

    data = Path(restored.data_dir)
    assert (data / "textbook" / "pages" / "page_0215.txt").read_text(encoding="utf-8") == (
        "content of textbook/pages/page_0215.txt")
    assert (data / figure.image["src"]).is_file() and (data / "audio" / "transcript.json").is_file()
    assert (data / "uploads").is_dir() and not (data / "slides").exists() and not (data / "vision").exists()
    db2.close()


def test_import_same_bundle_twice_makes_two_independent_courses(db, tmp_path):
    course = _build_course(db, tmp_path / "src")
    out = tmp_path / "sample.zip"
    bundles.pack_course(db, course, out, bundle_key="k")
    db2 = _fresh_db(tmp_path, "other.db")
    first = bundles.import_bundle(db2, out, tmp_path / "store")
    second = bundles.import_bundle(db2, out, tmp_path / "store")
    assert first.id != second.id and first.data_dir != second.data_dir
    assert len(_nodes(db2, first.id)) == len(_nodes(db2, second.id)) == 5
    assert len(list(db2.execute(select(MasteryState)).scalars())) == 4
    db2.close()


def test_import_never_writes_outside_the_course_directory(db, tmp_path):
    course = _build_course(db, tmp_path / "src")
    out = tmp_path / "sample.zip"
    bundles.pack_course(db, course, out, bundle_key="k")
    with zipfile.ZipFile(out, "a") as zf:   # 动过手脚的包：想把文件写到课程目录外面
        zf.writestr("data/../../escape.txt", "pwned")
        zf.writestr("data/textbook/pages/../../../escape2.txt", "pwned")
    restored = bundles.import_bundle(db, out, tmp_path / "store")
    assert not (tmp_path / "store" / "escape.txt").exists()
    assert not (tmp_path / "escape2.txt").exists() and not (tmp_path / "store" / "escape2.txt").exists()
    assert (Path(restored.data_dir) / "textbook" / "pages" / "page_0215.txt").is_file()  # 正常文件照常导入


def test_import_rejects_bad_bundles_without_side_effects(db, tmp_path):
    foreign = tmp_path / "foreign.zip"
    with zipfile.ZipFile(foreign, "w") as zf:
        zf.writestr("bundle.json", json.dumps({"format": "something-else", "version": 1}))
    with pytest.raises(bundles.BundleError, match="格式不认识"):
        bundles.import_bundle(db, foreign, tmp_path / "store")
    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("bundle.json", json.dumps({"format": bundles.FORMAT, "version": 1, "bundle_key": "k", "nodes": []}))
    with pytest.raises(bundles.BundleError, match="缺少 bundle_key 或节点"):
        bundles.import_bundle(db, empty, tmp_path / "store")
    plain = tmp_path / "plain.zip"
    with zipfile.ZipFile(plain, "w") as zf:   # 别的软件产出的 zip
        zf.writestr("readme.txt", "hello")
    with pytest.raises(bundles.BundleError, match="不是有效的样板课包"):
        bundles.import_bundle(db, plain, tmp_path / "store")
    (tmp_path / "corrupt.zip").write_bytes(b"PK\x03\x04 truncated")
    with pytest.raises(bundles.BundleError, match="不是有效的样板课包"):
        bundles.import_bundle(db, tmp_path / "corrupt.zip", tmp_path / "store")
    assert list(db.execute(select(Course)).scalars()) == []   # 失败不留半截课程


# ---------- 启动自动导入 ----------

def test_startup_import_is_idempotent_and_skips_bad_bundles(db, tmp_path, monkeypatch):
    course = _build_course(db, tmp_path / "src")
    root = tmp_path / "bundles"
    bundles.pack_course(db, course, root / "good.zip", bundle_key="good-key")
    (root / "a_broken.zip").write_bytes(b"this is not a zip")
    with zipfile.ZipFile(root / "z_other.zip", "w") as zf:
        zf.writestr("readme.txt", "hello")
    db2 = _fresh_db(tmp_path, "other.db")
    monkeypatch.delenv("ZHIMAI_NO_BUNDLE_IMPORT")

    def run():
        return bundles.import_sample_bundles(db2, bundles_dir=root, data_root=tmp_path / "store")

    assert run() == ["计算机网络"]        # 两个坏包被跳过，不影响好包
    assert run() == []                    # 已导入：不再重复
    assert len(list(db2.execute(select(Course).where(Course.bundle_key == "good-key")).scalars())) == 1

    # 样板课被删除后，下次启动重新出现
    from app.services.cleanup import delete_course

    delete_course(db2, db2.execute(select(Course)).scalars().one(), tmp_path / "store")
    db2.commit()
    assert run() == ["计算机网络"]
    db2.close()


def test_env_flag_disables_startup_import(db, tmp_path):
    assert "ZHIMAI_NO_BUNDLE_IMPORT" in __import__("os").environ   # conftest 为整个单测进程设好了
    assert bundles.import_sample_bundles(db, bundles_dir=tmp_path / "none", data_root=tmp_path) == []


def test_startup_hook_imports_a_course_that_is_ready_to_study(isolated_app, tmp_path, monkeypatch):
    """真实走一遍启动钩子：库里已有课程 → 样板课自动出现、排在后面，并且导入即可学。"""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services.bundles import import_sample_bundles

    c, S = isolated_app
    source_db = _fresh_db(tmp_path, "src.db")   # 源课程放在另一个库里：这个库一开始只有用户自己的课
    source = _build_course(source_db, tmp_path / "src")
    root = tmp_path / "bundles"
    bundles.pack_course(source_db, source, root / "s.zip", bundle_key="boot-key")
    source_db.close()
    mine = c.post("/api/courses", json={"name": "我自己的课"}).json()
    assert mine["is_sample"] is False and [x["id"] for x in c.get("/api/courses").json()] == [mine["id"]]

    monkeypatch.setattr("app.main.import_sample_bundles", import_sample_bundles)   # 恢复真实钩子
    monkeypatch.delenv("ZHIMAI_NO_BUNDLE_IMPORT")
    monkeypatch.setattr(bundles, "BUNDLES_DIR", root)
    monkeypatch.setattr(bundles, "DATA_DIR", tmp_path / "data")

    with TestClient(app) as fresh:
        listed = fresh.get("/api/courses").json()
        assert [x["name"] for x in listed] == ["我自己的课", "计算机网络"]   # 样板课排在最后
        sample = listed[1]
        assert sample["is_sample"] is True and sample["bundle_key"] == "boot-key"
        assert sample["stats"]["counts"] == {"mastered": 1, "reviewing": 0, "weak": 1, "unseen": 0}

        sid = sample["id"]
        chapter = fresh.get(f"/api/courses/{sid}/outline").json()["nodes"][0]
        section = chapter["children"][0]
        assert chapter["title"] == "第3章 传输层" and section["title"] == "3.2 TCP"
        point = next(n for n in section["children"] if n["title"] == "TCP三次握手")
        assert point["mastery"] == "mastered" and point["labels"] == ["高频考点", "真题出现"]
        pages = fresh.get(f"/api/courses/{sid}/textbook/pages?pages=215-216").json()["pages"]
        assert [p["text"] for p in pages] == ["content of textbook/pages/page_0215.txt",
                                              "content of textbook/pages/page_0216.txt"]
        image = fresh.get(f"/api/courses/{sid}/resources/ppt_p05_fig1.png")
        assert image.status_code == 200 and image.content == b"content of resources/ppt_p05_fig1.png"
        logs = fresh.get(f"/api/courses/{sid}/audit-logs").json()
        assert [(lg["reason"], lg["evidence_pages"]) for lg in logs] == [("收紧表述", "215")]
        with zipfile.ZipFile(io.BytesIO(fresh.get(f"/api/courses/{sid}/export/xmind").content)) as zf:
            assert "resources/ppt_p05_fig1.png" in zf.namelist()   # 导出时原图随包
    # 启动钩子只在启动时跑；这次会话里再次请求不会重复导入
    assert len([x for x in c.get("/api/courses").json() if x["is_sample"]]) == 1


def test_migrate_adds_bundle_key_to_old_database(tmp_path, monkeypatch):
    """阶段五的 courses 表没有 bundle_key 列：轻量迁移补列，老课程原样保留，重复执行无害。"""
    import app.core.database as database

    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE courses (id VARCHAR(12) PRIMARY KEY, name VARCHAR(200), chapter VARCHAR(200), "
            "is_medical BOOLEAN, data_dir VARCHAR(500), created_at DATETIME)"
        ))
        conn.execute(text("INSERT INTO courses (id, name, chapter) VALUES ('old000000001', '老课程', '第1章')"))
    monkeypatch.setattr(database, "engine", engine)
    database._migrate()
    database._migrate()
    assert "bundle_key" in {c["name"] for c in inspect(engine).get_columns("courses")}
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT name, chapter, bundle_key FROM courses")).all()
    assert [tuple(r) for r in rows] == [("老课程", "第1章", "")]
