"""全量终检（app/quality/final_check.py）：知识树入库之后，对**已经入库的树**再做一遍确定性检查。

逐节闸门看的是合成结果；入库之后原先没有人再看过落库的树——图片文件在不在、空标题的节点挂得对不对、
深度和子节点数有没有超限。处置原则：能安全修的只有「图节点没有图 → 降为知识点」，其余只标记、不删节点。
"""
from sqlalchemy import select

from app.models.entities import Course, KnowledgeNode, MasteryState
from app.pipeline.gate import MAX_CHILDREN, MAX_DEPTH
from app.quality import final_check
from app.quality.final_check import check_course


def _png(tmp_path, name="resources/ppt_p12_crop1.png") -> str:
    from PIL import Image

    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (120, 80), "white").save(p)
    return name


class Tree:
    """在内存库里搭一门课：章 → 节 → …"""

    def __init__(self, db, tmp_path):
        self.db, self.n = db, 0
        db.add(Course(id="fc", name="计算机网络", data_dir=str(tmp_path)))
        db.flush()
        self.chapter = self.add(None, "第3章 传输层", "chapter")
        self.sec = self.add(self.chapter.id, "3.4 三次握手", "section")
        db.commit()

    def add(self, parent_id, title, kind, **kw) -> KnowledgeNode:
        self.n += 1
        row = KnowledgeNode(id=f"n{self.n}", course_id="fc", parent_id=parent_id, order_idx=self.n,
                            title=title, kind=kind, sources=[], **kw)
        self.db.add(row)
        self.db.flush()
        return row

    def rows(self) -> list[KnowledgeNode]:
        return self.db.execute(select(KnowledgeNode).order_by(KnowledgeNode.order_idx)).scalars().all()


def _course(db) -> Course:
    return db.get(Course, "fc")


def test_a_clean_tree_reports_nothing(db, tmp_path):
    t = Tree(db, tmp_path)
    img = {"src": _png(tmp_path), "width": 120, "height": 80}
    concept = t.add(t.sec.id, "三次握手", "point")
    fig = t.add(concept.id, "", "figure", image=img)                # 纯图子节点挂在带标题的概念之下
    t.add(fig.id, "SYN=1, seq=x", "extension")                      # 图注
    t.add(concept.id, "握手状态机流程图", "figure", image=img)       # 图名节点自己带图
    db.commit()
    assert check_course(db, _course(db)) == []
    assert not any(n.pending_review for n in t.rows())


def test_figure_whose_file_is_missing_is_downgraded_when_it_has_a_title(db, tmp_path):
    """有标题的图节点丢了图文件：内容还在，按知识点入库（可抽查、计入掌握度），不标待确认。"""
    t = Tree(db, tmp_path)
    gone = t.add(t.sec.id, "报文段格式图", "figure", image={"src": "resources/gone.png", "width": 1, "height": 1})
    no_src = t.add(t.sec.id, "首部格式图", "figure")
    db.commit()
    issues = check_course(db, _course(db))
    assert issues == [
        "图节点「报文段格式图」的图文件不存在（resources/gone.png），已按知识点入库",
        "图节点「首部格式图」的图文件不存在（没有图），已按知识点入库",
    ]
    db.commit()                                                     # 调用方负责提交（runner.py 同样如此）
    for n in (gone, no_src):
        assert n.kind == "point" and n.image is None and not n.pending_review
        assert db.get(MasteryState, n.id) is not None
    assert check_course(db, _course(db)) == []                      # 修过了：再查是干净的


def test_bare_image_node_whose_file_is_missing_is_flagged_not_deleted(db, tmp_path):
    """没有标题的图节点丢了图文件：降成知识点会留下一个空标题，删节点又不是代码该做的——只标待人工，写明原因。"""
    t = Tree(db, tmp_path)
    concept = t.add(t.sec.id, "三次握手", "point")
    fig = t.add(concept.id, "", "figure", audited=True,
                image={"src": "resources/gone.png", "width": 1, "height": 1})
    db.commit()
    assert check_course(db, _course(db)) == ["图节点没有图文件：请对照来源页删除或补图"]
    assert fig.kind == "figure" and fig.pending_review and not fig.audited
    assert fig.gate_errors == ["图节点没有图文件：请对照来源页删除或补图"]


def test_bare_image_node_in_the_wrong_place_is_flagged(db, tmp_path):
    """图是补充不是替代：纯图子节点必须挂在带标题的概念之下——不能直接挂在节下面、不能挂在另一个图节点下、
    上位节点自己也不能没有标题。挂对了的不动。"""
    t = Tree(db, tmp_path)
    img = {"src": _png(tmp_path), "width": 120, "height": 80}
    under_section = t.add(t.sec.id, "", "figure", image=img)
    titled_fig = t.add(t.sec.id, "报文段格式图", "figure", image=img)
    under_figure = t.add(titled_fig.id, "", "figure", image=img)
    untitled_parent = t.add(t.sec.id, "", "point")
    under_untitled = t.add(untitled_parent.id, "", "figure", image=img)
    concept = t.add(t.sec.id, "三次握手", "point")
    placed_well = t.add(concept.id, "", "figure", image=img)
    db.commit()
    issues = check_course(db, _course(db))
    assert issues.count("纯图节点没有挂在带标题的概念之下（图是补充，不能没有文字上下文）") == 3
    flagged = {n.id for n in t.rows() if n.pending_review}
    assert flagged == {under_section.id, under_figure.id, under_untitled.id, untitled_parent.id}
    assert not placed_well.pending_review and not titled_fig.pending_review
    assert untitled_parent.gate_errors == ["节点没有标题"]


