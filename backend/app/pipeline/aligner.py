"""粗对齐（阶段③，PLAN §4.2）：PPT 节划分 × 教材目录树 → 每节教材页码区间。

强模型单次调用完成「节结构微调 + 页码区间映射」；输出由代码做边界裁剪与
漏页兜底（模型漏掉的 slide 归入最近节），保证区间必然合法。

对齐闸门（P6）：区间还要过教材目录这一关。节的编号在目录里有对应条目时，区间必须与
该条目的目录区间至少重叠一页。完全不重叠 → 带错误清单回炉一次 → 仍不重叠就按目录区间校正
（confidence 压到 0.3 以下，note 写明原因，S2 实时对齐里看得到）。
实测依据：同一份样板课材料跑两轮，第二轮把「3.3 TCP 可靠传输的基本原理」对到教材 P16-17，
而目录里 3.3 是 P8-11、3.5 才从 P16 起——这种错不用看内容，光凭目录就能判定。

从带编号的小节里拆出来的子节继承那个编号的目录范围（2026-11-28）：模型有时把「3.3 传输控制协议 TCP」
的 12~14 页单独切成一节「可靠传输的基本原理」，标题不带编号，于是绕过了上面的检查，又对到了 P16。
五次真实建库里出现两次。现在只要一节的课件页全落在某个带编号的初步节里，就按那个编号的目录范围查；
收尾性质的页（本章小结、思考题）不参与——它们的课件页也挂在最后一个小节下面，内容却在目录的「小结 / 习题」里。
"""
import re
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.pipeline.pptx_track import SectionPlan
from app.pipeline.textbook import render_toc_tree
from app.schemas.pipeline import AlignmentResult, AlignedSection, SlideCard, TocEntry
from app.services.llm import LLMError, chat_json

ALIGN_SYSTEM = (
    "你是跨文档目录对齐研究员。给定 PPT 的节划分（含每页标题与要点摘要）与教材目录树，"
    "为每个 PPT 节找到最贴切的教材页码区间。要求：\n"
    "- 保持 PPT 页码连续覆盖、不重不漏（可合并过细的节、拆分混杂的节）；\n"
    "- 区间要紧：只覆盖真正讲述该节内容的教材页（通常 1~6 页）；目录树里下一小节的起始页"
    "就是本节的自然上界，不要用整章范围敷衍，也不要把只有标题的导览页单独算一节；\n"
    "- 节标题里的编号能在目录里找到时（如「3.3」对应目录的「3.3 …」），区间必须落在该条目的"
    "目录范围之内（它的起始页到下一个同级条目的起始页之前），不能对到别的编号下面去；\n"
    "- 从一个带编号的小节里拆出来的子节（课件页都在该小节范围内），教材区间同样要落在该编号的目录范围之内——"
    "不要因为拆了节就把它对到别的编号下面；目录范围内找不到对应的内容时，宁可不拆；\n"
    "- 区间页码必须在教材总页数范围内；\n"
    "- 节标题用 PPT 原标题（可规范化为「3.2 TCP三次握手」式）；\n"
    "- 对齐不确定时 confidence 给低值。只输出 JSON。"
)


def _render_slides(cards: list[SlideCard]) -> str:
    lines = []
    for c in cards:
        bullets = "；".join(c.bullets[:4])[:120]
        notes = f" 备注:{c.notes[:60]}" if c.notes else ""
        lines.append(f"[P{c.page}] {c.title}｜{bullets}{notes}")
    return "\n".join(lines)


def _render_plans(plans: list[SectionPlan]) -> str:
    return "\n".join(
        f"- {p.title}（slide {p.pages[0]}~{p.pages[-1]}）" for p in plans
    )


