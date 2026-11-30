"""PPT 文本轨（P0）：python-pptx 逐页抽文本 + 节划分。

节划分优先级（PLAN「聚合成大纲树」）：
1. ppt/sections.xml（Powerpoint 分节，精确）
2. 标题编号模式（3.1 / 一、 等，覆盖大多数课件）
3. 兜底：整章一节，交给粗对齐模型自行调整
"""
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

from pptx import Presentation

from app.schemas.pipeline import SlideCard

NS_P14 = "{http://schemas.microsoft.com/office/powerpoint/2010/main}"

# 标题编号：3.1 xxx / 一、xxx / （三）xxx / 第X节 —— 完整编号见 _number_key
# 一章一个 PPT 文件：章标题页（「第3章 传输层」）是整份文件的封面，不是其中一节
_CHAPTER_TITLE = re.compile(r"^第[一二三四五六七八九十百\d]+章")

# 目录页（课件每节前常放一张「目录」，列出本章的主题）：既是分块信号，也是主题清单的来源
_AGENDA_TITLE = re.compile(r"目\s*录|CONTENTS|内容提要|本章内容", re.I)
_AGENDA_NOISE = re.compile(r"www\.|rapidppt|^目\s*录|^CONTENTS|THANK|谢谢", re.I)
_STAR_TAIL = re.compile(r"[\s★☆*＊#＃]+$")
# 编号后面不要求空格：「3.1概述」「3.1、概述」「3.1.概述」「一）概述」都是常见的课件写法；
# 只要求编号后面不再紧跟数字或点（否则「3.14」会被读成 3.1 + 4）
_DOT_NUM = re.compile(r"^(\d+(?:\.\d+)+)\.?(?![\d.])")
_CN_NUM = re.compile(r"^([一二三四五六七八九十]+)[、.．]\s*")
_BRACKET_NUM = re.compile(r"^[(（]?([一二三四五六七八九十\d]+)[)）]\s*")
_JIE_NUM = re.compile(r"^(第[一二三四五六七八九十\d]+[节讲单元])\s*")


@dataclass
class SectionPlan:
    """PPT 侧的初步节划分（粗对齐的输入，模型可调整）。"""
    title: str
    pages: list[int] = field(default_factory=list)


@dataclass
class AgendaTopic:
    """课件目录页上的一个主题（本章「节」级标题），kind 由结构树阶段决定。"""
    title: str
    stars: int = 0          # 标题尾部的 ★ 数量（考点权重；目前只记录，不映射 priority）


@dataclass
class Agenda:
    """识别到的课件目录页：主题清单 + 目录页页码（可做主题节点的溯源）。"""
    topics: list[AgendaTopic] = field(default_factory=list)
    pages: list[int] = field(default_factory=list)


def _number_key(title: str) -> str:
    """标题的**完整**编号：一、→cn:一，(三)→br:三，3.3.1→dot:3.3.1，第三节→jie:第三节。

    只认带名字的编号，不做父级回退——3.3.1 与 3.3 是两节，不能并成一节。
    """
    t = (title or "").strip()
    if m := _CN_NUM.match(t):
        return f"cn:{m.group(1)}"
    if m := _BRACKET_NUM.match(t):
        return f"br:{m.group(1)}"
    if m := _DOT_NUM.match(t):
        return f"dot:{'.'.join(str(int(p)) for p in m.group(1).split('.'))}"
    if m := _JIE_NUM.match(t):
        return f"jie:{m.group(1)}"
    return ""


def _clean_topic(raw: str) -> AgendaTopic:
    """目录条目 → 主题（去掉尾部 ★ 与页码标注）。"""
    t = _STAR_TAIL.sub("", (raw or "").strip())
    stars = len(re.findall("★", raw or ""))
    return AgendaTopic(title=t.strip()[:80], stars=stars)


def _agenda_signature(card: SlideCard) -> tuple[str, ...]:
    """一页 slide 的「目录候选」指纹：去掉噪声条目后的要点序列。"""
    items = [x.strip() for x in card.bullets if x.strip()]
    items = [x for x in items if not _AGENDA_NOISE.search(x)]
    return tuple(_STAR_TAIL.sub("", x) for x in items)


