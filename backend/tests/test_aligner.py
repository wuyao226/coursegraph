"""粗对齐的对齐闸门单测（P6）。

实测背景：同一份样板课材料，第二轮把课件「3.3 TCP 可靠传输的基本原理」对到了教材 P16-17，
而目录里 3.3 是 P8-11（3.5 才从 P16 起）——区间整个落在自己编号的目录范围之外，光凭目录就能判定。
"""
import pytest

from app.pipeline import aligner
from app.pipeline.pptx_track import SectionPlan
from app.schemas.pipeline import AlignmentResult, AlignedSection, SlideCard, TocEntry
from app.services.llm import LLMUnreachable

TOTAL = 24
CARDS = [SlideCard(page=p) for p in range(1, 7)]


def _toc() -> list[TocEntry]:
    """样板课教材的目录（书签原样）：第3章 下 6 个编号节 + 小结 + 习题，共 24 页。"""
    return [TocEntry(title="第3章 传输层", page=3, children=[
        TocEntry(title="3.1 传输层概述", page=3, level=2),
        TocEntry(title="3.2 用户数据报协议 UDP", page=5, level=2),
        TocEntry(title="3.3 传输控制协议 TCP", page=8, level=2),
        TocEntry(title="3.4 TCP 连接管理", page=12, level=2),
        TocEntry(title="3.5 TCP 可靠传输的实现", page=16, level=2),
        TocEntry(title="3.6 流量控制与拥塞控制", page=19, level=2),
        TocEntry(title="本章小结", page=23, level=2),
        TocEntry(title="习题", page=24, level=2),
    ])]


def _sec(title: str, start: int, end: int, pages: list[int] | None = None) -> AlignedSection:
    return AlignedSection(title=title, slide_pages=pages or [1], textbook_start=start, textbook_end=end)


# ---------- 目录区间 ----------

@pytest.mark.parametrize("title, expected", [
    ("3.3 TCP 可靠传输的基本原理（停止等待与连续ARQ）", "3.3"),
    ("3.3.1 停止等待协议", "3.3"),
    ("03.01 概述", "3.1"),
    ("3.10 快重传", "3.10"),
    ("3．2 全角点", "3.2"),
    ("3.3TCP 没有空格", "3.3"),
    ("第3章 传输层", ""),
    ("5G 网络", ""),            # 不带点的整数不是节号
    ("2019 年考试大纲", ""),
    ("3D 打印", ""),
    ("TCP 报文段 1.0 版", ""),   # 编号必须在标题开头
])
def test_section_number(title, expected):
    assert aligner.section_number(title) == expected


def test_brackets_run_until_the_next_sibling_or_higher_entry():
    by_title = {b.title: (b.start, b.end) for b in aligner.toc_brackets(_toc(), TOTAL)}
    assert by_title == {
        "第3章 传输层": (3, 24),          # 到书尾
        "3.1 传输层概述": (3, 4),
        "3.2 用户数据报协议 UDP": (5, 7),
        "3.3 传输控制协议 TCP": (8, 11),
        "3.4 TCP 连接管理": (12, 15),
        "3.5 TCP 可靠传输的实现": (16, 18),
        "3.6 流量控制与拥塞控制": (19, 22),
        "本章小结": (23, 23),
        "习题": (24, 24),
    }


def test_three_level_entries_do_not_shadow_their_parent():
    toc = [TocEntry(title="第3章 传输层", page=8, children=[
        TocEntry(title="3.3 传输控制协议 TCP", page=8, level=2, children=[
            TocEntry(title="3.3.1 停止等待协议", page=10, level=3),
            TocEntry(title="3.3.2 连续 ARQ", page=11, level=3),
        ]),
        TocEntry(title="3.4 TCP 连接管理", page=12, level=2),
    ])]
    brackets = aligner.toc_brackets(toc, TOTAL)
    assert {b.key: (b.start, b.end) for b in brackets} == {
        "第3章传输层": (8, 24), "3.3": (8, 11), "3.3.1": (10, 10), "3.3.2": (11, 11), "3.4": (12, 24),
    }
    # 课件里的三级标题按父条目「3.3」的范围查：对到 3.5 的页就算违规
    check = aligner.alignment_errors([_sec("3.3.1 停止等待协议", 16, 17)], brackets)
    assert [e.bracket.start for e in check.errors] == [8] and check.consistent is False  # 只有一节，无从谈一致性


