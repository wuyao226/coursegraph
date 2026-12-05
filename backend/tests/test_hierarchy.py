"""层次感导图（2026-11-28，按用户手做的导图反推的做法）的回归测试。

用户说「思维导图最重要的是层次感」。对照他手做的导图（节以下最深 7 层、平均深度 3.4、39% 的节点有下级），
程序原来的输出只有两层（知识点 → 并列的长句子）。这里锁住新的做法：
- 三种节点：分类标签 group / 知识点 point / 细节 extension（外加 figure）；
- 分类标签至少两个子节点，不成立的由代码收拢；
- 知识点可以在任意深度，掌握度、学情、出题、录音挂载、golden 评测都要跟得上；
- 一个节点只写一条信息（标题 ≤ 60 字），不再有「名称：要义」复合标题和正文段落。
"""
import json

import pytest
from sqlalchemy import select

from app.agents.audit import apply_findings, most_related_point
from app.models.entities import Course, KnowledgeNode, MasteryState, QuizSession
from app.pipeline import gate, runner
from app.quality import golden
from app.schemas.pipeline import (
    AlignedSection,
    AuditFinding,
    MapNode,
    QuizQuestion,
    SectionMap,
    SourceRef,
)


def _ppt(p):
    return SourceRef(type="ppt", ppt_page=p)


def _tb(a, b=None):
    return SourceRef(type="textbook", chapter="第3章", start_page=a, end_page=b)


SECTION = AlignedSection(title="3.2 用户数据报协议 UDP", slide_pages=[6, 7, 8, 9], textbook_start=5, textbook_end=7)
TB_TEXT = "--- [PAGE 5] ---\nUDP 是无连接的、尽最大努力交付的、面向报文的传输层协议。\n--- [PAGE 6] ---\nUDP 首部共 8 个字节。"


def _n(title, kind="extension", *children, ppt=6, tb=None):
    sources = [_ppt(ppt)] + ([tb] if tb else [])
    return MapNode(title=title, kind=kind, sources=sources, children=list(children))


def _udp_tree() -> SectionMap:
    """一小棵目标形状的树：标签 → 知识点 → 细节（共 4 个知识点、2 个分类标签）。

    3.2 用户数据报协议 UDP
    ├ UDP特点
    │ ├ 尽最大努力交付：不保证可靠交付  ├ 没有拥塞控制  └ 不保证按序到达
    │ └ 面向报文：保留应用层给的报文边界
    └ UDP首部
      ├ UDP 首部格式：固定 8 字节  ├ 源端口  └ 目的端口
      └ 校验和  └ 检验数据报在传输中是否出错
    """
    return SectionMap(section_title="3.2 用户数据报协议 UDP", nodes=[
        _n("UDP特点", "group",
           _n("尽最大努力交付：不保证可靠交付", "point", _n("没有拥塞控制"), _n("不保证按序到达"), tb=_tb(5)),
           _n("面向报文：保留应用层给的报文边界", "point", ppt=7, tb=_tb(5)),
           tb=_tb(5, 7)),
        _n("UDP首部", "group",
           _n("UDP 首部格式：固定 8 字节", "point", _n("源端口", ppt=7, tb=_tb(6)), _n("目的端口", ppt=7, tb=_tb(6)),
              ppt=7, tb=_tb(6)),
           _n("校验和", "point", _n("检验数据报在传输中是否出错"), ppt=8, tb=_tb(6)),
           ppt=7, tb=_tb(6)),
    ])


# ---------- 闸门：标签与标题的结构规则 ----------

def test_well_formed_hierarchy_passes_the_gate():
    sm = _udp_tree()
    assert gate.validate_section_map(
        sm.nodes, {6, 7, 8, 9}, 400, textbook_text=TB_TEXT, section_tb_range=(5, 7), require_textbook_source=True,
    ) == []


def test_group_needs_two_children():
    lonely = _n("UDP首部", "group", _n("UDP 首部格式：固定 8 字节", "point", ppt=7, tb=_tb(6)), ppt=7, tb=_tb(6))
    errs = gate.validate_section_map([lonely], {6, 7}, 400, textbook_text=TB_TEXT, section_tb_range=(5, 7))
    assert any("分类标签只有 1 个子节点" in e for e in errs)
    empty = _n("注意事项", "group", ppt=7, tb=_tb(6))
    errs = gate.validate_section_map([empty], {6, 7}, 400, textbook_text=TB_TEXT, section_tb_range=(5, 7))
    assert any("分类标签只有 0 个子节点" in e for e in errs)


def test_title_limits_by_kind():
    stmt = _n("知" * 41, "point", tb=_tb(5))
    assert any("标题超长" in e for e in gate.validate_section_map([stmt], {6}, 400, textbook_text=TB_TEXT))
    group = _n("类" * 21, "group", _n("甲"), _n("乙"), tb=_tb(5))
    assert any("标题超长" in e for e in gate.validate_section_map([group], {6}, 400, textbook_text=TB_TEXT))


# ---------- 挤了多条信息的标题：代码在句读处拆成上下级 ----------

