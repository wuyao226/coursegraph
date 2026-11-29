"""PDF 课件轨（P6 · 6.1a）：PyMuPDF 逐页取文本与嵌入图，不需要任何 Office。

PLAN 的输入规范是「.pptx / .pdf」课件。PDF 课件没有占位符和演讲者备注：
- 标题 = 本页字号最大的文本行（最靠上的一处；紧挨着换行的同字号行并成一个标题）；
- 其余非空文本行进要点，按阅读顺序；
- 页码与页眉页脚不进要点：纯页码行，以及在多数页面上下边带内重复出现的短行。
整份文件没有文字层（扫描版 / 纯图片导出）时明确报错，让用户换 .pptx 或可复制文字的 PDF——
节划分与粗对齐都靠标题文字，硬跑只会得到一节「本章内容」。
"""
import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import fitz

from app.pipeline.pptx_track import _dedupe
from app.pipeline.renderer import FigureAsset
from app.schemas.pipeline import SlideCard


class PdfTrackError(RuntimeError):
    """PDF 课件无法作为文本轨使用；str(e) 是给用户看的中文说明。"""


_PAGE_NO = re.compile(
    r"^[-–—\s]*(第?\s*\d+\s*页?|page\s*\d+(\s*of\s*\d+)?|\d+\s*/\s*\d+)[-–—\s]*$", re.I,
)
_EDGE_BAND = 0.08        # 页面上下各 8% 的高度带：页码、页眉页脚只可能出现在这里
_REPEAT_RATIO = 0.6      # 同一行出现在这么多比例的页面上 → 判为页眉/页脚
_TITLE_TOLERANCE = 0.25  # 与最大字号相差不超过这么多（pt）的行都算标题字号
_WRAP_GAP = 0.6          # 换行标题的行间空隙不超过这么多倍字号（正文行距通常比这大）
MIN_TEXT_PAGE_RATIO = 0.3  # 有文字的页面至少占这么多，否则按「没有文字层」处理


@dataclass
class _Line:
    text: str
    size: float
    x0: float
    y0: float
    y1: float


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text)


# 行首的项目符号：PowerPoint 导出的 PDF 把它当真实字符写进文字层（实测「• • SYN」）。
# 先吃掉符号与空白，再吃「后面跟着空白的短横线」（免得吃掉「-20 dB」这类负号），交替进行。
_BULLET_GLYPHS = r"\s•‣▪◦●○■□◆◇‧·"
_BULLET_PREFIX = re.compile(rf"^[{_BULLET_GLYPHS}]*(?:[-–—*](?=\s)[{_BULLET_GLYPHS}]*)*")


def _strip_bullet(text: str) -> str:
    return _BULLET_PREFIX.sub("", text).strip()


def _page_lines(page: fitz.Page) -> list[_Line]:
    """一页的文本行（按阅读顺序：先上后下、同排先左后右），带字号与位置。"""
    lines: list[_Line] = []
    for block in page.get_text("dict", sort=True)["blocks"]:
        if block.get("type") != 0:
            continue  # 图片块
        for line in block["lines"]:
            text = _strip_bullet("".join(span["text"] for span in line["spans"]))
            if not text:
                continue
            size = max(span["size"] for span in line["spans"])
            x0, y0, _, y1 = line["bbox"]
            lines.append(_Line(text, size, x0, y0, y1))
    return lines


def _split_title(lines: list[_Line]) -> tuple[str, list[_Line]]:
    """→ (标题, 其余行)。

    标题字号 = 本页最大字号，取最靠上的一处。只有当页面上确实还有更小的字号（标题是突出的）时，
    才把紧挨着换行的后续行并进来；通篇同一字号的讲义没有标题可言，只取首行，免得把一段正文并成长标题。
    """
    if not lines:
        return "", []
    top = max(ln.size for ln in lines)
    is_title = [ln.size >= top - _TITLE_TOLERANCE for ln in lines]
    first = is_title.index(True)
    chosen = [lines[first]]
    if not all(is_title):  # 注意不能按「字符数最多的字号」认定正文：标题大而正文少的页面上，占多数的恰恰是标题
        for ln in lines[first + 1:]:
            if not ln.size >= top - _TITLE_TOLERANCE:
                continue
            gap = ln.y0 - chosen[-1].y1
            if -0.5 * top <= gap <= _WRAP_GAP * top:  # 同一排，或紧挨着换行
                chosen.append(ln)
            else:
                break  # 页面下方还有同样字号的行（如结论句）：那不是标题
    taken = {id(ln) for ln in chosen}
    return " ".join(ln.text for ln in chosen), [ln for ln in lines if id(ln) not in taken]


