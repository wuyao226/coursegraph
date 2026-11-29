"""语义审计直改单测：改写应用 / 闸门回退护栏 / 补点证据页校验 / 高风险收集。"""
import pytest

from app.agents.audit import apply_findings, collect_high_risk, parse_chapter_label
from app.pipeline import gate
from app.schemas.pipeline import AlignedSection, AuditFinding, MapNode, SourceRef

TB_TEXT = "--- [PAGE 214] ---\nTCP 是面向连接的、可靠的传输层协议。\n--- [PAGE 215] ---\n三次握手：SYN、SYN+ACK、ACK。"
SECTION = AlignedSection(title="3.2 TCP", slide_pages=[4, 5, 6], textbook_start=214, textbook_end=216)


def _node(**kw) -> MapNode:
    d = dict(
        title="TCP三次握手",
        kind="point",
        sources=[SourceRef(type="ppt", ppt_page=5), SourceRef(type="textbook", chapter="第3章", start_page=215)],
    )
    d.update(kw)
    return MapNode(**d)


def _sm(nodes: list[MapNode]):
    from app.schemas.pipeline import SectionMap

    return SectionMap(section_title="3.2 TCP", nodes=nodes)


def test_parse_chapter_label():
    assert parse_chapter_label("第3章 传输层") == "第3章"
    assert parse_chapter_label("第三章 脉管系统") == "第三章"
    assert parse_chapter_label("传输层") == "传输层"


def test_collect_high_risk():
    nodes = [
        _node(title="TCP握手", kind="point"),  # 普通点：不进高风险（无引文非考点）
        _node(title="定义节点", kind="definition"),  # 定义：全量
        _node(title="带引文节点", kind="point", content="教材说「面向连接的、可靠的传输层协议」"),  # 引文
        _node(title="考点", kind="point", priority=1),  # 高频考点
    ]
    titles = collect_high_risk(nodes, needs_audit=["TCP握手"])  # 低相似转述定向复核
    assert "定义节点" in titles and "带引文节点" in titles and "考点" in titles
    assert "TCP握手" in titles


def test_rewrite_applied_and_passes_gate():
    sm = _sm([_node()])
    findings = [
        AuditFinding(
            node_title="TCP三次握手", action="rewrite",
            issue="定义不准确",
            rewritten_title="TCP三次握手",
            rewritten_content="客户端与服务端通过三次报文交互建立可靠全双工连接",
            reason="依据教材P215修正表述", evidence_page=215,
        )
    ]
    sm2, logs, pending = apply_findings(sm, findings, "第3章", SECTION, {4, 5, 6}, 221, TB_TEXT)
    assert pending == []
    assert sm2.nodes[0].content.startswith("客户端与服务端")
    assert logs and logs[0]["action"] == "rewrite"
    assert logs[0]["before_content"] != logs[0]["after_content"]
    assert logs[0]["evidence_pages"] == "215"


def test_rewrite_failing_gate_is_rolled_back():
    """改写引入假引文 → 闸门拒绝 → 回退并标待人工（改写不能绕过红线）。"""
    sm = _sm([_node()])
    findings = [
        AuditFinding(
            node_title="TCP三次握手", action="rewrite", issue="x",
            rewritten_title="TCP三次握手",
            rewritten_content="教材原文「这句话根本不存在于任何一页教材里」",
            reason="r", evidence_page=215,
        )
    ]
    sm2, logs, pending = apply_findings(sm, findings, "第3章", SECTION, {4, 5, 6}, 221, TB_TEXT)
    assert logs == []                                   # 无变更入日志
    assert sm2.nodes[0].content == ""                   # 已回退
    assert pending and "未过闸门" in pending[0]["detail"]


def test_add_requires_valid_evidence_page():
    sm = _sm([_node()])
    good = AuditFinding(
        action="add", issue="漏点", rewritten_title="TIME_WAIT 等待 2MSL 原因",
        rewritten_content="保证最后一个 ACK 可达并让旧报文消逝",
        reason="slide P6 关键点遗漏", evidence_page=216,
    )
    bad = AuditFinding(
        action="add", issue="漏点", rewritten_title="无效补点",
        rewritten_content="x", reason="r", evidence_page=99999,
    )
    sm2, logs, pending = apply_findings(sm, [good, bad], "第3章", SECTION, {4, 5, 6}, 221, TB_TEXT)
    assert len(sm2.nodes) == 2                          # 只有 good 入树
    added = next(n for n in sm2.nodes if n.title.startswith("TIME_WAIT"))
    assert {s.type for s in added.sources} == {"textbook", "ppt"}
    assert logs[0]["action"] == "add"
    assert any("证据页" in p["detail"] for p in pending)


def test_rewrite_unknown_node_goes_pending():
    sm = _sm([_node()])
    f = AuditFinding(node_title="不存在的节点", action="rewrite", issue="i",
                     rewritten_title="t", rewritten_content="c", reason="r")
    _, logs, pending = apply_findings(sm, [f], "第3章", SECTION, {4, 5, 6}, 221, TB_TEXT)
    assert logs == [] and pending and "未找到" in pending[0]["detail"]