def test_broken_bookmarks_are_dropped_and_do_not_cut_ranges():
    toc = [TocEntry(title="第3章 传输层", page=3, children=[
        TocEntry(title="3.1 概述", page=3, level=2),
        TocEntry(title="3.2 UDP", page=0, level=2),        # 指向书外
        TocEntry(title="3.3 TCP", page=8, level=2),
        TocEntry(title="3.4 连接管理", page=99, level=2),  # 指向书外
    ])]
    assert [(b.key, b.start, b.end) for b in aligner.toc_brackets(toc, TOTAL)] == [
        ("第3章传输层", 3, 24), ("3.1", 3, 7), ("3.3", 8, 24),
    ]


def test_next_entry_on_the_same_page_leaves_a_one_page_bracket():
    toc = [TocEntry(title="第3章 传输层", page=3, children=[
        TocEntry(title="3.1 概述", page=3, level=2),
        TocEntry(title="3.2 UDP", page=3, level=2),
    ])]
    assert [(b.key, b.start, b.end) for b in aligner.toc_brackets(toc, TOTAL)][1:] == [("3.1", 3, 3), ("3.2", 3, 24)]


# ---------- 违规判定 ----------

def test_only_ranges_entirely_outside_their_bracket_are_violations():
    sections = [
        _sec("3.1 传输层概述", 3, 4),
        _sec("3.3 传输控制协议 TCP（概述与首部）", 8, 11),
        _sec("3.3 TCP 可靠传输的基本原理（停止等待与连续ARQ）", 16, 17),  # 整个落在 3.5 的范围里
        _sec("3.4 TCP 连接管理", 11, 15),                                  # 与 [12,15] 部分重叠 → 放行
        _sec("本章小结", 23, 23),
        _sec("习题与思考题", 1, 1),                                         # 目录里叫「习题」，对不上 → 不查
    ]
    check = aligner.alignment_errors(sections, aligner.toc_brackets(_toc(), TOTAL))
    assert [e.section.title for e in check.errors] == ["3.3 TCP 可靠传输的基本原理（停止等待与连续ARQ）"]
    assert (check.checked, check.ok, check.consistent) == (4, 3, True)
    assert "P16-17" in check.errors[0].detail and "P8-11" in check.errors[0].detail


def test_consistency_needs_half_of_the_numbered_sections():
    brackets = aligner.toc_brackets(_toc(), TOTAL)
    far = [_sec(t, 20, 20) for t in ("3.1 a", "3.2 b", "3.3 c", "3.4 d")]
    assert aligner.alignment_errors(far, brackets).consistent is False          # 全都对不上：两套编号
    half = [_sec("3.1 a", 3, 4), _sec("3.2 b", 3, 4), _sec("3.3 c", 3, 4), _sec("3.4 d", 12, 13)]
    assert aligner.alignment_errors(half, brackets).consistent is True         # 正好一半
    single = [_sec("3.3 c", 20, 20)]
    assert aligner.alignment_errors(single, brackets).consistent is False      # 只有一节，说不清是谁的错


def test_unnumbered_sections_are_judged_by_title_when_there_are_no_numbers():
    brackets = aligner.toc_brackets(_toc(), TOTAL)
    check = aligner.alignment_errors([_sec("本章小结", 23, 23), _sec("习题", 1, 1)], brackets)
    assert (check.pool, check.checked, check.ok, check.consistent) == ("标题对得上", 2, 1, True)
    assert [e.section.title for e in check.errors] == ["习题"]


def test_titles_repeated_across_chapters_are_not_checked():
    toc = [
        TocEntry(title="第3章 传输层", page=3, children=[TocEntry(title="3.1 概述", page=3, level=2),
                                                    TocEntry(title="本章小结", page=23, level=2)]),
        TocEntry(title="第4章 网络层", page=25, children=[TocEntry(title="4.1 概述", page=25, level=2),
                                                    TocEntry(title="本章小结", page=40, level=2)]),
    ]
    check = aligner.alignment_errors([_sec("3.1 概述", 3, 4), _sec("本章小结", 15, 15)], aligner.toc_brackets(toc, 44))
    assert check.errors == [] and (check.checked, check.ok) == (1, 1)  # 「本章小结」有两章：说不清是哪一章的


# ---------- align_sections：回炉与校正 ----------