def _align_prompt(
    chapter_name: str,
    plans: list[SectionPlan],
    cards: list[SlideCard],
    toc: list[TocEntry],
    total_textbook_pages: int,
) -> str:
    return (
        f"章：{chapter_name}\n\n"
        f"## PPT 初步节划分（可调整）\n{_render_plans(plans)}\n\n"
        f"## PPT 全部页面摘要\n{_render_slides(cards)}\n\n"
        f"## 教材目录树（物理页码）\n{render_toc_tree(toc)}\n"
        f"教材总页数：{total_textbook_pages}\n\n"
        '输出 JSON：{"sections": [{"title", "slide_pages": [int...], '
        '"textbook_start": int, "textbook_end": int, "confidence": 0~1}]}，'
        "按 slide 页码升序。"
    )


# ---------- 单源模式（只有课件 / 只有教材） ----------

def sections_from_plans(
    plans: list[SectionPlan], cards: list[SlideCard], chapter_name: str
) -> list[AlignedSection]:
    """只有课件、没有教材：直接用 PPT 的节划分，不做模型对齐。

    节来自 sections.xml / 标题编号（pptx_track.build_section_plans），页码只含 PPT；
    textbook_start/end 记 0，闸门与提示词据此只接受 ppt 来源。
    """
    valid = {c.page for c in cards}
    out: list[AlignedSection] = []
    for p in plans:
        pages = sorted(set(p.pages) & valid)
        if not pages:
            continue
        title = (p.title or chapter_name).strip()[:100] or chapter_name
        out.append(AlignedSection(title=title, slide_pages=pages, textbook_start=0, textbook_end=0))
    out.sort(key=lambda s: s.slide_pages[0])
    if not out:  # 课件一页都没有（理论上不会发生）：留一个壳，让任务给出明确的空结果
        return [AlignedSection(title=chapter_name, slide_pages=[], textbook_start=0, textbook_end=0)]
    _fill_gaps(out, sorted(valid))
    return out


def sections_from_toc(
    toc: list[TocEntry], total_pages: int, chapter_name: str
) -> list[AlignedSection]:
    """只有教材、没有课件：按教材目录直接分节，不做模型对齐。

    选条目的规则：章有子条目（节）就用子条目，没有就用章本身——否则整本书只剩有子条的几章，
    其余章的内容会被漏掉。每节的区间与「目录闸门」同一口径：本条目起始页 → 下一个同级或更高级
    条目的起始页之前；超出书本的坏书签直接丢掉。
    """
    flat: list[TocEntry] = []

    def walk(entries: list[TocEntry]) -> None:
        for e in entries:
            flat.append(e)
            walk(e.children)

    walk(toc)
    valid = [e for e in flat if 1 <= e.page <= total_pages]
    if not valid:
        return [AlignedSection(
            title=chapter_name, slide_pages=[],
            textbook_start=1, textbook_end=max(1, total_pages),
        )]

    chosen: list[TocEntry] = []

    def collect(entries: list[TocEntry]) -> None:
        for e in entries:
            kids = [k for k in e.children if 1 <= k.page <= total_pages]
            if kids:
                collect(e.children)   # 有子条目：用更细的节，章导言页不单独成节
            elif 1 <= e.page <= total_pages:
                chosen.append(e)

    collect(toc)
    if not chosen:
        chosen = valid

    out: list[AlignedSection] = []
    for e in chosen:
        idx = next(i for i, x in enumerate(valid) if x is e)
        end = total_pages
        for nxt in valid[idx + 1:]:
            if nxt.level <= e.level:
                end = nxt.page - 1
                break
        start = e.page
        out.append(AlignedSection(
            title=(e.title or chapter_name).strip()[:100] or chapter_name,
            slide_pages=[],
            textbook_start=start,
            textbook_end=max(start, min(end, total_pages)),
        ))
    return out