def _running_lines(pages: list[list[_Line]], heights: list[float]) -> set[str]:
    """页眉页脚：在多数页面上下边带内重复出现的短行。"""
    count: Counter[str] = Counter()
    for lines, h in zip(pages, heights, strict=False):
        seen = set()
        for ln in lines:
            at_edge = ln.y1 <= h * _EDGE_BAND or ln.y0 >= h * (1 - _EDGE_BAND)
            if at_edge and len(ln.text) <= 40:
                seen.add(_norm(ln.text))
        count.update(seen)
    need = max(2, int(len(pages) * _REPEAT_RATIO)) if len(pages) > 1 else 0
    return {text for text, n in count.items() if n >= need}


def extract_pdf_slides(pdf_path: str) -> list[SlideCard]:
    """PDF 课件逐页抽取：标题 / 要点 / 无备注。没有文字层时抛 PdfTrackError。"""
    doc = fitz.open(pdf_path)
    try:
        if len(doc) == 0:
            raise PdfTrackError("PDF 课件是空文件（0 页）")
        pages = [_page_lines(page) for page in doc]
        heights = [page.rect.height for page in doc]
    finally:
        doc.close()
    if not any(pages):
        raise PdfTrackError(
            "PDF 课件没有文字层（扫描版或纯图片导出），无法提取标题与节划分："
            "请改用 .pptx 课件，或提供文字可复制的 PDF"
        )
    running = _running_lines(pages, heights)
    cards: list[SlideCard] = []
    for i, lines in enumerate(pages, 1):
        title, rest = _split_title(lines)
        h = heights[i - 1]
        bullets = [
            ln.text for ln in rest
            if not (
                _PAGE_NO.match(ln.text) and (ln.y1 <= h * _EDGE_BAND or ln.y0 >= h * (1 - _EDGE_BAND))
            )
            and _norm(ln.text) not in running
        ]
        cards.append(SlideCard(page=i, title=title[:200], bullets=_dedupe(bullets), notes=""))
    with_text = sum(1 for c in cards if c.title or c.bullets)
    if with_text < max(1, len(cards) * MIN_TEXT_PAGE_RATIO):
        raise PdfTrackError(
            f"PDF 课件几乎没有文字层（{len(cards)} 页里只有 {with_text} 页有文字，疑似扫描版或纯图片导出），"
            "无法可靠地划分小节：请改用 .pptx 课件，或提供文字可复制的 PDF"
        )
    return cards


def extract_pdf_images(pdf_path: str, course_data_dir: str) -> list[FigureAsset]:
    """PDF 课件的嵌入图直提（对应 .pptx 的 extract_embedded_images）。

    过滤两类不该进导图的图：铺满整页的背景图，以及出现在 3 页以上的校徽/水印；
    再按原生尺寸与体积滤掉小图标。带透明通道（SMask）的图先合成再存，否则透明处会变黑。
    """
    res_dir = Path(course_data_dir) / "resources"
    res_dir.mkdir(parents=True, exist_ok=True)
    assets: list[FigureAsset] = []
    doc = fitz.open(pdf_path)
    try:
        placed: list[tuple[int, int, int, float, float]] = []  # (页码, xref, smask, 图占的面积, 页面面积)
        for pno in range(len(doc)):
            page = doc[pno]
            page_area = page.rect.get_area()
            for info in page.get_images(full=True):
                for rect in page.get_image_rects(info[0]):
                    placed.append((pno + 1, info[0], info[1], rect.get_area(), page_area))

        key_cache: dict[int, str] = {}

        def content_key(xref: int) -> str:
            """按图片内容认「同一张图」：有的导出工具把同一枚校徽在每页各存一份，对象编号并不相同。"""
            if xref not in key_cache:
                try:
                    key_cache[xref] = hashlib.md5(doc.extract_image(xref)["image"]).hexdigest()
                except Exception:  # noqa: BLE001 解不出来的图后面会被单独跳过
                    key_cache[xref] = f"bad-{xref}"
            return key_cache[xref]

        freq = Counter(content_key(xref) for _, xref, _, _, _ in placed)
        per_page: Counter[int] = Counter()
        for page_no, xref, smask, area, page_area in placed:
            if freq[content_key(xref)] >= 3 or area >= 0.85 * page_area:
                continue
            try:
                if smask:
                    pix = fitz.Pixmap(fitz.Pixmap(doc, xref), fitz.Pixmap(doc, smask))
                    blob, ext = pix.tobytes("png"), "png"
                    w, h = pix.width, pix.height
                else:
                    img = doc.extract_image(xref)
                    blob, ext = img.get("image") or b"", (img.get("ext") or "png").lower()
                    w, h = int(img.get("width") or 0), int(img.get("height") or 0)
            except Exception:  # noqa: BLE001 个别图解码失败不影响其余
                continue
            if len(blob) < 4 * 1024 or w < 100 or h < 100 or ext in ("emf", "wmf", "jb2"):
                continue
            per_page[page_no] += 1
            name = f"ppt_p{page_no:02d}_fig{per_page[page_no]}.{ext}"
            (res_dir / name).write_bytes(blob)
            assets.append(
                FigureAsset(rel_path=f"resources/{name}", page=page_no, width=w, height=h, origin="embedded")
            )
    finally:
        doc.close()
    return assets
