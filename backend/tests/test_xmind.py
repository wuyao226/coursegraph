"""XMindBuilder 单测：zip 结构 / content.json schema / 掌握度烘焙 / 注释仅来源。"""
import io
import json
import zipfile

from app.export.xmind import build_xmind, export_summary
from app.models.entities import Course, KnowledgeNode, MasteryState


def _make_course(db) -> Course:
    course = Course(id="c1", name="计算机网络", chapter="第3章 传输层", data_dir="data/c1")
    db.add(course)
    chapter = KnowledgeNode(id="n0", course_id="c1", title="第3章 传输层", kind="chapter")
    sec = KnowledgeNode(id="n1", course_id="c1", parent_id="n0", order_idx=0, title="3.2 TCP三次握手", kind="section")
    p_red = KnowledgeNode(
        id="n2", course_id="c1", parent_id="n1", order_idx=0, title="TCP三次握手", kind="point",
        priority=1,
        sources=[{"type": "ppt", "ppt_page": 18}, {"type": "textbook", "chapter": "第3章", "start_page": 214, "end_page": 216}],
    )
    p_green = KnowledgeNode(
        id="n3", course_id="c1", parent_id="n1", order_idx=1, title="UDP特点", kind="point",
        sources=[{"type": "textbook", "chapter": "第3章", "start_page": 200}],
    )
    p_pending = KnowledgeNode(
        id="n4", course_id="c1", parent_id="n1", order_idx=2, title="待确认节点", kind="point",
        pending_review=True, sources=[{"type": "ppt", "ppt_page": 20}],
    )
    db.add_all([chapter, sec, p_red, p_green, p_pending])
    db.add(MasteryState(node_id="n2", state="weak"))
    db.add(MasteryState(node_id="n3", state="mastered", streak=2))
    db.commit()
    return course


def _build(db) -> dict:
    course = _make_course(db)
    data = build_xmind(db, course, include_pending=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        assert "content.json" in names and "manifest.json" in names and "metadata.json" in names
        return json.loads(zf.read("content.json"))


def test_xmind_structure(db):
    content = _build(db)
    assert len(content) == 1
    sheet = content[0]
    assert sheet["class"] == "sheet"
    assert "计算机网络" in sheet["title"]                  # 课程名在画布标题上
    assert sheet["rootTopic"]["children"]["attached"]


def test_single_chapter_course_is_rooted_at_the_chapter(db):
    """只有一章时，章就是中心主题（与手做的导图一样从「第 N 章 …」开始），课程名放在画布标题上；
    版式是顺时针放射——每个节点都带同一个 structureClass。"""
    content = _build(db)
    sheet = content[0]
    root = sheet["rootTopic"]
    assert root["title"] == "第3章 传输层"
    assert [t["title"] for t in root["children"]["attached"]] == ["3.2 TCP三次握手"]

    def titles(t):
        yield t["title"]
        for c in (t.get("children") or {}).get("attached", []):
            yield from titles(c)

    from app.export.xmind import STRUCTURE

    assert STRUCTURE == "org.xmind.ui.map.clockwise"
    dumped = json.dumps(content, ensure_ascii=False)
    assert dumped.count('"structureClass"') == len(list(titles(root)))   # 每个节点都写了版式
    assert "org.xmind.ui.logic.right" not in dumped


def test_multi_chapter_course_is_rooted_at_the_course_name(db):
    """多章课程：中心主题是课程名，各章是第一层分支。"""
    _make_course(db)
    chapter2 = KnowledgeNode(id="n8", course_id="c1", title="第4章 网络层", kind="chapter", order_idx=1)
    db.add(chapter2)
    db.add(KnowledgeNode(id="n9", course_id="c1", parent_id="n8", order_idx=0, title="4.1 IP", kind="section"))
    db.commit()
    with zipfile.ZipFile(io.BytesIO(build_xmind(db, db.get(Course, "c1")))) as zf:
        root = json.loads(zf.read("content.json"))[0]["rootTopic"]
    assert root["title"] == "计算机网络 · 第3章 传输层"
    assert [t["title"] for t in root["children"]["attached"]] == ["第3章 传输层", "第4章 网络层"]


def test_mastery_snapshot_baked(db):
    content = _build(db)
    section = content[0]["rootTopic"]["children"]["attached"][0]
    by_title = {t["title"]: t for t in section["children"]["attached"]}

    red = by_title["TCP三次握手"]
    marker_ids = [m["markerId"] for m in red["markers"]]
    assert "task-oct" in marker_ids          # 🔴 薄弱
    assert "priority-1" in marker_ids        # 高频考点
    assert any("🔴" in lab for lab in red["labels"])

    green = by_title["UDP特点"]
    assert "task-done" in [m["markerId"] for m in green["markers"]]  # 🟢 已掌握

    pending = by_title["待确认节点"]
    assert any("待人工确认" in lab for lab in pending["labels"])


def test_notes_source_only(db):
    content = _build(db)
    section = content[0]["rootTopic"]["children"]["attached"][0]
    red = next(t for t in section["children"]["attached"] if t["title"] == "TCP三次握手")
    assert red["notes"]["plain"]["content"] == "来源：PPT P18 | 教材第3章 P214-216"


def test_pending_excluded(db):
    course = _make_course(db)
    data = build_xmind(db, course, include_pending=False)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        content = json.loads(zf.read("content.json"))
    titles = json.dumps(content, ensure_ascii=False)
    assert "待确认节点" not in titles


def test_summary(db):
    course = _make_course(db)
    s = export_summary(db, course)
    assert s == {"total": 3, "passed": 2, "pending": 1}


def test_summary_counts_points_with_a_pending_descendant(db):
    """知识点本身过了闸门、子节点（或更深层）带待确认标记：「排除待确认节点」导出会挖掉它一块，
    摘要不能显示 0（样板课实测：33 个知识点全过，却有一个分步拆解子节点带标记）。"""
    course = _make_course(db)
    db.add_all([
        KnowledgeNode(id="n5", course_id="c1", parent_id="n2", order_idx=0, title="分步拆解：握手三步", kind="steps",
                      pending_review=True, gate_errors=["审计：改写未过闸门"], sources=[{"type": "ppt", "ppt_page": 18}]),
        KnowledgeNode(id="n6", course_id="c1", parent_id="n3", order_idx=0, title="无连接", kind="extension",
                      sources=[{"type": "ppt", "ppt_page": 18}]),
        KnowledgeNode(id="n7", course_id="c1", parent_id="n6", order_idx=0, title="减少时延", kind="extension",
                      pending_review=True, sources=[{"type": "ppt", "ppt_page": 18}]),
    ])
    db.commit()
    assert export_summary(db, course) == {"total": 3, "passed": 0, "pending": 3}


def test_markdown_carries_the_textbook_explanation(db):
    """导图（.xmind）的注释按设计只放溯源；教材口径的解释进 Markdown 复习稿，打印出来能读懂。"""
    from app.export.markdown_opml import build_markdown

    course = _make_course(db)
    node = db.query(KnowledgeNode).filter_by(id="n2").one()
    node.content = "三次握手同步双方序号，第三次握手让客户端可否认失效的连接请求（教材 P215）。"
    db.commit()
    md = build_markdown(db, course)
    assert "三次握手同步双方序号" in md
    assert "> 来源：PPT P18 | 教材第3章 P214-216" in md