def detect_agenda(cards: list[SlideCard], min_pages: int = 3) -> Agenda | None:
    """识别课件里的「目录」页：同一份主题清单在 ≥min_pages 页反复出现（且至少 2 条）。

    课件常常在每节前放一张目录页；它同时给出本章的主题清单（生成材料里最可靠的层级信息）。
    """
    groups: dict[tuple[str, ...], list[SlideCard]] = {}
    for c in cards:
        sig = _agenda_signature(c)
        if len(sig) < 2:
            continue
        groups.setdefault(sig, []).append(c)
    # 同一签名出现 ≥min_pages 次、而且**长得像目录页**（标题是「目录 / CONTENTS / 本章内容」的页至少占一半）才算。
    # 每页要点相同的模板页（「定义 / 分类 / 特点」）也会重复出现，光看要点会把它们当成目录、拿要点当主题。
    best: tuple[tuple[str, ...], list[SlideCard]] | None = None
    for sig, cs in groups.items():
        if len(cs) < min_pages:
            continue
        titled = sum(1 for c in cs if _AGENDA_TITLE.search(c.title))
        if titled == 0 or titled * 2 < len(cs):
            continue
        if best is None or len(cs) > len(best[1]):
            best = (sig, cs)
    if best is None:
        return None
    sig, cs = best
    pages = [c.page for c in cs]
    topics = [_clean_topic(x) for x in sig]
    topics = [t for t in topics if t.title]
    if len(topics) < 2:
        return None
    return Agenda(topics=topics, pages=sorted(pages))


def _meaningful_title(cards: list[SlideCard], pages: list[int]) -> str:
    """区间内第一个有意义的标题：跳过目录页、空标题与「THANK YOU」这类收尾页。"""
    for p in pages:
        c = next((x for x in cards if x.page == p), None)
        if c is None or not c.title.strip():
            continue
        if _AGENDA_TITLE.search(c.title) or _AGENDA_NOISE.search(c.title) or _CHAPTER_TITLE.match(c.title):
            continue
        return c.title.strip()[:200]
    return ""



def extract_slides(pptx_path: str) -> list[SlideCard]:
    """逐页抽取：标题（title 占位符，缺失时退化取最靠上文本块）/ 要点 / 演讲者备注。"""
    prs = Presentation(pptx_path)
    cards: list[SlideCard] = []
    for idx, slide in enumerate(prs.slides, start=1):
        title_shape = None
        try:
            title_shape = slide.shapes.title
        except Exception:  # noqa: BLE001 布局无标题占位符
            title_shape = None

        bullets: list[str] = []
        title = ""
        # 标题占位符里贴的是图片时，python-pptx 返回 PlaceholderPicture（基于 p:pic），
        # 它没有 text_frame；这类页面当作「无标题占位符」，走下面最靠上文本块的兜底逻辑。
        if title_shape is not None and getattr(title_shape, "has_text_frame", False):
            title_text = title_shape.text_frame.text
            if title_text.strip():
                title = _first_line(title_text)
                bullets.extend(_remaining_lines(title_text))

        # 其余文本块：全部行都进要点；表格按行拼接
        for shape in slide.shapes:
            if shape is title_shape:
                continue
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        bullets.append(" | ".join(cells))
                continue
            if not shape.has_text_frame:
                continue
            txt = shape.text_frame.text.strip()
            if not txt:
                continue
            lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            if not title and lines and shape == min(
                (s for s in slide.shapes if getattr(s, "has_text_frame", False) and s.text_frame.text.strip()),
                key=lambda s: (s.top or 0),
                default=None,
            ):
                # 无标题占位符：最靠上文本块的第一行作标题
                title = lines[0][:200]
                bullets.extend(lines[1:])
            else:
                bullets.extend(lines)

        notes = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()

        cards.append(SlideCard(page=idx, title=title[:200], bullets=_dedupe(bullets), notes=notes))

    return cards


def _first_line(text: str) -> str:
    return text.splitlines()[0].strip() if text else ""


def _remaining_lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines()[1:] if ln.strip()]


def _dedupe(items: list[str], cap: int = 30) -> list[str]:
    seen, out = set(), []
    for it in items:
        if it not in seen:
            seen.add(it)
            out.append(it)
    return out[:cap]


