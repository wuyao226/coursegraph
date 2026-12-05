"""确定性闸门单测：来源纯度正则 + 页码存在性 + 结构限制。"""
from app.schemas.pipeline import SOURCE_PATTERN, MapNode, SourceRef
from app.pipeline.gate import auto_fix, validate_section_map

PPT_PAGES = {1, 2, 3, 18, 19, 20}
TOTAL_TB = 400


def _node(**kw) -> MapNode:
    defaults = dict(
        title="TCP三次握手",
        kind="point",
        sources=[SourceRef(type="ppt", ppt_page=18)],
    )
    defaults.update(kw)
    return MapNode(**defaults)


def test_source_pattern_valid():
    assert SOURCE_PATTERN.match("来源：PPT P18")
    assert SOURCE_PATTERN.match("来源：PPT P18 | 教材第3章 P214-216")
    assert SOURCE_PATTERN.match("来源：教材第3章 P214")
    assert SOURCE_PATTERN.match("来源：PPT P19 | 教材 P215 | 录音 41:20")


def test_source_pattern_rejects_prose():
    assert not SOURCE_PATTERN.match("来源：教材第3章 P214 定义见上文")
    assert not SOURCE_PATTERN.match("PPT P18 | 教材 P214")          # 缺「来源：」前缀
    assert not SOURCE_PATTERN.match("来源：老师课上强调的重点")       # 纯文本混入注释


def test_valid_node_passes():
    n = _node(
        sources=[SourceRef(type="ppt", ppt_page=18),
                 SourceRef(type="textbook", chapter="第3章", start_page=214, end_page=216)]
    )
    assert validate_section_map([n], PPT_PAGES, TOTAL_TB) == []


def test_page_existence():
    n = _node(sources=[SourceRef(type="ppt", ppt_page=99)])       # PPT 页不存在
    errs = validate_section_map([n], PPT_PAGES, TOTAL_TB)
    assert any("PPT 页码不在本节范围内" in e for e in errs)

    n2 = _node(sources=[SourceRef(type="textbook", start_page=999)])  # 教材越界
    errs2 = validate_section_map([n2], PPT_PAGES, TOTAL_TB)
    assert any("越界" in e for e in errs2)


def test_structure_limits():
    long_title = _node(title="超" * 41)                      # 一个节点只写一条信息：超过 40 字即不合格
    assert any("标题超长" in e for e in validate_section_map([long_title], PPT_PAGES, TOTAL_TB))
    assert not any("标题超长" in e for e in validate_section_map([_node(title="超" * 40)], PPT_PAGES, TOTAL_TB))

    long_group = _node(kind="group", title="类" * 21, children=[_node(title="甲"), _node(title="乙")])
    assert any("标题超长" in e for e in validate_section_map([long_group], PPT_PAGES, TOTAL_TB))

    long_content = _node(content="字" * 501)
    assert any("内容超长" in e for e in validate_section_map([long_content], PPT_PAGES, TOTAL_TB))

    many = _node(children=[_node(title=f"子{i}", sources=[SourceRef(type="ppt", ppt_page=18)]) for i in range(13)])
    assert any("子节点过多" in e for e in validate_section_map([many], PPT_PAGES, TOTAL_TB))


def test_source_required():
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        MapNode(title="无源节点", sources=[])


def test_auto_fix_truncates():
    n = _node(title="超" * 120, content="字" * 600,
              children=[_node(title=f"c{i}", sources=[SourceRef(type="ppt", ppt_page=18)]) for i in range(15)])
    auto_fix([n])
    from app.pipeline.gate import TITLE_HARD_CEILING

    assert len(n.title) <= TITLE_HARD_CEILING                # 离谱的长标题兜底截断
    assert len(n.content) <= 500
    assert len(n.children) == 12


def test_auto_fix_leaves_repairable_titles_to_the_gate():
    """41~90 字、又拆不开的标题是「一个节点挤了多条信息」：代码不能悄悄截成半句，要原样留给闸门报错、让模型重写。"""
    from app.pipeline import gate

    n = _node(title="知" * 80)
    auto_fix([n])
    assert len(n.title) == 80
    assert any("标题超长" in e for e in gate.validate_section_map([n], PPT_PAGES, TOTAL_TB))


