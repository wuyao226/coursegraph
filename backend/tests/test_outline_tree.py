"""结构骨架：切节合并、目录页识别、节→主题归类、嵌套入库。"""
import asyncio

import pytest
from sqlalchemy import select

from app.models.entities import Course, KnowledgeNode
from app.pipeline import outline_tree, runner
from app.pipeline.pptx_track import (
    Agenda,
    AgendaTopic,
    SectionPlan,
    SlideCard,
    _number_key,
    detect_agenda,
    split_by_title_numbers,
    split_sections,
)
from app.schemas.pipeline import MapNode, SectionMap, SourceRef


def _card(page: int, title: str, bullets: list[str] | None = None) -> SlideCard:
    return SlideCard(page=page, title=title, bullets=bullets or [])


def _point(title: str, children: list[MapNode] | None = None) -> MapNode:
    return MapNode(
        title=title, kind="point", sources=[SourceRef(type="ppt", ppt_page=1)],
        children=children or [],
    )


def _result(title: str, plan_idx: int, nodes: list[MapNode]) -> runner.SectionResult:
    return runner.SectionResult(
        title, SectionMap(section_title=title, nodes=nodes),
        plan_idx=plan_idx, order=plan_idx,
    )


# ---------- 切节 ----------

def test_consecutive_same_numbering_is_one_section():
    cards = [
        _card(1, "第3章 传输层"),
        _card(2, "一、概述"), _card(3, "一、概述"), _card(4, "一、概述"),
        _card(5, "二、细节"), _card(6, "二、细节"),
        _card(7, "三、小结"),
    ]
    plans = split_by_title_numbers(cards)
    assert [p.pages for p in plans] == [[1, 2, 3, 4], [5, 6], [7]]
    assert [p.title for p in plans] == ["一、概述", "二、细节", "三、小结"]


def test_full_number_key_does_not_merge_parent_and_child():
    cards = [
        _card(1, "3.3 传输控制协议"), _card(2, "3.3.1 停止等待协议"), _card(3, "3.3.2 后退N帧"),
        _card(4, "3.4 小结"),
    ]
    plans = split_by_title_numbers(cards)
    assert [p.title for p in plans] == ["3.3 传输控制协议", "3.3.1 停止等待协议", "3.3.2 后退N帧", "3.4 小结"]


def test_detect_agenda_from_repeated_contents_slides():
    bullets = ["药物分子的跨膜转运★ ★", "药物的体内过程★ ★ ★", "房室模型", "www.rapidppt.com"]
    cards = [
        _card(1, "封面"),
        _card(2, "目  录", bullets), _card(4, "目  录", bullets),
        _card(5, "一、药物通过细胞膜的方式"), _card(6, "二、影响药物通透因素"),
        _card(7, "目  录", bullets),
        _card(8, "药物的体内过程"),
    ]
    agenda = detect_agenda(cards)
    assert agenda is not None
    assert [t.title for t in agenda.topics] == ["药物分子的跨膜转运", "药物的体内过程", "房室模型"]
    assert agenda.pages == [2, 4, 7]


def test_agenda_page_splits_section_and_takes_a_real_title():
    bullets = ["药物分子的跨膜转运", "药物的体内过程"]
    cards = [
        _card(1, "封面"),
        _card(2, "目  录", bullets),
        _card(3, "一、药物通过细胞膜的方式"),
        _card(4, "二、影响药物通透细胞膜的因素"),
        _card(5, "目  录", bullets),
        _card(6, "药物的体内过程"),
        _card(7, "一、吸收"),
        _card(8, "二、分布"),
    ]
    agenda = detect_agenda(cards, min_pages=2)
    plans = split_sections(cards, agenda)
    titles = [p.title for p in plans]
    # 开场目录页（P2）不切；P5 的目录页切出「药物的体内过程」一节
    assert "药物的体内过程" in titles
    assert titles[0] == "一、药物通过细胞膜的方式"
    body = next(p for p in plans if p.title == "药物的体内过程")
    assert body.pages == [5, 6]


# ---------- 结构树 ----------

def test_draft_tree_groups_by_agenda_topic():
    plans = [
        SectionPlan("一、药物通过细胞膜的方式", [1]),
        SectionPlan("二、影响药物通透细胞膜的因素", [2]),
        SectionPlan("药物的体内过程", [3]),
        SectionPlan("一、吸收", [4]),
        SectionPlan("房室模型", [5]),
    ]
    agenda = Agenda(topics=[AgendaTopic("药物分子的跨膜转运"), AgendaTopic("药物的体内过程"),
                            AgendaTopic("房室模型")], pages=[1])
    tree = outline_tree._draft(plans, agenda)
    assert [n.title for n in tree] == ["药物分子的跨膜转运", "药物的体内过程", "房室模型"]
    # 同名小节并入主题节点自身，不重复套一层
    assert tree[1].plans == [2]
    assert [c.title for c in tree[1].children] == ["一、吸收"]
    assert tree[2].plans == [4]
    # 没命中的小节按顺序挂到前面的主题
    assert [c.title for c in tree[0].children] == ["一、药物通过细胞膜的方式", "二、影响药物通透细胞膜的因素"]


