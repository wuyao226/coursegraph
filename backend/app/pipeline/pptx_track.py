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

# 标题编号模式：3.1 xxx / 一、xxx / (三)xxx / Chapter 3
_NUM_PATTERNS = [
    re.compile(r"^\d+\.\d+(\.\d+)?\s*\S"),
    re.compile(r"^[一二三四五六七八九十]+[、.．]\s*\S"),
    re.compile(r"^[(（]?[一二三四五六七八九十\d]+[)）]\s*\S"),
    re.compile(r"^(第[一二三四五六七八九十\d]+[章节讲单元])\s*\S"),
]
# 一章一个 PPT 文件：章标题页（「第3章 传输层」）是整份文件的封面，不是其中一节
_CHAPTER_TITLE = re.compile(r"^第[一二三四五六七八九十百\d]+章")


@dataclass
class SectionPlan:
    """PPT 侧的初步节划分（粗对齐的输入，模型可调整）。"""
    title: str
    pages: list[int] = field(default_factory=list)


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
    """按标题编号模式切节：命中 >=2 个切分点才算有效。"""
    split_pages: list[tuple[int, str]] = []
    for c in cards:
        if _CHAPTER_TITLE.match(c.title):
            continue  # 章标题页并入第一节（见下方的 head 逻辑），不单独成节
        if any(p.match(c.title) for p in _NUM_PATTERNS):
            split_pages.append((c.page, c.title))

    if len(split_pages) < 2:
        return None

    plans: list[SectionPlan] = []
    for i, (page, title) in enumerate(split_pages):
        end = split_pages[i + 1][0] - 1 if i + 1 < len(split_pages) else cards[-1].page
        plans.append(SectionPlan(title=title, pages=list(range(page, end + 1))))
    # 编号切分点之前的开头页并入第一节
    head = list(range(1, split_pages[0][0]))
    if head and plans:
        plans[0].pages = head + plans[0].pages
    return plans or None


def build_section_plans(pptx_path: str, cards: list[SlideCard]) -> list[SectionPlan]:
    """节划分入口：sections.xml → 标题编号 → 整章一节。sections.xml 只有 .pptx 才有（.pdf 课件走后两级）。"""
    if str(pptx_path).lower().endswith(".pptx"):
        if plans := read_sections_xml(pptx_path, len(cards)):
            return plans
    if plans := split_by_title_numbers(cards):
        return plans
    return [SectionPlan(title="本章内容", pages=[c.page for c in cards])]