async def align_sections(
    db: Session,
    chapter_name: str,
    plans: list[SectionPlan],
    cards: list[SlideCard],
    toc: list[TocEntry],
    total_textbook_pages: int,
    on_log=None,
) -> list[AlignedSection]:
    user = _align_prompt(chapter_name, plans, cards, toc, total_textbook_pages)
    result = await chat_json(db, "coarse_align", ALIGN_SYSTEM, user, AlignmentResult)
    valid_pages = {c.page for c in cards}
    sections = _sanitize(result.sections, valid_pages, total_textbook_pages, chapter_name)
    _fill_gaps(sections, sorted(valid_pages))

    brackets = toc_brackets(toc, total_textbook_pages)
    check = alignment_errors(sections, brackets, plans)
    if not check.errors:
        return sections
    if not check.consistent:
        _log(on_log, f"对齐闸门：{len(check.errors)} 节的教材区间不在目录编号区间内，但{check.pool}的节里"
                     f"只有 {check.ok}/{check.checked} 节落在各自目录区间内（课件与教材的编号多半不是一套），"
                     "不按目录校正")
        return sections

    _log(on_log, f"对齐闸门：{len(check.errors)} 节的教材区间落在目录编号区间之外，带错误清单重排…")
    try:
        retry = await chat_json(
            db, "coarse_align", ALIGN_SYSTEM, user + _repair_prompt(sections, check.errors), AlignmentResult,
        )
    except LLMError as e:  # 重排失败不影响首答：直接走下面的确定性校正
        _log(on_log, f"对齐闸门：重排失败（{str(e)[:120]}），改为按目录区间校正")
    else:
        sections2 = _sanitize(retry.sections, valid_pages, total_textbook_pages, chapter_name)
        _fill_gaps(sections2, sorted(valid_pages))
        check2 = alignment_errors(sections2, brackets, plans)
        # 回炉只认「违规更少、且编号仍然对得上」的答案；打平或更差都留首答
        if len(check2.errors) < len(check.errors) and (check2.consistent or not check2.errors):
            sections, check = sections2, check2
    for err in check.errors:
        _correct(err)
    return sections


# ---------- 对齐闸门：目录区间 ----------

_DOTTED_NUM = re.compile(r"\s*(\d{1,3}(?:\.\d{1,3})+)(?![\d.])")
_TITLE_NOISE = re.compile(r"[\s：:，,。.、（）()\-—·【】\[\]]+")


def _dotted_number(title: str) -> str:
    """标题前缀的完整多级编号（「03.01 概述」→「3.1」）；没有编号返回空串。

    只认带点的编号：不带点的整数多半不是节号（「5G 网络」「2019 年大纲」「3D 打印」），
    留给标题匹配。
    """
    m = _DOTTED_NUM.match(title.replace("．", "."))
    return ".".join(str(int(p)) for p in m.group(1).split(".")) if m else ""


def section_number(title: str) -> str:
    """节标题前缀编号的前两级：「3.3.1 停止等待协议」按父条目「3.3」的目录范围来查。"""
    return ".".join(_dotted_number(title).split(".")[:2])


@dataclass(frozen=True)
class TocBracket:
    """一个目录条目的页码范围：本条起始页 → 下一个同级或更高级条目的起始页之前。"""
    key: str        # 有编号的条目是编号（「3.3」），无编号条目是归一化标题（「本章小结」）
    title: str
    start: int
    end: int

    def overlaps(self, start: int, end: int) -> bool:
        return start <= self.end and end >= self.start


def toc_brackets(toc: list[TocEntry], total_pages: int) -> list[TocBracket]:
    """目录树 → 每个条目的页码范围（按目录顺序）。指向书外的坏书签直接丢掉。"""
    flat: list[tuple[int, str, int]] = []

    def walk(entries: list[TocEntry]) -> None:
        for e in entries:
            flat.append((e.level, e.title, e.page))
            walk(e.children)

    walk(toc)
    valid = [(level, title, page) for level, title, page in flat if 1 <= page <= total_pages]
    out: list[TocBracket] = []
    for i, (level, title, page) in enumerate(valid):
        end = total_pages
        for next_level, _, next_page in valid[i + 1 :]:
            if next_level <= level:
                end = next_page - 1
                break
        # 目录条目用完整编号做键：三级条目「3.3.1」不能和父条目「3.3」撞成重名
        key = _dotted_number(title) or _TITLE_NOISE.sub("", title)
        out.append(TocBracket(key, title, page, max(page, end)))
    return out


