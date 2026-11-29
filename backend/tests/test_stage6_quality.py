"""阶段六真实建库暴露的质量问题的回归测试。

样板课第一次用真实模型建库后，逐行看大纲发现的问题（单测全绿、指标也过，但导图里有肉眼可见的毛病）：
- 审计补的节点悬在节下面，与知识点并列，没有归到所属的知识点；
- 教学安排 / 元信息节点进了导图（「课件备注：…」「…（原文）」「课后练习安排」）；
- 考点出处里的页码是编的：资料只有 1 页，考点提示里却写着「期末重点 P3」；
- golden 的短标注「流量控制」被树里靠前的「两大职责…」节点抢先匹配。
"""
from app.agents.audit import apply_findings
from app.pipeline import exam_focus, gate
from app.quality.golden import match_title
from app.schemas.pipeline import (
    AlignedSection,
    AuditFinding,
    ExamFocus,
    ExamPoint,
    MapNode,
    SectionMap,
    SourceRef,
)

SECTION = AlignedSection(title="3.3 TCP", slide_pages=[4, 5, 6], textbook_start=214, textbook_end=216)
TB_TEXT = "--- [PAGE 214] ---\nTCP 是面向连接的、可靠的传输层协议。"


def _node(title: str, *children: MapNode, kind: str = "extension") -> MapNode:
    return MapNode(title=title, kind=kind, sources=[SourceRef(type="ppt", ppt_page=5)], children=list(children))


def _point(title: str, *children: MapNode) -> MapNode:
    return _node(title, *children, kind="point")


# ---------- 元信息节点 ----------

def test_meta_titles_are_recognized_conservatively():
    meta = [
        "课件备注：对照教材把四道题写一遍", "教材给出的三类适用场景（原文）", "UDP 的适用场景 (原文)",
        "学习定位：停止等待协议是理解可靠传输的起点", "示例参数：发送窗口为 8 个报文段",
        "课后练习安排", "课后练习", "本章习题：", "复习建议",
    ]
    for title in meta:
        assert gate.is_meta_title(title), title
    fine = [
        "课后练习第 3 题的解法", "学习定位与目标", "原文中的三个条件", "UDP 的适用场景",
        "停止等待协议", "流量控制：接收窗口", "TIME_WAIT 状态的两个作用",
    ]
    for title in fine:
        assert not gate.is_meta_title(title), title


def test_prune_meta_nodes_removes_whole_meta_subtrees_only():
    kept = _node("UDP 的适用场景", _node("实时性要求高：视频会议"), _node("教材给出的三类适用场景（原文）"))
    meta = _node("课后练习安排", _node("课件备注：对照教材把四道题写一遍"))
    top = [_point("UDP 的特点", kept, meta)]
    assert gate.prune_meta_nodes(top) == 3            # 课后练习安排 + 它的子节点 + （原文）
    assert [c.title for c in top[0].children] == ["UDP 的适用场景"]
    assert [c.title for c in kept.children] == ["实时性要求高：视频会议"]
    assert gate.prune_meta_nodes(top) == 0            # 幂等


# ---------- 审计补点的归属 ----------

def _two_points() -> SectionMap:
    header = _point(
        "TCP 报文段首部格式",
        _node("字段位宽速记：端口各 16 位、窗口 16 位"),
    )
    header.sources.append(SourceRef(type="textbook", chapter="第3章", start_page=214))
    stop = _point("可靠传输的基本原理：停止等待协议")
    stop.sources.append(SourceRef(type="textbook", chapter="第3章", start_page=214))
    return SectionMap(section_title="3.3 TCP", nodes=[header, stop])


def _add(title: str) -> AuditFinding:
    return AuditFinding(action="add", issue="漏点", rewritten_title=title, rewritten_content="",
                        reason="slide 要点未入树", evidence_page=214)


def test_added_point_attaches_to_the_related_point():
    sm = _two_points()
    sm, logs, pending = apply_findings(sm, [
        _add("数据偏移与窗口字段：数据偏移即首部长度，窗口指出对方发送窗口上限"),
        _add("学习定位：停止等待协议是理解可靠传输的起点，核心是确认"),
        _add("TIME_WAIT 等待 2MSL 的原因"),
    ], "第3章", SECTION, {4, 5, 6}, 221, TB_TEXT)
    header, stop, *rest = sm.nodes
    assert header.children[-1].title.startswith("数据偏移与窗口字段")   # 归到首部格式下面
    assert len(stop.children) == 0 and len(rest) == 1 and rest[0].title.startswith("TIME_WAIT")   # 无关的留在节这一层
    assert [lg["after_title"].startswith(("数据偏移与窗口字段", "TIME_WAIT")) for lg in logs] == [True, True]  # 元信息补点不记日志
    assert any("元信息" in p["detail"] for p in pending) and not any(p["flag"] for p in pending)