BAD = [  # 第二轮的真实形状：3.3 被拆成两节，后一节对到了 3.5 的范围
    {"title": "3.1 传输层概述", "slide_pages": [1], "textbook_start": 3, "textbook_end": 4},
    {"title": "3.3 传输控制协议 TCP", "slide_pages": [2, 3], "textbook_start": 8, "textbook_end": 11},
    {"title": "3.3 TCP 可靠传输的基本原理", "slide_pages": [4], "textbook_start": 16, "textbook_end": 17},
    {"title": "3.4 TCP 连接管理", "slide_pages": [5, 6], "textbook_start": 12, "textbook_end": 15},
]


async def _align(monkeypatch, answers, plans=()) -> tuple[list[AlignedSection], list[str], list[str]]:
    """按调用顺序返回预置的粗对齐结果（Exception 表示这次调用抛错）。返回 (最终的节, 每次的 prompt, 日志)。"""
    prompts: list[str] = []
    logs: list[str] = []

    async def fake(db, role, system, user, schema, **kw):
        prompts.append(user)
        answer = answers[len(prompts) - 1]
        if isinstance(answer, Exception):
            raise answer
        return AlignmentResult(sections=[AlignedSection(**a) for a in answer])

    monkeypatch.setattr(aligner, "chat_json", fake)
    sections = await aligner.align_sections(None, "第3章 传输层", list(plans), CARDS, _toc(), TOTAL, on_log=logs.append)
    return sections, prompts, logs


async def test_clean_answer_is_not_retried(monkeypatch):
    good = [BAD[0], BAD[1], {**BAD[2], "textbook_start": 10, "textbook_end": 11}, BAD[3]]
    sections, prompts, logs = await _align(monkeypatch, [good])
    assert len(prompts) == 1 and logs == []
    assert all(not s.note for s in sections)


async def test_violating_range_is_sent_back_once_with_the_offending_pages(monkeypatch):
    fixed = [BAD[0], BAD[1], {**BAD[2], "textbook_start": 10, "textbook_end": 11}, BAD[3]]
    sections, prompts, logs = await _align(monkeypatch, [BAD, fixed])
    assert len(prompts) == 2                                                   # 只回炉一次
    assert "必须修正" in prompts[1] and "P16-17" in prompts[1] and "P8-11" in prompts[1]  # 错误清单带具体页码
    assert "必须修正" not in prompts[0]
    assert [(s.textbook_start, s.textbook_end, s.note) for s in sections][2] == (10, 11, "")  # 采纳修正后的答案
    assert any("重排" in m for m in logs)


async def test_range_still_outside_after_retry_is_corrected_to_the_bracket(monkeypatch):
    stubborn = [BAD[0], BAD[1], {**BAD[2], "textbook_start": 17, "textbook_end": 18}, BAD[3]]
    sections, _, _ = await _align(monkeypatch, [BAD, stubborn])
    s = sections[2]
    assert (s.textbook_start, s.textbook_end) == (8, 11)
    assert s.confidence <= 0.3 and "P16-17" in s.note and "P8-11" in s.note   # note 记的是首答那个错的区间
    assert [(x.textbook_start, x.textbook_end) for x in (sections[0], sections[1], sections[3])] == [(3, 4), (8, 11), (12, 15)]
    assert not any(x.note for x in (sections[0], sections[1], sections[3]))   # 没问题的节一个字都不动


async def test_worse_retry_is_discarded(monkeypatch):
    worse = [BAD[0], {**BAD[1], "textbook_start": 20, "textbook_end": 21},
             {**BAD[2], "textbook_start": 17, "textbook_end": 18},
             {**BAD[3], "title": "改了名字的节", "textbook_start": 20, "textbook_end": 21}]
    sections, prompts, _ = await _align(monkeypatch, [BAD, worse])
    assert len(prompts) == 2
    assert [s.title for s in sections] == [b["title"] for b in BAD]          # 留首答
    assert (sections[1].textbook_start, sections[3].title) == (8, "3.4 TCP 连接管理")
    assert (sections[2].textbook_start, sections[2].textbook_end) == (8, 11) and sections[2].note


async def test_failed_retry_falls_back_to_the_deterministic_correction(monkeypatch):
    sections, prompts, logs = await _align(monkeypatch, [BAD, LLMUnreachable("模型端点不可用")])
    assert len(prompts) == 2
    assert (sections[2].textbook_start, sections[2].textbook_end) == (8, 11) and sections[2].note
    assert any("重排失败" in m for m in logs)