def test_split_packed_title_name_and_content():
    """「名称：内容」：名称留作节点，内容按子句拆成下级；只有一个子句且不长时不动。"""
    assert gate.split_packed_title("源端口：需要对方回信时选用，不需要时置为全 0") == (
        "源端口", ["需要对方回信时选用", "不需要时置为全 0"],
    )
    assert gate.split_packed_title("源端口：需要对方回信时选用") is None
    assert gate.split_packed_title("可靠传输：用序号、确认和重传等机制把不可靠的底层服务变成可靠的服务") == (
        "可靠传输", ["用序号、确认和重传等机制把不可靠的底层服务变成可靠的服务"],   # 「、」不是子句边界
    )
    assert gate.split_packed_title("例如：接收方收到报文段，发送方重传报文段") is None      # 「例如」不是名称
    assert gate.split_packed_title("比例 1:2 的混合液需要先摇匀") is None                   # 数字间的冒号不是「名称：内容」


def test_split_packed_title_long_clause_lists():
    """没有名称的过长标题：第一个分句留作节点，其余分句作为它的细化；拆不了的交给闸门。"""
    t = "把应用程序交下来的数据看成无结构的字节流，并不关心应用层的报文边界"
    assert gate.split_packed_title(t) == ("把应用程序交下来的数据看成无结构的字节流", ["并不关心应用层的报文边界"])
    assert gate.split_packed_title("FIN=1、ACK=1、seq=w、ack=u+1，进入 LAST-ACK 状态") == (
        "FIN=1、ACK=1、seq=w、ack=u+1", ["进入 LAST-ACK 状态"],
    )
    assert gate.split_packed_title("短标题，也很短") is None               # 不超过 30 字：不动
    assert gate.split_packed_title("知" * 45) is None                       # 太长但没有句读：拆不了


def test_split_packed_titles_builds_children_and_keeps_sources():
    """实测第一轮：「第二次握手：…，…」超过 60 字被标待确认，审计员看不到它、又补了一遍，知识点出现两次。
    代码在句读处拆开：标题变短、多出一层，也不留待确认的洞。"""
    n = _n("第二次握手：服务端回复 SYN+ACK 报文段，进入 SYN-RCVD 状态", "point", _n("原有的子节点"), ppt=7, tb=_tb(6))
    label = _n("组", "group", n, _n("乙"), tb=_tb(5))
    assert gate.split_packed_titles([label]) == 1
    assert n.title == "第二次握手"
    assert [c.title for c in n.children] == ["服务端回复 SYN+ACK 报文段", "进入 SYN-RCVD 状态", "原有的子节点"]
    assert [c.kind for c in n.children[:2]] == ["extension", "extension"]
    assert n.children[0].sources == n.sources and n.children[0].sources[0] is not n.sources[0]   # 沿用溯源，不共享对象
    assert gate.split_packed_titles([label]) == 0                          # 幂等
    # 分类标签和图节点不拆；拆了会让子节点超过上限的也不拆（不能挤掉原有的子节点）
    titled = _n("甲：乙，丙，丁", "group", _n("x"), _n("y"), tb=_tb(5))
    fig = _n("图：一部分，另一部分", "figure", tb=_tb(5))
    full = _n("概括：" + "甲，" * 11 + "乙", "point", *[_n(f"子{i}") for i in range(10)], tb=_tb(5))
    assert gate.split_packed_titles([titled, fig, full]) == 0
    assert titled.title.startswith("甲：") and full.title.startswith("概括：")
    fresh = _n("第二次握手：服务端回复 SYN+ACK 报文段，进入 SYN-RCVD 状态", "point", tb=_tb(6))
    gate.auto_fix([fresh])
    assert fresh.title == "第二次握手" and len(fresh.children) == 2       # auto_fix 里也会拆（先拆，后截断）


def test_depth_is_capped():
    node = _n("第 9 层", "point", tb=_tb(5))
    for i in range(8, 0, -1):                        # 第 8 层 … 第 1 层，逐层包起来
        node = _n(f"第 {i} 层", "point", node, tb=_tb(5))
    errs = gate.validate_section_map([node], {6}, 400, textbook_text=TB_TEXT)
    assert any("层级过深" in e for e in errs)
    assert gate.MAX_DEPTH == 8


def test_collapse_thin_groups_removes_empty_labels_and_hoists_only_children():
    only_child = _n("UDP首部", "group", _n("UDP 首部格式：固定 8 字节", "point", ppt=7, tb=_tb(6)), ppt=7, tb=_tb(6))
    empty = _n("注意事项", "group", ppt=7, tb=_tb(6))
    chain = _n("outer", "group", _n("inner", "group", _n("甲"), _n("乙")), tb=_tb(5))
    statement = _n("概括：三种类型", "point", _n("具体一"), tb=_tb(5))   # 陈述只有一个下级是正常的
    nodes = [only_child, empty, chain, statement]
    assert gate.collapse_thin_groups(nodes) == 3      # 首部、注意事项、outer
    assert [n.title for n in nodes] == ["UDP 首部格式：固定 8 字节", "inner", "概括：三种类型"]
    assert [c.title for c in nodes[1].children] == ["甲", "乙"]
    assert statement.children and gate.collapse_thin_groups(nodes) == 0   # 幂等；陈述不收拢


def test_auto_fix_keeps_groups_and_promotes_a_hoisted_detail_at_the_top():
    hoisted = _n("UDP 首部格式：固定 8 字节", "extension", ppt=7, tb=_tb(6))
    nodes = [_n("UDP首部", "group", hoisted, ppt=7, tb=_tb(6))]
    gate.auto_fix(nodes)
    assert [n.title for n in nodes] == ["UDP 首部格式：固定 8 字节"] and nodes[0].kind == "point"