def find_bracket(title: str, brackets: list[TocBracket]) -> TocBracket | None:
    """节标题 → 目录条目：先按编号，没编号再按归一化标题精确匹配。重名条目（每章都有「本章小结」）不返回。"""
    key = section_number(title) or _TITLE_NOISE.sub("", title)
    hits = [b for b in brackets if key and b.key == key]
    return hits[0] if len(hits) == 1 else None


@dataclass
class AlignmentError:
    """一节的对齐违规：模型给的区间与该节编号在目录里的范围完全不重叠。

    owner：这一节自己没有编号、范围是从所属的 PPT 初步节继承来的时候，那个初步节；没有就是 None。
    """
    section: AlignedSection
    bracket: TocBracket
    owner: "SectionPlan | None" = None

    @property
    def detail(self) -> str:
        s, b = self.section, self.bracket
        if self.owner is not None:
            first, last = min(s.slide_pages), max(s.slide_pages)
            return (f"「{s.title}」的课件 P{first}-{last} 属于「{self.owner.title}」，却对到了教材 "
                    f"P{s.textbook_start}-{s.textbook_end}；目录里「{b.title}」的范围是 P{b.start}-{b.end}，"
                    "两者完全不重叠")
        return (f"「{s.title}」对到了教材 P{s.textbook_start}-{s.textbook_end}，但目录里 "
                f"「{b.title}」的范围是 P{b.start}-{b.end}，两者完全不重叠")


@dataclass
class AlignmentCheck:
    errors: list[AlignmentError]
    checked: int      # 查到目录区间、并参与一致性判断的那一类节
    ok: int           # 其中与目录区间有重叠的
    pool: str         # 「带编号」或「标题对得上」

    @property
    def consistent(self) -> bool:
        return self.checked > 0 and self.ok * 2 >= self.checked


# 收尾性质的节：课件页挂在最后一个带编号的小节下面，内容却对应目录里的「本章小结 / 习题」，不参与编号继承
_WRAP_UP = re.compile(r"小结|总结|习题|思考题|练习|作业|复习|思考|讨论|答疑|致谢|参考文献|结束|谢谢|Q\s*&\s*A|问答")


def inherited_bracket(
    section: AlignedSection, plans: list[SectionPlan], brackets: list[TocBracket]
) -> tuple[TocBracket, SectionPlan] | None:
    """没有编号（或编号在目录里对不上）的节 → (所属初步节的目录范围, 那个初步节)；找不到返回 None。

    条件：这一节的课件页**全部**落在某一个带编号的 PPT 初步节里，且那个编号在目录里有唯一的条目。
    收尾性质的节（本章小结、思考题）不继承。
    """
    if not plans or not section.slide_pages or _WRAP_UP.search(section.title or ""):
        return None
    pages = set(section.slide_pages)
    for plan in plans:
        if pages <= set(plan.pages) and section_number(plan.title):
            bracket = find_bracket(plan.title, brackets)
            if bracket is not None:
                return bracket, plan
    return None