async def test_nothing_is_changed_when_the_numbering_schemes_differ(monkeypatch):
    off = [{"title": t, "slide_pages": [p], "textbook_start": 20, "textbook_end": 20}
           for t, p in (("3.1 概述", 1), ("3.2 UDP", 2), ("3.3 TCP", 3), ("3.4 连接管理", 4))]
    sections, prompts, logs = await _align(monkeypatch, [off])
    assert len(prompts) == 1                                                   # 不回炉
    assert [(s.textbook_start, s.textbook_end) for s in sections] == [(20, 20)] * 4 and not any(s.note for s in sections)
    assert any("不是一套" in m for m in logs)


# ---------- 2026-11-28 的变体：切出来的小节不带编号 ----------

# 五次真实建库里出现两次的形状：3.3 的后半被单独切成一节，标题没有编号，又对到了 3.5 的范围（P16）
CARVED = [BAD[0], BAD[1],
          {"title": "可靠传输的基本原理：停止等待协议、连续 ARQ 与累计确认", "slide_pages": [4],
           "textbook_start": 16, "textbook_end": 16},
          BAD[3]]
PLANS = [SectionPlan("3.1 传输层概述", [1]), SectionPlan("3.3 传输控制协议 TCP", [2, 3, 4]),
         SectionPlan("3.4 TCP 连接管理", [5, 6])]


def test_section_carved_out_of_a_numbered_one_inherits_its_bracket():
    brackets = aligner.toc_brackets(_toc(), TOTAL)
    sections = [AlignedSection(**a) for a in CARVED]
    check = aligner.alignment_errors(sections, brackets, PLANS)
    assert [e.section.title[:9] for e in check.errors] == ["可靠传输的基本原理"]
    err = check.errors[0]
    assert err.owner.title == "3.3 传输控制协议 TCP" and (err.bracket.start, err.bracket.end) == (8, 11)
    assert "课件 P4-4 属于「3.3 传输控制协议 TCP」" in err.detail and "P16-16" in err.detail
    assert (check.checked, check.ok, check.consistent) == (4, 3, True)     # 3.1、3.3、3.4 加上继承的那个
    assert aligner.alignment_errors(sections, brackets).errors == []        # 不给初步节划分：还是原来的行为（不查）


def test_wrap_up_pages_are_not_forced_into_the_last_numbered_section():
    """「本章小结」「思考题」的课件页挂在最后一个小节下面，内容却在目录的「小结 / 习题」里：不继承编号，本来对得对的不能被改坏。"""
    brackets = aligner.toc_brackets(_toc(), TOTAL)
    plans = [SectionPlan("3.6 流量控制：接收窗口", [25, 26, 27, 28, 29, 30])]
    sections = [_sec("3.6 流量控制：接收窗口", 19, 22, [25, 26, 27, 28]),
                _sec("本章小结", 23, 23, [29]), _sec("思考题", 24, 24, [30])]
    check = aligner.alignment_errors(sections, brackets, plans)
    assert check.errors == [] and (check.checked, check.ok) == (1, 1)   # 一致性只看「带编号」那一类


async def test_unnumbered_carve_out_mapped_elsewhere_is_sent_back_then_corrected(monkeypatch):
    stubborn = [CARVED[0], CARVED[1], {**CARVED[2], "textbook_start": 17, "textbook_end": 18}, CARVED[3]]
    sections, prompts, logs = await _align(monkeypatch, [CARVED, stubborn], PLANS)
    assert len(prompts) == 2 and any("重排" in m for m in logs)
    assert "属于「3.3 传输控制协议 TCP」" in prompts[1] and "P16-16" in prompts[1]
    s = sections[2]
    assert (s.textbook_start, s.textbook_end) == (8, 11) and s.confidence <= 0.3
    assert "属于「3.3 传输控制协议 TCP」、按它的编号查" in s.note and "P16-16" in s.note
    assert not any(x.note for x in (sections[0], sections[1], sections[3]))


async def test_carve_out_fixed_in_retry_is_adopted(monkeypatch):
    """回炉时模型把它并回 3.3：采纳。"""
    merged = [BAD[0], {"title": "3.3 传输控制协议 TCP", "slide_pages": [2, 3, 4], "textbook_start": 8, "textbook_end": 11}, BAD[3]]
    sections, prompts, _ = await _align(monkeypatch, [CARVED, merged], PLANS)
    assert len(prompts) == 2
    assert [(s.title, s.textbook_start, s.textbook_end, s.note) for s in sections][1] == ("3.3 传输控制协议 TCP", 8, 11, "")