# ---------- 审计补点按层次归位 ----------

def _apply(sm, findings):
    return apply_findings(sm, findings, "第3章", SECTION, {6, 7, 8, 9}, 400, TB_TEXT,
                          tb_pages_by_page={p: TB_TEXT for p in (5, 6, 7)}, section_tb_range=(5, 7))


def test_added_detail_goes_under_the_named_parent():
    sm = _udp_tree()
    f = AuditFinding(action="add", issue="漏了首部长度的含义", parent_title="UDP 首部格式：固定 8 字节",
                     rewritten_title="长度字段：首部加数据的总长度，最小值为 8", reason="教材 P6", evidence_page=6)
    sm, logs, pending = _apply(sm, [f])
    assert pending == [] and [lg["action"] for lg in logs] == ["add"]
    parent = sm.nodes[1].children[0]
    added = parent.children[-1]
    assert added.title.startswith("长度字段") and added.kind == "extension"     # 挂在知识点下的是细节
    assert [s.type for s in added.sources] == ["textbook", "ppt"] and added.sources[0].start_page == 6


def test_added_point_under_a_group_is_a_point():
    sm = _udp_tree()
    f = AuditFinding(action="add", issue="slide 关键点未入树", parent_title="UDP特点",
                     rewritten_title="无连接：发送数据前不需要建立连接", reason="slide P6", evidence_page=5)
    sm, logs, pending = _apply(sm, [f])
    assert pending == [] and len(logs) == 1
    added = sm.nodes[0].children[-1]
    assert added.kind == "point" and added.title.startswith("无连接")            # 挂在分类标签下的是独立知识点


def test_added_node_falls_back_when_no_parent_is_named():
    sm = _udp_tree()
    base = dict(action="add", issue="漏点", reason="r", evidence_page=6)
    related = AuditFinding(**base, parent_title="不存在的节点", rewritten_title="UDP 首部长度字段：最小值为 8 字节")
    unrelated = AuditFinding(**base, rewritten_title="TIME_WAIT 等待 2MSL 的原因")
    sm, logs, pending = _apply(sm, [related, unrelated])
    assert pending == [] and len(logs) == 2
    assert [n.title for n in sm.nodes] == ["UDP特点", "UDP首部", "TIME_WAIT 等待 2MSL 的原因"]
    assert sm.nodes[-1].kind == "point"                                          # 找不到相关的：留在节这一层当独立知识点
    parent = next(n for n in sm.nodes[1].children if n.title.startswith("UDP 首部格式"))
    assert parent.children[-1].title.startswith("UDP 首部长度字段")              # 指定的上位节点不存在：按相关度归位
    assert parent.children[-1].kind == "extension"


def test_added_node_is_not_attached_under_a_figure():
    sm = _udp_tree()
    fig = _n("UDP 首部示意图", "figure", ppt=7, tb=_tb(6))
    sm.nodes[1].children.append(fig)
    f = AuditFinding(action="add", issue="漏点", parent_title="UDP 首部示意图",
                     rewritten_title="TIME_WAIT 等待 2MSL 的原因", reason="r", evidence_page=6)
    sm, logs, pending = _apply(sm, [f])
    assert pending == [] and fig.children == [] and logs[0]["action"] == "add"
    assert sm.nodes[-1].title.startswith("TIME_WAIT")                            # 图下不挂补点，留在节这一层


def test_most_related_point_searches_the_whole_tree():
    hit = most_related_point(_udp_tree().nodes, "UDP 首部长度字段：最小值为 8 字节")
    assert hit is not None and hit.title.startswith("UDP 首部格式")             # 第 2 层的知识点，不是只看第一层
    assert most_related_point(_udp_tree().nodes, "完全无关的内容") is None


async def test_audit_is_told_which_nodes_are_skipped(monkeypatch):
    """待确认节点不出现在送审的子树里：必须告诉审计员它们还在树上，否则它会以为内容漏了再补一遍。"""
    from app.agents import audit
    from app.schemas.pipeline import AuditResult, SlideCard

    seen: dict = {}

    async def fake(db, role, system, user, schema, **kw):
        seen["user"] = user
        return AuditResult(findings=[])

    monkeypatch.setattr(audit, "chat_json", fake)
    cards = [SlideCard(page=6, title="UDP", bullets=["无连接"])]
    await audit.audit_section(None, "第3章", SECTION, _udp_tree(), cards, TB_TEXT, skip_titles={"尽最大努力交付：不保证可靠交付"})
    assert "暂不送审" in seen["user"] and "尽最大努力交付：不保证可靠交付" in seen["user"]
    assert "不要" in seen["user"]


def test_added_node_that_repeats_a_skipped_node_is_ignored():
    sm = _udp_tree()
    skipped = "第二次握手：服务端回复 SYN+ACK 报文段，进入 SYN-RCVD 状态"
    f = AuditFinding(action="add", issue="slide 关键点未入树", parent_title="三次握手的建立过程",
                     rewritten_title="第二次握手 服务端回复 SYN+ACK 报文段，进入 SYN-RCVD 状态", reason="r", evidence_page=6)
    sm, logs, pending = apply_findings(sm, [f], "第3章", SECTION, {6, 7}, 400, TB_TEXT, skip_titles={skipped})
    assert logs == [] and pending and "同一件事" in pending[0]["detail"] and not pending[0]["flag"]