def test_build_outline_uses_model_tree(monkeypatch, db):
    plans = [SectionPlan("一、吸收", [1]), SectionPlan("二、分布", [2]),
             SectionPlan("三、代谢", [3]), SectionPlan("房室模型", [4])]
    agenda = Agenda(topics=[AgendaTopic("药物的体内过程")], pages=[1])

    async def fake_chat_json(db_, role, system, user, schema, **kw):
        assert role == "outline_group"
        return schema.model_validate({"nodes": [
            {"title": "第二节 药物的体内过程", "plans": [], "children": [
                {"title": "一、吸收", "plans": [0]},
                {"title": "二、分布", "plans": [1]},
            ]},
            {"title": "第三节 药物代谢动力学", "plans": [], "children": [
                {"title": "三、代谢", "plans": [2]},
                {"title": "房室模型", "plans": [3]},
            ]},
        ]})

    monkeypatch.setattr(outline_tree, "chat_json", fake_chat_json)
    tree = asyncio.run(outline_tree.build_outline(db, "第二章", plans, agenda, None))
    assert [n.title for n in tree] == ["第二节 药物的体内过程", "第三节 药物代谢动力学"]
    assert tree[0].children[0].plans == [0]


def test_no_agenda_keeps_two_levels_without_model_call(db, monkeypatch):
    """没有目录页的课件不建骨架（也不调模型）：保持章 → 节两层。"""
    called = []

    async def boom(*a, **kw):
        called.append(1)
        raise AssertionError("不该调用模型")

    monkeypatch.setattr(outline_tree, "chat_json", boom)
    plans = [SectionPlan("3.1 UDP", [1]), SectionPlan("3.2 TCP", [2])]
    assert asyncio.run(outline_tree.build_outline(db, "第3章", plans, None, None)) is None
    assert not called


def test_build_outline_falls_back_to_agenda_on_model_error(monkeypatch, db):
    plans = [SectionPlan("一、吸收", [1]), SectionPlan("药物的体内过程", [2])]
    agenda = Agenda(topics=[AgendaTopic("药物的体内过程")], pages=[1])

    async def boom(*a, **kw):
        from app.services.llm import LLMError

        raise LLMError("boom")

    monkeypatch.setattr(outline_tree, "chat_json", boom)
    logs: list[str] = []
    tree = asyncio.run(outline_tree.build_outline(db, "第二章", plans, agenda, None, on_log=logs.append))
    assert [n.title for n in tree] == ["药物的体内过程"]
    assert tree[0].plans == [1]          # 同名初步节并入主题节点
    assert any("归类失败" in m for m in logs)


def test_model_tree_dedupes_and_parks_missing_plans():
    plans = [SectionPlan(f"小节{i}", [i]) for i in range(3)]
    raw = outline_tree._RawOutline.model_validate({"nodes": [
        {"title": "第一节", "plans": [], "children": [
            {"title": "A", "plans": [0, 0]},          # 重复 → 只留一次
            {"title": "B", "plans": [9]},             # 越界 → 丢弃
        ]},
    ]})
    logs: list[str] = []
    tree = outline_tree._validate(raw, plans, logs.append)
    plans_in_tree = outline_tree._collect_plans(tree)
    assert sorted(set(plans_in_tree)) == [0, 1, 2]
    assert tree[-1].title == "其他"               # 1、2 没被归位 → 挂「其他」
    assert any("重复出现" in m for m in logs)


# ---------- 入库层级 ----------

def test_rebuild_nodes_builds_chapter_section_topic_tree(db):
    course = Course(id="c-outline", name="药理", data_dir="/nonexistent")
    db.add(course)
    results = [
        _result("一、吸收", 0, [_point("吸收途径")]),
        _result("二、分布", 1, [_point("血浆蛋白结合")]),
        _result("药物的体内过程", 2, [_point("体内过程总述")]),
    ]
    outline = [
        outline_tree.OutlineItem("第二节 药物的体内过程", plans=[],
                                 children=[outline_tree.OutlineItem("药物的体内过程", plans=[2]),
                                           outline_tree.OutlineItem("一、吸收", plans=[0]),
                                           outline_tree.OutlineItem("二、分布", plans=[1])]),
    ]
    runner._rebuild_nodes(db, course, "第二章", results, outline)
    db.commit()
    nodes = {n.title: n for n in db.execute(select(KnowledgeNode)).scalars().all()}

    chapter = nodes["第二章"]
    sec = nodes["第二节 药物的体内过程"]
    assert sec.parent_id == chapter.id and sec.kind == "section"
    # 同名小节（药物的体内过程）就是它自己的节点，知识点直接挂在这一层下面（不再多套一层）
    topic = nodes["药物的体内过程"]
    assert topic.parent_id == sec.id
    assert nodes["体内过程总述"].parent_id == topic.id
    # 节以下按用户习惯去掉「一、」编号
    for t in ("吸收", "分布"):
        assert nodes[t].parent_id == sec.id
    assert nodes["吸收途径"].parent_id == nodes["吸收"].id