def test_auto_fix_promotes_top_level_knowledge_nodes_to_points():
    """真机实测：本地 3B 模型把顶层知识点标成 definition，整门课因此 0 个知识点——大纲看得见、
    一个都抽查不了。顶层知识型节点必须一律是 point；顶层流程图保持 figure（原图只挂在 figure 上）。"""
    definition = _node(kind="definition")
    extension = _node(kind="extension")
    steps = _node(kind="steps")
    figure = _node(kind="figure")
    auto_fix([definition, extension, steps, figure])
    assert [n.kind for n in (definition, extension, steps, figure)] == ["point", "point", "point", "figure"]
    # 顶层分类标签保持 group：只负责分组，不是可抽查的知识点
    group = _node(kind="group", children=[_node(title="甲"), _node(title="乙")])
    auto_fix([group])
    assert group.kind == "group"


def test_quote_punctuation_difference_is_not_fabrication():
    """引文比对只忽略标点：`FIN=1、seq=w、ack=u+1` 与课件里的 `FIN=1, seq=w, ack=u+1` 是同一句；
    换成 seq=v 就是编造。实测样板课里 5 个待确认节点有 2 个只是标点差异。"""
    from app.pipeline.gate import check_citations

    ppt = {18: "[P18] 第三次挥手：FIN=1, seq=w, ack=u+1"}
    n = _node(content="第三次挥手标注「FIN=1、seq=w、ack=u+1」")
    errs, _ = check_citations(n, "", "x", None, ppt)
    assert errs == []
    n2 = _node(content="第三次挥手标注「FIN=1、seq=v、ack=u+1」")
    errs2, _ = check_citations(n2, "", "x", None, ppt)
    assert any("引文不属实" in e for e in errs2)


# ---------- 图的形态：首选「概念 → 纯图子节点」，图是补充不是替代 ----------

def _fig(title="", ref="FIG1", *children) -> MapNode:
    return _node(title=title, kind="figure", image_ref=ref, children=list(children))


def test_figure_must_pick_an_image_from_the_asset_list():
    """原先 image_ref 解析不到也照样入库，导图里出现一个点开什么都没有的 🖼：没有选图的 figure 直接判不合格。"""
    errs = validate_section_map([_fig("握手状态机流程图", ref="")], PPT_PAGES, TOTAL_TB)
    assert any("图节点没有选 image_ref" in e for e in errs)
    assert validate_section_map([_fig("握手状态机流程图")], PPT_PAGES, TOTAL_TB) == []       # 图名节点自己带图


def test_only_a_figure_with_an_image_may_have_an_empty_title():
    errs = validate_section_map([_node(title="  ", kind="point")], PPT_PAGES, TOTAL_TB)
    assert any("节点没有标题" in e for e in errs)
    errs = validate_section_map([_node(title="", kind="group", children=[_node(title="甲"), _node(title="乙")])],
                                PPT_PAGES, TOTAL_TB)
    assert any("节点没有标题" in e for e in errs)
    concept = _node(children=[_fig("", "FIG1", _node(title="SYN=1, seq=x"))])    # 纯图子节点带一条图注：合法
    assert validate_section_map([concept], PPT_PAGES, TOTAL_TB) == []


def test_bare_image_node_must_hang_under_a_titled_concept():
    """图里的内容要用文字节点承载，所以纯图子节点不能悬空：不能直接挂在节下面，也不能挂在另一个图节点或没有标题的节点下。"""
    errs = validate_section_map([_fig()], PPT_PAGES, TOTAL_TB)
    assert any("纯图节点不能直接挂在节下面" in e for e in errs)

    nested = _node(title="报文段格式图", kind="figure", image_ref="FIG1", children=[_fig()])
    errs = validate_section_map([nested], PPT_PAGES, TOTAL_TB)
    assert any("纯图节点必须挂在带标题的概念之下" in e for e in errs)

    orphan = _node(title="", children=[_fig()])                 # 上位节点自己没有标题，图同样没有文字上下文
    errs = validate_section_map([orphan], PPT_PAGES, TOTAL_TB)
    assert sum("纯图节点必须挂在带标题的概念之下" in e for e in errs) == 1


def test_bare_image_error_is_recorded_on_that_node_only():
    """节点级待确认：挂错位置的是图节点自己，不连坐它的上位概念。"""
    from app.pipeline import gate

    ok = _node(children=[_fig()])
    stray = _fig()
    by = gate.collect_node_errors([ok, stray], PPT_PAGES, TOTAL_TB)
    assert set(by) == {id(stray)} and "纯图节点不能直接挂在节下面" in by[id(stray)][0]