def test_added_node_follows_a_node_that_was_renamed_in_the_same_round():
    """审计员先改写某节点、再往它下面补点时，补点可能还用旧标题指它：先改写、再补点，并认得旧标题。"""
    sm = _udp_tree()
    rewrite = AuditFinding(node_title="面向报文：保留应用层给的报文边界", action="rewrite", issue="标题是「名称：内容」",
                           rewritten_title="面向报文", reason="r", evidence_page=5)
    add = AuditFinding(action="add", issue="补它的下级", parent_title="面向报文：保留应用层给的报文边界",
                       rewritten_title="应用层交多长的报文就照样发送", reason="r", evidence_page=5)
    sm, logs, pending = _apply(sm, [add, rewrite])          # 故意把补点排在改写前面
    assert pending == [] and [lg["action"] for lg in logs] == ["rewrite", "add"]
    renamed = sm.nodes[0].children[1]
    assert renamed.title == "面向报文" and [c.title for c in renamed.children] == ["应用层交多长的报文就照样发送"]


def test_audit_rewrite_is_not_cut_to_half_a_sentence():
    """改写后的标题超过上限：不硬截成半句话，交给闸门拒绝、回退（节点标待人工，内容是审计前的原样）。"""
    sm = _udp_tree()
    f = AuditFinding(node_title="面向报文：保留应用层给的报文边界", action="rewrite", issue="i",
                     rewritten_title="知" * 45, reason="r", evidence_page=5)
    sm, logs, pending = _apply(sm, [f])
    assert logs == [] and pending and "未过闸门" in pending[0]["detail"] and pending[0]["flag"]
    assert sm.nodes[0].children[1].title == "面向报文：保留应用层给的报文边界"


# ---------- 入库、掌握度、录音挂载、出题 ----------

def test_tree_outline_collects_points_at_any_depth():
    nodes = [
        KnowledgeNode(id="s", course_id="c", title="3.2 UDP", kind="section", order_idx=0),
        KnowledgeNode(id="g", course_id="c", parent_id="s", title="UDP特点", kind="group", order_idx=0),
        KnowledgeNode(id="p1", course_id="c", parent_id="g", title="尽最大努力交付", kind="point", order_idx=0),
        KnowledgeNode(id="p2", course_id="c", parent_id="p1", title="没有拥塞控制", kind="point", order_idx=0),
        KnowledgeNode(id="e", course_id="c", parent_id="p1", title="不保证按序到达", kind="extension", order_idx=1),
    ]
    assert runner._tree_outline(nodes) == [("3.2 UDP", ["尽最大努力交付", "没有拥塞控制"])]


def _store_udp_tree(db, course_id="c-tree"):
    course = Course(id=course_id, name="计算机网络", data_dir="/nonexistent")
    db.add(course)
    runner._rebuild_nodes(db, course, "第3章", [runner.SectionResult("3.2 用户数据报协议 UDP", _udp_tree())])
    db.commit()
    return course


def test_rebuild_keeps_the_shape_and_gives_every_point_a_mastery_state(db):
    _store_udp_tree(db)
    by_title = {n.title: n for n in db.execute(select(KnowledgeNode)).scalars().all()}
    assert by_title["UDP特点"].kind == "group" and by_title["UDP特点"].parent_id == by_title["3.2 用户数据报协议 UDP"].id
    assert by_title["校验和"].kind == "point"                                        # 第 3 层的知识点
    assert by_title["检验数据报在传输中是否出错"].parent_id == by_title["校验和"].id     # 第 4 层照常入库
    states = {m.node_id for m in db.execute(select(MasteryState)).scalars().all()}
    points = {n.id for n in by_title.values() if n.kind == "point"}
    assert states == points and len(points) == 4


async def test_quiz_prompt_carries_the_subtree(db, monkeypatch):
    """知识都写在子节点上：出题与判分都要看得到下级，否则一道题只剩一句标题。"""
    from app.services import tutor

    course = Course(id="c-quiz", name="计算机网络", data_dir="/nonexistent")
    node = KnowledgeNode(course_id=course.id, title="UDP 首部格式：固定 8 字节", kind="point", sources=[])
    db.add_all([course, node])
    db.flush()
    for i, title in enumerate(("源端口", "目的端口", "校验和")):
        db.add(KnowledgeNode(course_id=course.id, parent_id=node.id, order_idx=i, title=title, kind="extension",
                             sources=[{"type": "ppt", "ppt_page": 7}]))
    db.commit()
    prompts: list[str] = []

    async def fake(db_, role, system, user, schema, **kw):
        prompts.append(user)
        return QuizQuestion(question="UDP 首部有哪几个字段？")

    monkeypatch.setattr(tutor, "chat_json", fake)
    monkeypatch.setattr(tutor, "_textbook_excerpt", lambda *a, **k: "（教材原文）")
    await tutor.start_quiz(db, node, course)
    assert "下属要点" in prompts[0] and "- 源端口" in prompts[0] and "- 校验和" in prompts[0]


def test_added_node_without_a_title_uses_its_content_not_a_placeholder():
    """实测最终一轮：审计员把事实写进 content、标题留空，树上留下两个叫「补充要点」的空壳节点。"""
    sm = _udp_tree()
    ok = AuditFinding(action="add", issue="漏点", parent_title="UDP首部",
                      rewritten_title="", rewritten_content="校验和字段为全 0 表示不计算校验和",
                      reason="r", evidence_page=6)
    empty = AuditFinding(action="add", issue="漏点", rewritten_title="", rewritten_content="  ", reason="r", evidence_page=6)
    sm, logs, pending = _apply(sm, [ok, empty])
    assert len(logs) == 1 and logs[0]["after_title"] == "校验和字段为全 0 表示不计算校验和"
    assert pending and "没有写出内容" in pending[0]["detail"]
    assert all(n.title != "补充要点" for n in sm.nodes[1].children)