def alignment_errors(
    sections: list[AlignedSection], brackets: list[TocBracket], plans: list[SectionPlan] | None = None
) -> AlignmentCheck:
    """挑出区间与目录区间完全不重叠的节（部分重叠放行）。

    一致性前提：带编号的节里至少一半落在各自编号的目录区间内，才说明课件和教材用的是同一套
    编号、剩下的不重叠才是真错；对不上多半是两套编号各说各话（课件第 5 章 ≠ 教材第 5 章），
    这时 errors 不作数。没有带编号的节时，改看标题能对上的那些节。

    plans：PPT 的初步节划分。给了的话，从带编号的初步节里拆出来的子节按那个编号的目录范围查
    （算进「带编号」那一类，参与一致性判断）。
    """
    errors: list[AlignmentError] = []
    numbered = [0, 0]   # [查到目录区间的节数, 其中有重叠的]
    titled = [0, 0]
    for s in sections:
        bracket, owner = find_bracket(s.title, brackets), None
        if bracket is None and plans:
            inherited = inherited_bracket(s, plans, brackets)
            if inherited is not None:
                bracket, owner = inherited
        if bracket is None:
            continue
        overlaps = bracket.overlaps(s.textbook_start, s.textbook_end)
        bucket = numbered if (section_number(s.title) or owner is not None) else titled
        bucket[0] += 1
        bucket[1] += overlaps
        if not overlaps:
            errors.append(AlignmentError(s, bracket, owner))
    pool, (checked, ok) = ("带编号", numbered) if numbered[0] else ("标题对得上", titled)
    return AlignmentCheck(errors, checked, ok, pool)


def _repair_prompt(sections: list[AlignedSection], errors: list[AlignmentError]) -> str:
    lines = ["", "## 上一版你的输出"]
    lines += [
        f"- 「{s.title}」 slide {s.slide_pages[0]}~{s.slide_pages[-1]} → 教材 P{s.textbook_start}-{s.textbook_end}"
        for s in sections
    ]
    lines.append("## 上一版对齐的问题（必须修正）")
    lines += [f"- {e.detail}" for e in errors]
    lines.append(
        "请重新输出完整的 sections：没有问题的节保持不变；有问题的节，它标题里的编号（或它所属的 PPT 小节的编号）"
        "对应目录里的哪一条，教材区间就应落在那一条的范围之内；这一小节确实不好单独对齐的，并回它所属的小节。"
    )
    return "\n".join(lines)


def _correct(err: AlignmentError) -> None:
    """回炉后仍不重叠：按目录区间校正，压低 confidence 并写明原因（改过什么要让人看得见）。"""
    s, b = err.section, err.bracket
    where = f"属于「{err.owner.title}」、按它的编号查" if err.owner is not None else "按标题里的编号查"
    s.note = (f"模型给的是教材 P{s.textbook_start}-{s.textbook_end}，{where}不在目录里「{b.title}」的范围"
              f"（P{b.start}-{b.end}）内，已按目录校正")
    s.textbook_start, s.textbook_end = b.start, b.end
    s.confidence = min(s.confidence, 0.3)


def _log(on_log, message: str) -> None:
    if on_log:
        on_log(message)


def _sanitize(
    raw: list[AlignedSection],
    valid_pages: set[int],
    total_pages: int,
    chapter_name: str,
) -> list[AlignedSection]:
    """裁剪越界页码、剔除空节，按首页排序。"""
    out: list[AlignedSection] = []
    for s in raw:
        pages = sorted(set(s.slide_pages) & valid_pages)
        if not pages:
            continue
        start = max(1, min(s.textbook_start, total_pages))
        end = max(start, min(s.textbook_end, total_pages))
        title = (s.title or chapter_name).strip()[:100]
        out.append(
            AlignedSection(
                title=title,
                slide_pages=pages,
                textbook_start=start,
                textbook_end=end,
                confidence=s.confidence,
            )
        )
    out.sort(key=lambda s: s.slide_pages[0])
    return out


def _fill_gaps(sections: list[AlignedSection], all_pages: list[int]) -> None:
    """模型漏掉的 slide 页归入页码最近的节。"""
    covered = {p for s in sections for p in s.slide_pages}
    for p in all_pages:
        if p in covered:
            continue
        if not sections:
            sections.append(AlignedSection(title="补充内容", slide_pages=[p], textbook_start=1, textbook_end=1))
            continue
        nearest = min(sections, key=lambda s: min(abs(p - q) for q in s.slide_pages))
        nearest.slide_pages.append(p)
        nearest.slide_pages.sort()