def test_wide_and_deep_nodes_are_flagged(db, tmp_path):
    t = Tree(db, tmp_path)
    wide = t.add(t.sec.id, "首部字段", "point")
    for i in range(MAX_CHILDREN + 1):
        t.add(wide.id, f"字段{i}", "extension")
    layers = [t.add(t.sec.id, "第 1 层", "point")]
    for i in range(2, MAX_DEPTH + 2):
        layers.append(t.add(layers[-1].id, f"第 {i} 层", "extension"))
    db.commit()
    assert sorted(check_course(db, _course(db))) == sorted([
        f"子节点过多（{MAX_CHILDREN + 1}>{MAX_CHILDREN}），请按方面分组",
        f"层级过深（节以下第 {MAX_DEPTH + 1} 层 > {MAX_DEPTH}）",
    ])
    assert wide.pending_review and not layers[0].pending_review
    assert not layers[MAX_DEPTH - 1].pending_review            # 第 8 层：闸门允许的最深一层
    assert layers[MAX_DEPTH].pending_review


def test_structural_layers_do_not_count_toward_depth_or_width(db, tmp_path):
    """结构骨架里的节可以嵌套（节 → 主题 → 小节）。合成闸门量的是「这一节以下」的层数，终检要用同一把尺子：
    骨架层不算层数，节下面的子结构节也不算进「知识点过多」。否则骨架只要嵌套一层，
    闸门合法放行的第 8 层就会被误标「层级过深 / 待人工确认」。"""
    t = Tree(db, tmp_path)
    topic = t.add(t.sec.id, "连接建立", "section")                # 外层节下面的主题
    sub = t.add(topic.id, "三次握手", "section")                  # 主题下面的小节：知识挂在这里
    layers = [t.add(sub.id, "第 1 层", "point")]
    for i in range(2, MAX_DEPTH + 1):
        layers.append(t.add(layers[-1].id, f"第 {i} 层", "extension"))
    for i in range(3):                                           # 外层节：1 个主题 + 3 个别的子结构节
        t.add(t.sec.id, f"其他主题{i}", "section")
    db.commit()
    assert check_course(db, _course(db)) == []
    assert not any(n.pending_review for n in t.rows())

    ninth = t.add(layers[-1].id, "第 9 层", "extension")          # 小节以下第 9 层：真的太深
    db.commit()
    assert check_course(db, _course(db)) == [f"层级过深（节以下第 {MAX_DEPTH + 1} 层 > {MAX_DEPTH}）"]
    assert ninth.pending_review

    for i in range(MAX_CHILDREN + 1):                            # 节下面挂了 13 个知识点（不是子结构节）
        t.add(t.sec.id, f"知识点{i}", "point")
    db.commit()
    assert sorted(check_course(db, _course(db))) == sorted([
        f"层级过深（节以下第 {MAX_DEPTH + 1} 层 > {MAX_DEPTH}）",
        f"子节点过多（{MAX_CHILDREN + 1}>{MAX_CHILDREN}），请按方面分组",
    ])
    assert t.sec.pending_review and not topic.pending_review


def test_untitled_knowledge_node_is_flagged_once(db, tmp_path):
    """非图节点没有标题 → 标待人工；重复检查不会把同一条错误堆进去。"""
    t = Tree(db, tmp_path)
    node = t.add(t.sec.id, "  ", "extension", audited=True)
    db.commit()
    assert check_course(db, _course(db)) == ["节点没有标题"]
    assert check_course(db, _course(db)) == ["节点没有标题"]
    assert node.pending_review and not node.audited
    assert node.gate_errors == ["节点没有标题"]


def test_issue_list_is_capped_but_every_bad_node_is_still_marked(db, tmp_path):
    """清单是给建库日志看的（有条数上限），但标记必须落在每一个出问题的节点上，不能因为清单满了就漏标。"""
    t = Tree(db, tmp_path)
    img = {"src": _png(tmp_path), "width": 120, "height": 80}
    for _ in range(final_check.MAX_ISSUES + 5):
        t.add(t.sec.id, "", "figure", image=img)
    db.commit()
    assert len(check_course(db, _course(db))) == final_check.MAX_ISSUES
    rows = t.rows()
    assert sum(1 for n in rows if n.kind == "figure" and n.pending_review) == final_check.MAX_ISSUES + 5
    assert t.sec.pending_review                                 # 45 个直接挂在节下面的，节自己也标