def test_drop_repeated_children():
    """只是重复上级名字的子节点（图注里抄来的「可用窗口 → 可用窗口」）不增加信息；带下级的同名子节点保留。"""
    n = _n("可用窗口", "point", _n("可用窗口"), _n("窗口内尚未发送"), _n("可用窗口", "point", _n("下级")), tb=_tb(6))
    assert gate.drop_repeated_children([n]) == 1
    assert [c.title for c in n.children] == ["窗口内尚未发送", "可用窗口"]
    assert gate.drop_repeated_children([n]) == 0


def test_emphasis_is_mounted_under_a_group_target(db):
    """录音挂载的目标是分类标签时（「TIME_WAIT 状态」），课堂强调挂在标签下面，不是悬到节的最外层。"""
    from app.pipeline.audio_track import AudioMount, AudioMountResult, apply_audio_mounts, validate_mounts
    from app.pipeline.transcript import Segment, Transcript

    course = Course(id="c-audio", name="计算机网络", data_dir="/nonexistent")
    db.add(course)
    db.flush()
    sec = KnowledgeNode(id="s", course_id=course.id, title="3.4 三次握手", kind="section", order_idx=0)
    db.add(sec)
    db.flush()
    group = KnowledgeNode(id="g", course_id=course.id, parent_id="s", title="TIME_WAIT 状态", kind="group", order_idx=0)
    db.add(group)
    db.flush()
    lecture = Transcript(segments=[Segment(0, 8, "TIME_WAIT 的作用有两个，这个必考。")], duration=8, backend="test")
    suggested = AudioMountResult(mounts=[AudioMount(
        section_title="3.4 三次握手", node_title="TIME_WAIT 状态", time="00:00", point="TIME_WAIT 的作用有两个",
    )])
    result = validate_mounts(suggested, lecture)                       # 真实流程：先按转写核对，填好要点文本
    assert result.mounts[0].is_emphasis
    assert apply_audio_mounts(db, course.id, result)["emphasis_added"] == 1
    under_group = db.execute(select(KnowledgeNode).where(KnowledgeNode.parent_id == group.id)).scalars().all()
    under_section = db.execute(select(KnowledgeNode).where(KnowledgeNode.parent_id == sec.id)).scalars().all()
    assert len(under_group) == 1 and under_group[0].title.startswith("课堂强调：")
    assert [n.title for n in under_section] == ["TIME_WAIT 状态"]


def test_rewrite_lands_on_the_same_named_node_where_it_passes():
    """实测：一节里有三个「通信方式」（UDP、TCP 下各一个分类标签，对比里一个叶子）。审计员按标题改写成一句 30 字的话，
    落在分类标签上超过 20 字上限被拒——以前直接回退、还按标题标待确认，三个同名节点和整节连坐。
    现在逐个试：改写落在能过闸门的那个节点上；全都过不了才回退，并且只标第一个。"""
    sm = _udp_tree()
    leaf = _n("通信方式", "extension", ppt=7, tb=_tb(6))
    sm.nodes[1].children[0].children.append(leaf)                                   # 对比里的叶子
    g1 = _n("通信方式", "group", _n("一对一"), _n("多对一"), tb=_tb(6))
    sm.nodes[0].children.append(g1)                                                  # UDP 下的标签
    f = AuditFinding(node_title="通信方式", action="rewrite", issue="对比要说清两边的通信方式",
                     rewritten_title="知" * 30, reason="r", evidence_page=6)
    sm, logs, pending = _apply(sm, [f])
    assert pending == [] and len(logs) == 1 and logs[0]["action"] == "rewrite"
    assert leaf.title == "知" * 30 and g1.title == "通信方式" and len(g1.children) == 2
    # 全是分类标签、全都过不了：回退，只标第一个
    sm = _udp_tree()
    g2 = _n("通信方式", "group", _n("一对一"), _n("多对一"), tb=_tb(6))
    sm.nodes[0].children.append(g1)
    sm.nodes[1].children.append(g2)
    sm, logs, pending = _apply(sm, [AuditFinding(**{**f.model_dump(), "rewritten_title": "类" * 30})])
    assert logs == [] and len(pending) == 1 and pending[0]["flag"] and pending[0]["node"] is g1
    assert g1.title == "通信方式" and g2.title == "通信方式"


