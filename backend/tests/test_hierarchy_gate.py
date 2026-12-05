"""层次感闸门（app/quality/hierarchy.py）：把「导图太浅」从只靠提示词变成程序化检查。

参照是用户手做的导图：节以下最深 7 层、第 3 层及更深占 68%、有下级的节点占 39%。
判定线 = 参照 × 0.75，和 scripts/content_depth.py 打印的「明显低于参考」是同一条线。
"""
from app.quality import hierarchy
from app.schemas.pipeline import MapNode, SourceRef


def _src(ppt=5, textbook=None) -> list[SourceRef]:
    out = [SourceRef(type="ppt", ppt_page=ppt)]
    if textbook:
        out.append(SourceRef(type="textbook", chapter="第3章", start_page=textbook))
    return out


def _leaf(title: str) -> MapNode:
    return MapNode(title=title, kind="extension", sources=_src())


def _deep_tree(layers: int = 6, fanout: int = 2, textbook_top=False) -> list[MapNode]:
    """满树：每个内部节点 fanout 个下级、共 layers 层（内部节点是知识点，叶子是细节）。"""
    def build(layer: int) -> list[MapNode]:
        if layer == layers:
            return [_leaf(f"细节{layer}-{i}") for i in range(fanout)]
        return [
            MapNode(title=f"概念{layer}-{i}", kind="point",
                    sources=_src(textbook=200 if textbook_top and layer == 1 else None),
                    children=build(layer + 1))
            for i in range(fanout)
        ]
    return build(1)


def _flat_section(n_concepts: int = 6, n_facts: int = 5, title="平铺概念", textbook_top=False) -> list[MapNode]:
    """一步到底的节：知识点下面直接平铺并列细节，中间没有任何分组。"""
    return [
        MapNode(title=f"{title}{i}", kind="point",
                sources=_src(ppt=2, textbook=200 if textbook_top else None),
                children=[_leaf(f"事实{i}-{j}") for j in range(n_facts)])
        for i in range(n_concepts)
    ]


# ---------- 量法 ----------

def test_section_shape_counts_the_first_layer_below_the_section():
    """节下面第一层的知识点也要算进去、层数从它起算。

    shape() 量的是 roots **以下**的节点；曾经直接把「节的子节点」当 roots，于是第一层整体漏掉、
    层数差一层——样板课逐节量出来 694 个节点，比课级口径的 728 正好少掉各节顶层的 34 个。
    """
    nodes = [
        MapNode(title="概念A", kind="point", sources=_src(), children=[_leaf("事实1"), _leaf("事实2")]),
        MapNode(title="方面", kind="group", sources=_src(), children=[_leaf("事实3"), _leaf("事实4")]),
    ]
    s = hierarchy.section_shape(nodes)
    assert s["节以下节点数"] == 6 and s["每层节点数"] == {1: 2, 2: 4}
    assert s["最深层数"] == 2 and s["平均深度"] == 1.67


def test_well_formed_deep_section_has_no_issues():
    assert hierarchy.hierarchy_issues(_deep_tree()) == []
    assert hierarchy.hierarchy_penalty(_deep_tree()) == 0.0


# ---------- 判定 ----------

def test_flat_section_is_reported_with_named_nodes():
    issues = hierarchy.hierarchy_issues(_flat_section())
    text = "\n".join(issues)
    assert any("层次太浅" in i and "第 2 层" in i for i in issues)      # 带着当前值
    assert any("第 3 层及更深只占 0%" in i for i in issues)
    assert any("有下级的节点只占 17%" in i for i in issues)
    assert "并列细节" in text and "平铺概念3" in text                  # 指名道姓，模型才知道改哪里
    assert not any("子节点过多" in i for i in issues)                  # 6 个知识点、5 条细节都不到 8


def test_wide_node_is_reported():
    wide = MapNode(title="首部字段", kind="point", sources=_src(), children=[
        MapNode(title=f"字段{k}", kind="point", sources=_src(), children=[_leaf("取值")]) for k in range(9)
    ])
    issues = hierarchy.hierarchy_issues(_deep_tree() + [wide])
    assert any("子节点过多" in i and "首部字段" in i for i in issues)


def test_group_with_content_underneath_is_not_flat():
    """分类标签下面直接挂内容正是要的形态，不算「一步到底」——只有知识点下面平铺才算。"""
    nodes = _deep_tree()
    nodes[0].children = [MapNode(title="报文段字段", kind="group", sources=_src(),
                                 children=[_leaf(t) for t in ("SYN=1", "seq=x", "ack=y", "ACK=1", "窗口")])]
    assert not any("并列细节" in i for i in hierarchy.hierarchy_issues(nodes))


def test_tiny_and_question_sections_are_exempt():
    assert hierarchy.hierarchy_issues(_flat_section(n_concepts=2)) == []            # 12 个节点：内容很少的小节
    big = _flat_section()
    assert hierarchy.hierarchy_issues(big) != []
    assert hierarchy.hierarchy_issues(big, "3.7 思考题") == []                      # 题类天然是平的
    assert hierarchy.hierarchy_issues(big, "课后习题") == []


def test_section_root_spread_flat_is_reported_too():
    """节下面直接平铺一堆叶子知识点、不分方面：同样是层次没做出来。"""
    nodes = [_leaf(f"并列知识点{i}") for i in range(9)] + _deep_tree()
    issues = hierarchy.hierarchy_issues(nodes)
    assert any("子节点过多" in i and "（节根）11 个" in i for i in issues)   # 9 个并列 + 深树的 2 个根


# ---------- 罚分：回炉后用它比较新旧两版 ----------

def test_penalty_rewards_depth_and_is_zero_when_ok():
    four, five, six = hierarchy.hierarchy_penalty(_deep_tree(4)), hierarchy.hierarchy_penalty(_deep_tree(5)), hierarchy.hierarchy_penalty(_deep_tree(6))
    assert four > five > six == 0.0
    assert hierarchy.hierarchy_penalty(_flat_section()) > four       # 最浅的罚得最重


def test_floor_is_rounded_like_the_metrics():
    """指标是两位小数，判定线也取两位：否则 0.29 会卡在 0.2925 上被判不合格（样板课 3.5 节实测）。"""
    assert hierarchy._FLOOR["有下级的节点占比"] == 0.29
    assert hierarchy._FLOOR["最深层数"] == 5.25