def test_added_point_is_not_logged_when_it_cannot_be_placed():
    sm = SectionMap(section_title="3.3 TCP", nodes=[_point(f"知识点 {i}") for i in range(gate.MAX_CHILDREN)])
    for n in sm.nodes:                                # 每个知识点子节点都塞满
        n.children = [_node(f"子节点 {j}") for j in range(gate.MAX_CHILDREN)]
    sm, logs, pending = apply_findings(sm, [_add("TIME_WAIT 等待 2MSL 的原因")], "第3章", SECTION, {4, 5, 6}, 221, TB_TEXT)
    assert logs == [] and len(sm.nodes) == gate.MAX_CHILDREN
    assert pending and "补点未安置" in pending[0]["detail"]


# ---------- 考点出处的页码必须真实存在 ----------

def test_evidence_page_numbers_must_exist_in_the_material():
    assert exam_focus.ground_evidence("期末重点 P3 六、名词解释", {1}) == "期末重点 六、名词解释"
    assert exam_focus.ground_evidence("期末重点 第1页 三、简答题", {1}) == "期末重点 第1页 三、简答题"
    assert exam_focus.ground_evidence("2024—2025 一、选择题（关于 UDP）", {1}) == "2024—2025 一、选择题（关于 UDP）"
    assert exam_focus.ground_evidence("真题 第12页", {1, 2}) == "真题"
    assert exam_focus.ground_evidence("真题 p2 第二题", {1, 2}) == "真题 p2 第二题"
    assert exam_focus.ground_evidence("", {1}) == ""


async def test_focus_prompt_carries_page_markers_and_grounded_evidence(monkeypatch, tmp_path):
    (tmp_path / "重点.txt").write_text("一、选择题：UDP 与 TCP 的特点对比", encoding="utf-8")
    seen: dict = {}

    async def fake(db, role, system, user, schema, **kw):
        seen["user"] = user
        return ExamFocus(points=[ExamPoint(topic="UDP 与 TCP 对比", evidence="期末重点 第3页 一")])

    monkeypatch.setattr(exam_focus, "chat_json", fake)
    focus = await exam_focus.extract_exam_focus(None, [str(tmp_path / "重点.txt")])
    assert "[第1页]" in seen["user"] and "一、选择题" in seen["user"]   # 模型拿得到页码标记
    assert focus.points[0].evidence == "期末重点 一"                  # 资料只有 1 页：编出来的「第3页」被删


def test_read_focus_pages_splits_pdf(tmp_path):
    import fitz

    doc = fitz.open()
    doc.new_page().insert_text((72, 96), "page one")
    doc.new_page().insert_text((72, 96), "page two")
    pdf = tmp_path / "真题.pdf"
    doc.save(str(pdf))
    doc.close()
    pages = exam_focus.read_focus_pages(str(pdf))
    assert len(pages) == 2 and "page one" in pages[0] and "page two" in pages[1]


# ---------- golden 短标注 ----------

def test_short_golden_label_names_the_node_it_starts_with():
    nodes = [
        ("传输层的两大职责：可靠传输与流量控制、拥塞控制", [3]),
        ("流量控制：接收窗口 rwnd 限制发送方的发送速率", [19]),
    ]
    assert match_title("流量控制", nodes) == nodes[1]      # 不能谁在树里靠前就算谁
    assert match_title("拥塞控制", nodes) == nodes[0]      # 只有一个候选包含它时照常匹配
    assert match_title("TCP 的特点", nodes) is None


def test_audit_reviews_vague_shell_nodes():
    """只有一两个泛泛的词、读不出内容的空壳节点（「主要」「其他」）必须进定向复核——改成能读懂的陈述或删掉。

    短本身不是问题：层次导图里「球形」「抗体」「脂溶性高」「一次性给完糖」都是合格的细节节点；
    判断看的是标题是不是那几个空话，不再看 content 有没有写满 20 字（知识现在都写在子节点上）。
    """
    from app.agents.audit import collect_high_risk, is_vague_statement

    src = [SourceRef(type="ppt", ppt_page=9)]
    point = MapNode(title="粗面内质网", kind="point", content="", sources=src, children=[
        MapNode(title="主要", kind="extension", sources=src),
        MapNode(title="多呈扁平囊状", kind="extension", sources=src),
    ])
    group = MapNode(title="其他", kind="group", sources=src, children=[
        MapNode(title="甲", kind="extension", sources=src),
        MapNode(title="乙", kind="extension", sources=src),
    ])
    assert is_vague_statement(point.children[0]) and not is_vague_statement(point.children[1])
    assert not is_vague_statement(group) and not is_vague_statement(point)   # 分类标签叫「其他」没问题
    assert collect_high_risk([point, group], None) == ["主要"]


def test_tied_bigram_coverage_takes_the_longer_shared_prefix():
    """第二轮实测：「TCP 的特点」对两个节点的覆盖率都是 3/5，被树里靠前的那个抢走，报成页码偏差。"""
    nodes = [
        ("两大传输协议：UDP 与 TCP 的对比", [4]),   # 只共享「TCP」
        ("TCP 的五大基本特征", [8]),               # 共享「TCP 的」
    ]
    assert match_title("TCP 的特点", nodes) == nodes[1]