def test_gate_errors_belong_to_the_node_not_its_title(db):
    """同一个节里两个同名节点，只有一个真的出错：待确认标记只落在出错的那个上。"""
    good = _n("通信方式", "group", _n("一对一"), _n("多对一"), tb=_tb(6))
    bad = _n("通信方式", "group", _n("一对一"), ppt=99, tb=_tb(6))                  # ppt 页码越界
    bad.children.append(_n("多对一", ppt=7, tb=_tb(6)))
    by = gate.collect_node_errors([good, bad], {6, 7}, 400, textbook_text=TB_TEXT,
                                  section_tb_range=(5, 7))
    assert set(by) == {id(bad)} and gate.flagged_titles([good, bad], by) == {"通信方式"}
    course = Course(id="c-flag", name="计算机网络", data_dir="/nonexistent")
    db.add(course)
    runner._rebuild_nodes(db, course, "第3章", [runner.SectionResult("3.2 UDP", SectionMap(
        section_title="3.2 UDP", nodes=[good, bad]), {}, {id(bad): ["PPT 页码不在本节范围内：P99"]})])
    db.commit()
    rows = db.execute(select(KnowledgeNode)).scalars().all()
    groups = [n for n in rows if n.title == "通信方式"]
    assert sorted(n.pending_review for n in groups) == [False, True]      # 同名的两个标签只有出错的那个被标
    flagged = next(n for n in groups if n.pending_review)
    kid = next(n for n in rows if n.parent_id == flagged.id and n.title == "多对一")
    assert not kid.pending_review                                          # 出错节点的合法子节点不连坐


# ---------- 学情统计：任意深度的知识点都算进所在的节与章 ----------

@pytest.fixture
def nested_course(isolated_app):
    c, S = isolated_app
    cid = c.post("/api/courses", json={"name": "计算机网络", "chapter": "第3章 传输层"}).json()["id"]
    db = S()
    chapter = KnowledgeNode(course_id=cid, title="第3章 传输层", kind="chapter")
    db.add(chapter)
    db.flush()
    sec = KnowledgeNode(course_id=cid, parent_id=chapter.id, title="3.2 UDP", kind="section")
    db.add(sec)
    db.flush()
    group = KnowledgeNode(course_id=cid, parent_id=sec.id, title="UDP特点", kind="group", sources=[])
    db.add(group)
    db.flush()
    deep = KnowledgeNode(course_id=cid, parent_id=group.id, title="尽最大努力交付", kind="point",
                         sources=[{"type": "textbook", "chapter": "第3章", "start_page": 5}])
    db.add(deep)
    db.flush()
    db.add(MasteryState(node_id=deep.id, state="weak", streak=0))
    deep_child = KnowledgeNode(course_id=cid, parent_id=deep.id, title="没有拥塞控制", kind="point", sources=[])
    db.add(deep_child)
    db.flush()
    db.add(MasteryState(node_id=deep_child.id, state="reviewing", streak=1))
    db.commit()
    db.close()
    yield c, cid


def test_insights_count_nested_points_in_their_section(nested_course):
    c, cid = nested_course
    ins = c.get(f"/api/courses/{cid}/insights").json()
    assert ins["total_points"] == 2
    assert ins["sections"][0]["total"] == 2 and ins["sections"][0]["counts"] == {
        "mastered": 0, "reviewing": 1, "weak": 1, "unseen": 0,
    }
    assert {w["section_title"] for w in ins["weak_top"]} == {"3.2 UDP"}
    stats = next(x for x in c.get("/api/courses").json() if x["id"] == cid)["stats"]
    assert stats["total_points"] == 2


def test_cram_names_the_section_and_chapter_of_a_nested_point(nested_course):
    c, cid = nested_course
    items = {i["title"]: i for i in c.get(f"/api/courses/{cid}/cram").json()["items"]}
    assert items["没有拥塞控制"]["section_title"] == "3.2 UDP"
    assert items["没有拥塞控制"]["chapter"] == "第3章 传输层"
    kinds = [n["kind"] for n in c.get(f"/api/courses/{cid}/outline").json()["nodes"][0]["children"][0]["children"]]
    assert kinds == ["group"]


# ---------- golden 评测：按树的位置认节点 ----------

def test_golden_matches_a_branch_by_its_place_in_the_tree():
    """层次导图里知识点是具体陈述（「无连接：发送数据前不需要建立连接」），标注写的却是「UDP 的特点」：
    靠位置（「3.2 用户数据报协议 UDP › 特点」）认出它说的是哪个分支。"""
    nodes = [
        ("3.2 用户数据报协议 UDP", [5, 6, 7]),                        # 2 元组（旧口径）：只看标题
        ("无连接：发送数据前不需要建立连接", [5], "3.2 用户数据报协议 UDP UDP特点"),
        ("UDP特点", [5, 6, 7], "3.2 用户数据报协议 UDP"),            # 分类标签本身
    ]
    title, pages = golden.match_title("UDP 的特点", nodes)
    assert title == "UDP特点" and pages == [5, 6, 7]                    # 「特点」分支本身优先于它下面的陈述
    assert golden.match_title("完全无关", nodes) is None
    # 旧口径不受影响：2 元组的匹配结果与以前一致
    flat = [("传输层的两大职责：可靠传输与流量控制、拥塞控制", [3]), ("流量控制：接收窗口 rwnd 限制发送方的发送速率", [19])]
    assert golden.match_title("流量控制", flat) == flat[1]


