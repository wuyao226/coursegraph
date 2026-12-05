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


# ---------- 图节点、图片入包、纯净版 ----------

def _course_with_figures(db, tmp_path) -> Course:
    """带图的课：概念下挂一张纯图（无标题）和一条图注；另有图名节点、掌握度已烘焙的知识点、待确认节点，
    以及一个图文件已经不在磁盘上的无标题图节点。"""
    course = Course(id="c2", name="计算机网络", chapter="第3章 传输层", data_dir=str(tmp_path))
    db.add(course)
    ppt = [{"type": "ppt", "ppt_page": 12}]
    db.add_all([
        KnowledgeNode(id="m0", course_id="c2", title="第3章 传输层", kind="chapter"),
        KnowledgeNode(id="m1", course_id="c2", parent_id="m0", order_idx=0, title="3.4 三次握手", kind="section"),
        KnowledgeNode(id="m2", course_id="c2", parent_id="m1", order_idx=0, title="三次握手", kind="point", sources=ppt),
        KnowledgeNode(id="m3", course_id="c2", parent_id="m2", order_idx=0, title="", kind="figure", sources=ppt,
                      image={"src": "resources/ppt_p12_crop1.png", "width": 900, "height": 600}),
        KnowledgeNode(id="m4", course_id="c2", parent_id="m3", order_idx=0, title="SYN=1, seq=x", kind="extension",
                      sources=ppt),
        KnowledgeNode(id="m5", course_id="c2", parent_id="m1", order_idx=1, title="UDP", kind="point", priority=1,
                      labels=["高频考点"], sources=[{"type": "textbook", "chapter": "第3章", "start_page": 200}]),
        KnowledgeNode(id="m6", course_id="c2", parent_id="m1", order_idx=2, title="待确认节点", kind="point",
                      pending_review=True, sources=[{"type": "ppt", "ppt_page": 20}]),
        KnowledgeNode(id="m7", course_id="c2", parent_id="m1", order_idx=3, title="", kind="figure", sources=ppt,
                      image={"src": "resources/gone.png", "width": 10, "height": 10}),
    ])
    db.add(MasteryState(node_id="m5", state="mastered", streak=2))
    db.commit()
    from PIL import Image

    (tmp_path / "resources").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (120, 80), "navy").save(tmp_path / "resources" / "ppt_p12_crop1.png")
    return course


def _open(data: bytes) -> tuple[dict, dict, dict[str, bytes]]:
    """→ (content.json 的根主题, manifest, {resources/ 路径: 字节})。"""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        files = {n: zf.read(n) for n in zf.namelist() if n.startswith("resources/")}
        return json.loads(zf.read("content.json"))[0]["rootTopic"], manifest, files


def _walk(topic: dict):
    yield topic
    for c in (topic.get("children") or {}).get("attached", []):
        yield from _walk(c)


def test_bare_image_node_is_exported_the_way_xmind_writes_it(db, tmp_path):
    """空标题的图节点导出成 title="" + image 的主题，图注是它的子主题。对照过用户手做的导图：
    XMind 自己写出来的纯图主题也是 title='' + image.src=xap:… + children。"""
    root, _, files = _open(build_xmind(db, _course_with_figures(db, tmp_path)))
    concept = next(t for t in _walk(root) if t["title"] == "三次握手")
    (bare,) = concept["children"]["attached"]
    assert bare["title"] == "" and bare["class"] == "topic"
    assert bare["image"] == {"src": "xap:resources/ppt_p12_crop1.png", "width": 450, "height": 300}   # 等比缩到 450 见方
    assert [c["title"] for c in bare["children"]["attached"]] == ["SYN=1, seq=x"]
    assert files["resources/ppt_p12_crop1.png"] == (tmp_path / "resources" / "ppt_p12_crop1.png").read_bytes()


def test_images_in_the_package_match_the_manifest_one_to_one(db, tmp_path):
    """图片真的进了包：zip 里的 resources/ 条目、manifest 的 file-entries、content.json 里的 xap: 引用三者一致。"""
    root, manifest, files = _open(build_xmind(db, _course_with_figures(db, tmp_path)))
    assert set(manifest["file-entries"]) == {"content.json", "metadata.json", *files}
    referenced = {t["image"]["src"].removeprefix("xap:") for t in _walk(root) if t.get("image")}
    assert referenced == set(files) == {"resources/ppt_p12_crop1.png"}


def test_image_whose_file_is_missing_is_not_referenced(db, tmp_path):
    """节点记着图、磁盘上却没有这个文件：不能在 manifest 里列一个包里没有的资源（XMind 打开时找不到）。"""
    root, manifest, files = _open(build_xmind(db, _course_with_figures(db, tmp_path)))
    bare = [t for t in _walk(root) if t["title"] == ""]
    assert len(bare) == 2 and sum("image" in t for t in bare) == 1       # 节点还在，只是不再引用图
    assert "gone.png" not in json.dumps(manifest) and "gone.png" not in files


def test_clean_export_has_no_notes_markers_or_labels_and_skips_pending(db, tmp_path):
    """纯净版：不带来源备注、掌握度标记和标签，待确认节点不导出；内容与图都在。"""
    course = _course_with_figures(db, tmp_path)
    normal = json.dumps(_open(build_xmind(db, course))[0], ensure_ascii=False)
    for key in ('"notes"', '"markers"', '"labels"', "待确认节点"):
        assert key in normal, key                                   # 普通版都有，下面的「没有」才不是空话

    root, _, files = _open(build_xmind(db, course, include_pending=True, clean=True))
    dumped = json.dumps(root, ensure_ascii=False)
    for key in ('"notes"', '"markers"', '"labels"', "待确认节点", "高频考点"):
        assert key not in dumped, key
    assert "三次握手" in dumped and "UDP" in dumped
    assert [c["title"] for c in next(t for t in _walk(root) if t["title"] == "3.4 三次握手")["children"]["attached"]] \
        == ["三次握手", "UDP", ""]                                   # 最后一个是丢了图文件的无标题图节点
    assert any(t.get("image") for t in _walk(root)) and set(files) == {"resources/ppt_p12_crop1.png"}


def test_export_api_serves_the_clean_version(isolated_app, tmp_path):
    """GET …/export/xmind?clean=true：文件名带「-纯净版」，包里没有备注与标记。"""
    from urllib.parse import unquote

    c, S = isolated_app
    db = S()
    _course_with_figures(db, tmp_path)
    db.close()
    clean = c.get("/api/courses/c2/export/xmind?clean=true")
    assert clean.status_code == 200 and "-纯净版.xmind" in unquote(clean.headers["content-disposition"])
    assert '"notes"' not in json.dumps(_open(clean.content)[0], ensure_ascii=False)
    plain = c.get("/api/courses/c2/export/xmind")
    assert "纯净版" not in unquote(plain.headers["content-disposition"])
    assert '"notes"' in json.dumps(_open(plain.content)[0], ensure_ascii=False)