def read_sections_xml(pptx_path: str, total_slides: int) -> list[SectionPlan] | None:
    """解析 ppt/sections.xml（python-pptx 无此 API，手动解包）。"""
    try:
        with zipfile.ZipFile(pptx_path) as zf:
            names = zf.namelist()
            sect_name = next(
                (n for n in names if n.endswith("sections.xml") and "ppt/" in n), None
            )
            pres_name = "ppt/presentation.xml"
            if not sect_name or pres_name not in names:
                return None
            # sldId 顺序 → 页号
            pres_root = ET.fromstring(zf.read(pres_name))
            ns_p = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
            order: dict[str, int] = {}
            for i, sld in enumerate(pres_root.iter(f"{ns_p}sldId"), start=1):
                order[sld.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")] = i

            root = ET.fromstring(zf.read(sect_name))
            plans: list[SectionPlan] = []
            for sect in root.iter(f"{NS_P14}section"):
                name = sect.get("name") or "未命名节"
                pages = [
                    order[sld.get("id")]
                    for sld in sect.iter(f"{NS_P14}sldId")
                    if sld.get("id") in order
                ]
                pages.sort()
                if pages:
                    plans.append(SectionPlan(title=name, pages=pages))
            if plans and sum(len(p.pages) for p in plans) >= total_slides * 0.6:
                return plans
    except Exception:  # noqa: BLE001 sections 解析失败即退化
        return None
    return None


def split_by_title_numbers(cards: list[SlideCard]) -> list[SectionPlan] | None:
    """按标题编号模式切节：命中 >=2 个切分点才算有效。

    连续的同编号不再各切一刀：一份 90 页课件里「一、吸收」可能连着 7 页，
    它们是一节而不是七节（合并前实测 91 页被切成 56 节）。
    """
    cuts: list[tuple[int, str, str]] = []   # (page, key, title)
    for c in cards:
        if _CHAPTER_TITLE.match(c.title):
            continue  # 章标题页并入第一节（见下方的 head 逻辑），不单独成节
        key = _number_key(c.title)
        if not key:
            continue
        if cuts and cuts[-1][1] == key:
            continue  # 同一编号的连续页：并成一节
        cuts.append((c.page, key, c.title.strip()[:200]))

    if len(cuts) < 2:
        return None

    plans: list[SectionPlan] = []
    for i, (page, _, title) in enumerate(cuts):
        end = cuts[i + 1][0] - 1 if i + 1 < len(cuts) else cards[-1].page
        plans.append(SectionPlan(title=title, pages=list(range(page, end + 1))))
    # 编号切分点之前的开头页并入第一节
    head = list(range(1, cuts[0][0]))
    if head and plans:
        plans[0].pages = head + plans[0].pages
    return plans or None


def split_sections(
    cards: list[SlideCard], agenda: Agenda | None = None
) -> list[SectionPlan] | None:
    """节划分（编号连续段合并 + 目录页切块）；没有编号切分点时返回 None。

    目录页切块让「药物的体内过程」这类**不带编号的节标题页**单独成节，
    而不是被并进上一节（它们正是结构树里的「节」这一层）。
    只有目录页的节（该页夹在两个切点之间）并入下一节。
    """
    numbered = split_by_title_numbers(cards)
    if numbered is None or agenda is None or not agenda.pages:
        return numbered
    # 目录页切块只在正文开始之后生效：开场那两张全章目录（P2/P4）不该把第一节切碎
    num_cut_titles: dict[int, str] = {}
    first_num_page = None
    for c in cards:
        if _CHAPTER_TITLE.match(c.title):
            continue
        key = _number_key(c.title)
        if not key:
            continue
        first_num_page = first_num_page if first_num_page is not None else c.page
        if c.page not in num_cut_titles:
            num_cut_titles[c.page] = c.title.strip()[:200]
    if first_num_page is None:
        return numbered
    agenda_pages = [p for p in agenda.pages if p > first_num_page]

    bounds = sorted({p.pages[0] for p in numbered} | set(agenda_pages))
    if len(bounds) < 2:
        return numbered
    last = cards[-1].page
    ranges: list[list] = []                       # [start, end, title]
    for i, start in enumerate(bounds):
        end = bounds[i + 1] - 1 if i + 1 < len(bounds) else last
        pages = list(range(start, end + 1))
        title = num_cut_titles.get(start)
        if not title:  # 不是编号切点：用区间内第一个编号切点的标题，再退到第一个有意义的标题
            title = next((num_cut_titles[p] for p in pages if p in num_cut_titles), "")
        if not title:
            title = _meaningful_title(cards, pages)
        ranges.append([start, end, title])

    # 整段只有目录/空白页：页并给后面第一个有标题的段（末段并给前一段）
    keep = [r for r in ranges if r[2]]
    if not keep:
        return numbered
    for r in ranges:
        if r[2]:
            continue
        nxt = next((k for k in keep if k[0] > r[0]), None)
        if nxt is not None:
            nxt[0] = min(nxt[0], r[0])
        else:
            keep[-1][1] = max(keep[-1][1], r[1])

    plans = [SectionPlan(title=r[2], pages=list(range(r[0], r[1] + 1))) for r in keep]
    # 标题唯一（同名节后加序号）：按标题做的顺序映射与导出都更省心
    seen: dict[str, int] = {}
    for p in plans:
        n = seen.get(p.title, 0) + 1
        seen[p.title] = n
        if n > 1:
            p.title = f"{p.title}（{n}）"
    return plans or None


def build_section_plans(pptx_path: str, cards: list[SlideCard]) -> list[SectionPlan]:
    """节划分入口：sections.xml → 标题编号(+目录页) → 整章一节。sections.xml 只有 .pptx 才有（.pdf 课件走后两级）。"""
    if str(pptx_path).lower().endswith(".pptx"):
        if plans := read_sections_xml(pptx_path, len(cards)):
            return plans
    agenda = detect_agenda(cards)
    if plans := split_sections(cards, agenda):
        return plans
    return [SectionPlan(title="本章内容", pages=[c.page for c in cards])]