def test_golden_citation_hits_when_any_same_named_node_cites_the_right_page():
    """同名节点出现在多个地方（「三次握手」在 3.4 节、本章小结、思考题里各有一个）：只要有一个的页码对得上就算命中。
    实测第二轮：树里「三次握手建立连接」正确引用了 P12，评测却抓到小结里引用 P23 的那个，误报了 5 条。"""
    nodes = [
        ("流量控制", [3], "第3章 3.1 传输层概述 重要职责"),
        ("三次握手", [23], "第3章 本章小结 连接管理"),
        ("TCP 报文段", [], "第3章 3.1 传输层概述 数据的封装与解封装"),
        ("三次握手建立连接", [12, 13], "第3章 3.4 TCP 连接的建立：三次握手"),
        ("TCP 报文段的首部格式", [9], "第3章 3.3 传输控制协议 TCP"),
        ("流量控制", [19, 20], "第3章 3.6 流量控制：接收窗口"),
    ]
    report = golden.eval_citations([
        golden.GoldenCitation("三次握手", 12),
        golden.GoldenCitation("TCP 报文段首部", 9),      # 标注省了「的」：说的是「TCP 报文段的首部格式」
        golden.GoldenCitation("流量控制", 19),          # 同名节点里有一个引用了 P19-20
        golden.GoldenCitation("滑动窗口", 11),          # 树里没有这个节点
    ], nodes)
    assert (report.hits, report.total) == (3, 4)
    assert [d.hit for d in report.details] == [True, True, True, False]
    assert report.details[0].matched == "三次握手建立连接→P[12, 13]"
    # 真错仍然抓得住：同名节点全都引用了别的页；没有教材溯源的短名节点（「TCP 报文段」）不能替它交差
    wrong = golden.eval_citations([golden.GoldenCitation("流量控制", 10), golden.GoldenCitation("TCP 报文段首部", 9)], nodes)
    assert not wrong.details[0].hit and wrong.details[0].note == "页码偏差超过容忍页数"
    assert wrong.details[1].matched == "TCP 报文段的首部格式→P[9]"


def test_path_nodes_carry_the_place_in_the_tree(db):
    course = _store_udp_tree(db, "c-golden")
    nodes = {n[0]: n for n in golden.path_nodes(db, course.id)}
    assert set(nodes) == {"UDP特点", "UDP首部", "尽最大努力交付：不保证可靠交付", "面向报文：保留应用层给的报文边界",
                          "UDP 首部格式：固定 8 字节", "校验和"}                   # 分类标签 + 任意深度的知识点；细节不算
    assert nodes["UDP特点"][2] == "第3章 3.2 用户数据报协议 UDP"
    assert nodes["UDP 首部格式：固定 8 字节"][1] == [6]
    assert nodes["校验和"][1] == [6]
    assert nodes["校验和"][2] == "第3章 3.2 用户数据报协议 UDP UDP首部"


# ---------- 合成提示词 ----------

async def test_synthesis_example_is_valid_json_with_real_pages(tmp_path, monkeypatch):
    """few-shot 用程序拼成合法 JSON（模型是照抄的），页码就是本节的真实页码。"""
    from app.pipeline import synthesizer
    from app.schemas.pipeline import SlideCard

    pages = tmp_path / "textbook" / "pages"
    pages.mkdir(parents=True)
    for p in (5, 6, 7):
        (pages / f"page_{p:04d}.txt").write_text(f"--- [PAGE {p}] ---\n教材第 {p} 页", encoding="utf-8")
    seen: dict = {}

    async def fake(db, role, system, user, schema, **kw):
        seen["system"], seen["user"] = system, user
        return SectionMap(section_title="3.2 用户数据报协议 UDP", nodes=[])

    monkeypatch.setattr(synthesizer, "chat_json", fake)
    section = AlignedSection(title="3.2 用户数据报协议 UDP", slide_pages=[6, 7], textbook_start=5, textbook_end=7)
    await synthesizer.synthesize_section(
        None, "第3章", section, [SlideCard(page=6, title="UDP")], str(tmp_path), chapter_label="第3章",
    )
    example = seen["user"].split("## 输出示例", 1)[1].split("\n输出格式同示例", 1)[0]
    parsed = json.loads(example[example.index("{"): example.rindex("}") + 1])
    assert parsed["section_title"] == "3.2 用户数据报协议 UDP"
    assert [n["kind"] for n in parsed["nodes"]] == ["group", "group"]
    first_point = parsed["nodes"][0]["children"][0]
    assert first_point["sources"] == [{"type": "ppt", "ppt_page": 6}, {"type": "textbook", "chapter": "第3章", "start_page": 5}]
    assert first_point["children"][0]["kind"] == "extension"
    assert "content" not in first_point                                     # 知识都写成节点，没有正文段落
    for rule in ("逐层细化", "分类标签", "每个节点只装一条信息", "宁可多分一层", "教材是血肉", "content 一律留空",
                 "不要把概念和它的事实揉成一句话", "不写「名称：内容」"):
        assert rule in seen["system"], rule


async def _run_synth(monkeypatch, tmp_path, *, assets=None, **kw) -> dict:
    """跑一次合成（模型是假的，只留下提示词）；教材页缓存按 P5~7 准备好。"""
    from app.pipeline import synthesizer
    from app.schemas.pipeline import SlideCard

    pages = tmp_path / "textbook" / "pages"
    pages.mkdir(parents=True, exist_ok=True)
    for p in (5, 6, 7):
        (pages / f"page_{p:04d}.txt").write_text(f"--- [PAGE {p}] ---\n教材第 {p} 页", encoding="utf-8")
    seen: dict = {}

    async def fake(db, role, system, user, schema, **_):
        seen["system"], seen["user"] = system, user
        return SectionMap(section_title="3.2 用户数据报协议 UDP", nodes=[])

    monkeypatch.setattr(synthesizer, "chat_json", fake)
    section = AlignedSection(title="3.2 用户数据报协议 UDP", slide_pages=[6, 7], textbook_start=5, textbook_end=7)
    await synthesizer.synthesize_section(
        None, "第3章", section, [SlideCard(page=6, title="UDP")], str(tmp_path),
        sec_assets=assets, chapter_label="第3章", **kw,
    )
    return seen