def test_rebuild_nodes_without_outline_stays_two_level(db):
    course = Course(id="c-flat", name="药理", data_dir="/nonexistent")
    db.add(course)
    runner._rebuild_nodes(db, course, "第二章", [_result("一、吸收", 0, [_point("吸收途径")])])
    db.commit()
    nodes = {n.title: n for n in db.execute(select(KnowledgeNode)).scalars().all()}
    assert nodes["一、吸收"].parent_id == nodes["第二章"].id


def test_tree_outline_uses_outermost_sections_only():
    nodes = [
        KnowledgeNode(id="ch", course_id="c", title="第二章", kind="chapter", order_idx=0),
        KnowledgeNode(id="sec", course_id="c", parent_id="ch", title="第二节", kind="section", order_idx=0),
        KnowledgeNode(id="topic", course_id="c", parent_id="sec", title="药物的体内过程", kind="section", order_idx=0),
        KnowledgeNode(id="p", course_id="c", parent_id="topic", title="首过消除", kind="point", order_idx=0),
    ]
    assert runner._tree_outline(nodes) == [("第二节", ["首过消除"])]


# ---------- 对齐后的节与初步节不一一对应 ----------

def _aligned(title: str, pages: list[int], plan_ids: list[int], order: int) -> runner.SectionResult:
    return runner.SectionResult(
        title, SectionMap(section_title=title, nodes=[_point(f"知识·{title}")]),
        plan_ids=plan_ids, order=order,
    )


def _outline_fixture() -> list[outline_tree.OutlineItem]:
    return [
        outline_tree.OutlineItem("第一节 药物跨膜转运", children=[
            outline_tree.OutlineItem("药物通过细胞膜的方式", [0]),
            outline_tree.OutlineItem("影响药物通透细胞膜的因素", [1]),
        ]),
        outline_tree.OutlineItem("第二节 药物的体内过程", [2], children=[
            outline_tree.OutlineItem("一、吸收（absorption）", [3]),
            outline_tree.OutlineItem("四、排泄（excretion）", [4]),
            outline_tree.OutlineItem("血药浓度与时间的关系（药-时曲线）", [5]),
        ]),
    ]


def _tree(db, course_id="c"):
    nodes = db.execute(select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)).scalars().all()
    kids: dict = {}
    for n in nodes:
        kids.setdefault(n.parent_id, []).append(n)
    by_title = {n.title: n for n in nodes}
    return nodes, kids, by_title


def test_merged_aligned_section_lands_in_the_lowest_node_without_empty_shell(db):
    """对齐模型把「药物的体内过程」和「一、吸收」并成一节（P5-7）：并出来的节挂在第二节下面，
    被并走的「吸收」不再建一个空节。"""
    course = Course(id="c-merge", name="药理", data_dir="/nonexistent")
    db.add(course)
    results = [
        _aligned("药物通过细胞膜的方式", [1, 2], [0], 0),
        _aligned("影响药物通透细胞膜的因素", [3, 4], [1], 1),
        _aligned("药物的体内过程：一、吸收（absorption）", [5, 6, 7], [2, 3], 2),
        _aligned("排泄（excretion）", [8], [4], 3),
        _aligned("血药浓度与时间的关系（药-时曲线）", [9, 10], [5], 4),
        _aligned("药物消除动力学", [11], [5], 5),
    ]
    runner._rebuild_nodes(db, course, "第二章", results, _outline_fixture())
    db.commit()
    nodes, kids, by_title = _tree(db, "c-merge")

    assert "吸收（absorption）" not in by_title                       # 被并走的初步节：不建空壳
    merged = by_title["药物的体内过程：一、吸收（absorption）"]
    sec2 = by_title["第二节 药物的体内过程"]
    assert merged.parent_id == sec2.id and merged.kind == "section"
    assert [n.title for n in kids[merged.id]] == ["知识·药物的体内过程：一、吸收（absorption）"]
    # 第二节下面：并进来的节在前，后面接本来就在这一节里的小节，序号不交错
    below = sorted(kids[sec2.id], key=lambda n: n.order_idx)
    assert [n.title for n in below] == ["药物的体内过程：一、吸收（absorption）", "排泄（excretion）",
                                        "血药浓度与时间的关系（药-时曲线）"]
    assert [n.order_idx for n in below] == [0, 1, 2]
    # 任何一层都没有空的结构节点，六个知识点都在
    assert all(kids.get(n.id) for n in nodes if n.kind == "section")
    assert sum(1 for n in nodes if n.kind == "point") == 6