def _example(user: str) -> SectionMap:
    raw = user.split("## 输出示例", 1)[1].split("\n输出格式同示例", 1)[0]
    return SectionMap.model_validate(json.loads(raw[raw.index("{"): raw.rindex("}") + 1]))


async def test_synthesis_example_shows_the_figure_as_a_bare_image_child(tmp_path, monkeypatch):
    """示例里的图是形态 A：所解释的概念 → 纯图子节点（title 留空 + image_ref）→ 图注。
    这和用户手做的导图、和 XMind 自己写出来的结构一致；模型是照抄示例的。
    示例自己必须过硬闸门——否则模型照抄出来的整节都不合格。本节没有图资产时示例里不出现图节点。"""
    from app.pipeline import gate
    from app.pipeline.renderer import FigureAsset

    asset = FigureAsset(rel_path="resources/ppt_p06_crop1.png", page=6, width=420, height=300, origin="crop",
                        desc="UDP 首部格式", kind="table")
    seen = await _run_synth(monkeypatch, tmp_path, assets=[asset])
    assert "- FIG1: 第6页的表格图（420×300，UDP 首部格式）" in seen["user"]      # 清单带上图类型，模型知道这是表格图
    assert "首选：图作为它所解释的概念的子节点" in seen["system"] and "title 留空" in seen["system"]

    sm = _example(seen["user"])
    assert gate.validate_section_map(sm.nodes, {6, 7}, 400, section_tb_range=(5, 7)) == []

    def walk(n, parent):
        yield n, parent
        for c in n.children:
            yield from walk(c, n)

    figures = [(n, p) for top in sm.nodes for n, p in walk(top, None) if n.kind == "figure"]
    assert len(figures) == 1
    fig, parent = figures[0]
    assert fig.title == "" and fig.image_ref == "FIG1"
    assert parent.kind == "point" and parent.title                            # 挂在带标题的概念之下，不是悬在节这一层
    assert [c.kind for c in fig.children] == ["extension"] and "图注" in fig.children[0].title

    seen = await _run_synth(monkeypatch, tmp_path)
    assert "本节无已提取的图资产：不要创建 figure 节点" in seen["user"]
    assert all(n.kind != "figure" for top in _example(seen["user"]).nodes for n, _ in walk(top, None))


async def test_compact_retry_trims_breadth_not_depth(tmp_path, monkeypatch):
    """输出被截断时的精简重试：只减并列的数量，不压层次。
    旧提示词写着「节以下不超过 4 层」，和「大多数分支分到第 4~6 层」的目标打架。"""
    seen = await _run_synth(monkeypatch, tmp_path, compact=True)
    assert "不超过 4 层" not in seen["system"] + seen["user"]
    assert "不要压层次" in seen["user"] and "层数保持不变" in seen["user"] and "只减少并列的数量" in seen["user"]
    assert "输出体积限制" not in (await _run_synth(monkeypatch, tmp_path))["user"]     # 正常调用不带这段


async def test_synth_prompt_carries_the_layering_rules(tmp_path, monkeypatch):
    """合成提示词里的分层写法：每个概念先想有哪些方面、方面做分类标签；小主题不许一步到底；
    标签占比有下限也有上限（防堆标签）；子节点 ≥6 分组、≥8 不允许；单链是正常形态。"""
    system = (await _run_synth(monkeypatch, tmp_path))["system"]
    for rule in (
        "定义 / 特点 / 原因 / 机制 / 组成 / 条件 / 步骤 / 表现 / 例子 / 比较 / 注意",
        "小主题必须继续细分，不许一步到底",
        "分类标签占全部节点的 3%~7% 为宜",
        "同一节点有 6 个以上子节点时就按方面分组，8 个以上不允许",
        "单链（多限定的定义、机制链、推导）是正常形态",
        "实在找不到贴切的方面名时才平铺，不要硬造空标签",
        "大多数分支要分到第 4~6 层",
    ):
        assert rule in system, rule


def test_emphasis_node_title_is_cut_at_a_punctuation_mark():
    """录音挂载的「课堂强调」节点：导图上只看得到标题，不能把一句话拦腰截断（全文在 content 里）。"""
    from app.pipeline.audio_track import _short

    assert _short("短句不动") == "短句不动"
    long = "不能用两次握手是必考点，一个早已失效的连接请求报文延迟到达服务端，服务端发出确认就建立了连接，但客户端并没有发数据"
    t = _short(long)
    assert t.endswith("…") and not t.endswith("，…") and len(t) <= 51
    assert long.startswith(t[:-1])                                           # 是原句的前缀，在句读处断开
    assert _short("知" * 80) == "知" * 50 + "…"                              # 完全没有句读：才按长度截


def test_shape_report_measures_layers_below_the_section():
    from scripts.content_depth import shape

    kids = {"s": ["a", "b"], "a": ["a1"], "a1": [], "b": []}
    s = shape(lambda nid: kids.get(nid, []), ["s"], title_of=lambda nid: nid)
    assert s["节以下节点数"] == 3 and s["每层节点数"] == {1: 2, 2: 1}
    assert s["最深层数"] == 2 and s["有下级的节点占比"] == 0.33
    assert s["标题 ≤ 8 字占比"] == 1.0