def test_split_aligned_section_does_not_make_a_same_title_parent_and_child(db):
    """对齐模型把「血药浓度…」一节拆成两节：同名的那一节的知识点直接挂在这个节点下，
    只为拆出来的另一节建子节点，不再出现「血药浓度… → 血药浓度…」。"""
    course = Course(id="c-split", name="药理", data_dir="/nonexistent")
    db.add(course)
    results = [
        _aligned("药物通过细胞膜的方式", [1, 2], [0], 0),
        _aligned("影响药物通透细胞膜的因素", [3, 4], [1], 1),
        _aligned("药物的体内过程", [5], [2], 2),
        _aligned("排泄（excretion）", [8], [4], 3),
        _aligned("血药浓度与时间的关系（药-时曲线）", [9, 10], [5], 4),
        _aligned("药物消除动力学", [11], [5], 5),
    ]
    runner._rebuild_nodes(db, course, "第二章", results, _outline_fixture())
    db.commit()
    _, kids, by_title = _tree(db, "c-split")

    topic = by_title["血药浓度与时间的关系（药-时曲线）"]
    assert sorted((n.kind, n.title) for n in kids[topic.id]) == [
        ("point", "知识·血药浓度与时间的关系（药-时曲线）"),
        ("section", "药物消除动力学"),
    ]
    assert kids[by_title["药物消除动力学"].id][0].title == "知识·药物消除动力学"
    # 「吸收」这一支这次真的没有对齐结果（课件页 6、7 没进任何节）：同样不建空壳
    assert "吸收（absorption）" not in by_title


def test_section_spanning_two_outline_nodes_stays_under_the_chapter(db):
    """课件页跨了两个节的节，哪个结构节点都放不下：直接留在章下面，不丢内容。"""
    course = Course(id="c-span", name="药理", data_dir="/nonexistent")
    db.add(course)
    results = [_aligned("跨节的总览", [2, 5], [0, 2], 0)]
    runner._rebuild_nodes(db, course, "第二章", results, _outline_fixture())
    db.commit()
    nodes, kids, by_title = _tree(db, "c-span")

    chapter = by_title["第二章"]
    assert [n.title for n in kids[chapter.id]] == ["跨节的总览"]
    # 两个结构节点都没分到内容：不建只挂着空壳的「节」
    assert "第一节 药物跨膜转运" not in by_title and "第二节 药物的体内过程" not in by_title
    assert by_title["跨节的总览"].kind == "section"


# ---------- 编号写法 / 目录页判定 ----------

def test_numbering_without_trailing_space_still_splits():
    """中文课件常把编号和标题连着写：「2.1概述」「2.2、分布」「2.3．代谢」「一）吸收」。"""
    cards = [
        _card(1, "第2章"), _card(2, "2.1概述"), _card(3, "续页"),
        _card(4, "2.2、分布"), _card(5, "2.3．代谢"), _card(6, "一）吸收"), _card(7, "二）排泄"),
    ]
    plans = split_by_title_numbers(cards)
    assert [p.title for p in plans] == ["2.1概述", "2.2、分布", "2.3．代谢", "一）吸收", "二）排泄"]
    assert [p.pages for p in plans] == [[1, 2, 3], [4], [5], [6], [7]]
    # 以数字开头的普通标题不是编号
    assert _number_key("5G网络") == "" and _number_key("2型糖尿病") == ""
    # 入库时这些编号同样被去掉（节以下的标题不编号）
    assert runner._display_title("2.1概述") == "概述"
    assert runner._display_title("一）吸收") == "吸收"
    assert runner._display_title("5G网络的关键技术") == "5G网络的关键技术"


def test_repeated_bullets_without_a_contents_title_is_not_an_agenda():
    """要点相同的模板页（定义 / 分类 / 特点）重复出现，不是目录页。"""
    bullets = ["定义", "分类", "特点"]
    cards = [_card(p, "举例", bullets) for p in (3, 9, 15)]
    assert detect_agenda(cards) is None
    # 标题是「目录」的页只占少数时也不认
    cards[0] = _card(3, "目  录", bullets)
    assert detect_agenda(cards) is None
