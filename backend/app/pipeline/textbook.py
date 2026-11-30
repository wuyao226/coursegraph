"""教材入库（P0）：PyMuPDF 逐页文本缓存（带 [PAGE X] 锚点）+ 目录树。

- 电子文字页毫秒级完成；扫描版（无文本层）先记空页，再交给硬页解析：
  MinerU（本机装了就用，版面/公式还原最好）→ 没有就用视觉模型逐页转录（云端 VLM，不占本机体积）。
- 目录树优先 fitz.get_toc() 书签；无书签用 flash 从目录前 15 页提取。
- 页码一律用物理页码（1-based），缓存与溯源共用同一坐标。
"""
import asyncio
import tempfile
from pathlib import Path
import re

import fitz
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.schemas.pipeline import TocEntry
from app.services.llm import LLMError, LLMNotConfigured, LLMUnreachable, chat_json, chat_vision, load_llm_config

_TOC_ADAPTER = TypeAdapter(list[TocEntry])


def textbook_dir(course_data_dir: str) -> Path:
    d = Path(course_data_dir) / "textbook"
    (d / "pages").mkdir(parents=True, exist_ok=True)
    return d


def _page_file(course_data_dir: str, page: int) -> Path:
    return textbook_dir(course_data_dir) / "pages" / f"page_{page:04d}.txt"


def _page_file_has_text(path: Path) -> bool:
    """缓存文件里锚点之后是否有正文（扫描页未 OCR 时为空）。"""
    if not path.exists():
        return False
    body = path.read_text(encoding="utf-8", errors="ignore")
    return bool(body.split("] ---\n", 1)[-1].strip())


def _reset_if_textbook_changed(course_data_dir: str, pdf_path: str) -> None:
    """换了教材（文件指纹不同）就清掉上一份的页缓存与目录树。

    扫描页的转录正文会在重新入库时被保留（见 ingest_textbook），所以缓存必须认教材文件：
    否则换一份教材再建库，旧教材的转录会配着新教材的页码进导图，而且不会报错。
    """
    from app.pipeline.renderer import courseware_signature  # 延迟导入：renderer 较重，这里只用它的指纹函数

    root = textbook_dir(course_data_dir)
    marker = root / ".pdf.sig"
    sig = courseware_signature(pdf_path)
    try:
        previous = marker.read_text(encoding="utf-8").strip()
    except OSError:
        previous = ""
    if previous and previous != sig:
        import shutil

        shutil.rmtree(root / "pages", ignore_errors=True)
        (root / "toc.json").unlink(missing_ok=True)
    (root / "pages").mkdir(parents=True, exist_ok=True)
    marker.write_text(sig, encoding="utf-8")


def ingest_textbook(course_data_dir: str, pdf_path: str) -> tuple[int, int]:
    """逐页抽取并缓存。返回 (总页数, 有文字层的页数)。

    扫描页（无文字层）先记空缓存，再交给硬页解析：MinerU（本机装了就用）或云端视觉模型逐页转录。
    同一份教材重新入库时，扫描页上已有的转录正文不会被空串覆盖；换了一份教材则整份缓存作废。
    """
    _reset_if_textbook_changed(course_data_dir, pdf_path)
    doc = fitz.open(pdf_path)
    total = len(doc)
    text_pages = 0
    for i in range(1, total + 1):
        text = doc[i - 1].get_text("text").strip()
        if text:
            text_pages += 1
        target = _page_file(course_data_dir, i)
        if not text and _page_file_has_text(target):
            # 扫描页本来就没有文字层；同一份教材上次云端转录 / MinerU 的成果别在这里被空串覆盖掉
            continue
        target.write_text(f"--- [PAGE {i}] ---\n{text}", encoding="utf-8")
    doc.close()
    return total, text_pages


# ---------- 云端 OCR（MinerU 缺席时的硬页兜底：视觉模型逐页转录） ----------

OCR_DPI = 150          # 150dpi 足够认字：A4 扫描页约 400KB PNG，模型端不会被压到看不清
OCR_CONCURRENCY = 3    # 云端并发：太快容易被限流，太慢建库要等太久
OCR_MAX_TOKENS = 16384 # 密排页实测「思考 token + JSON」近 1 万；8192 会截成非法 JSON（finish=length）


class _PageText(BaseModel):
    """视觉模型逐页转录的输出契约。"""

    text: str = Field(default="")


_OCR_SYSTEM = (
    "你是教材扫描页的文字转录器。逐字转录页面全部正文：保持标题层级与段落顺序，"
    "公式写成行内 LaTeX（$...$），表格写成 Markdown 表格。"
    '只输出 JSON：{"text": "转录文本"}。不要总结、不要解释、不要描述版面。'
)


async def ocr_hard_pages(
    db: Session, course_data_dir: str, pdf_path: str, pages: list[int], on_log=None
) -> int:
    """用视觉模型逐页转录扫描页，写回页缓存；返回成功页数。

    MinerU 是重量级依赖（torch + 版面/公式模型，装不进桌面版 exe）；整章扫描教材
    （十几页到几十页）交给云端 VLM 转录几分钟就够，不必为 OCR 在本机装一整套。
    没配视觉模型、或纯本地档不走向云端视觉模型时返回 0，调用方据此给出明确提示。
    """
    todo = [p for p in pages if not page_has_text(course_data_dir, p)]
    cap = env_settings.textbook_ocr_max_pages
    if cap > 0 and len(todo) > cap:
        if on_log:
            on_log(f"扫描页 {len(todo)} 页超过云端转录上限 {cap} 页（TEXTBOOK_OCR_MAX_PAGES），只转录前 {cap} 页")
        todo = todo[:cap]
    if not todo:
        return 0
    if not load_llm_config(db)["vision"]:
        if on_log:
            on_log("没有配置云端视觉模型：扫描页无法转录，请在设置中心填视觉模型（或安装 MinerU）")
        return 0

    ok = 0
    stop: dict[str, str] = {}  # 端点级失败（未配置/不可达）时短路，别把同样的错刷 18 遍
    sem = asyncio.Semaphore(OCR_CONCURRENCY)

    def _log(msg: str) -> None:
        if on_log:
            on_log(msg)

    with tempfile.TemporaryDirectory() as td:
        doc = fitz.open(pdf_path)

        async def one(page: int) -> None:
            nonlocal ok
            if stop:
                return
            async with sem:
                png = Path(td) / f"p{page:04d}.png"
                try:
                    doc[page - 1].get_pixmap(dpi=OCR_DPI).save(str(png))
                except Exception as e:  # noqa: BLE001 单页渲染失败不影响其它页
                    _log(f"P{page} 渲染失败，跳过：{str(e)[:80]}")
                    return
                last: LLMError | None = None
                r = None
                # 输出被 token 上限截断时再给一次翻倍预算（密排页的思考 token 波动很大）
                for mt in (OCR_MAX_TOKENS, OCR_MAX_TOKENS * 2):
                    try:
                        r = await chat_vision(
                            db, "slide_extract", _OCR_SYSTEM,
                            f"转录这一页教材（第 {page} 页）。", [png], _PageText, max_tokens=mt,
                        )
                        break
                    except LLMError as e:
                        if isinstance(e, (LLMNotConfigured, LLMUnreachable)):
                            stop.setdefault("why", str(e)[:120])
                            _log(f"P{page} 云端转录失败，保留空缓存：{str(e)[:120]}")
                            return
                        last = e
                if r is None:
                    _log(f"P{page} 云端转录失败（输出截断或解析不出），保留空缓存：{str(last)[:100]}")
                    return
                text = r.text.strip()
                if not text:
                    _log(f"P{page} 转录结果为空（疑似纯图页）")
                    return
                _page_file(course_data_dir, page).write_text(
                    f"--- [PAGE {page}] ---\n{text}", encoding="utf-8"
                )
                ok += 1
                _log(f"P{page} 转录完成（{len(text)} 字）")

        # 全量排队，Semaphore 控制同时在飞的请求数
        await asyncio.gather(*(one(p) for p in todo))
        doc.close()
    if stop and ok == 0:
        _log(f"云端转录中断：{stop['why']}")
    return ok


# ---------- MinerU 硬页 adapter（P2，PLAN §4.7）：本机装了就用，版面/公式还原最好 ----------

def mineru_available() -> bool:
    """探测 MinerU（CLI 或 python 包），可选增强包，未安装优雅降级。"""
    import shutil as _shutil

    if _shutil.which("mineru") or _shutil.which("magic-pdf"):
        return True
    try:
        import magic_pdf  # noqa: F401

        return True
    except ImportError:
        return False


def detect_hard_pages(course_data_dir: str, total_pages: int) -> list[int]:
    """识别需要重解析的硬页面：扫描页（缓存无文本）与公式密集页。"""
    hard: list[int] = []
    for i in range(1, total_pages + 1):
        f = _page_file(course_data_dir, i)
        if not f.exists():
            continue
        body = f.read_text(encoding="utf-8", errors="ignore")
        text = body.split("--- [PAGE", 1)[-1].split("] ---\n", 1)[-1]
        if not text.strip():
            hard.append(i)  # 扫描页：无文本层
        elif text.count("∫") + text.count("∑") + text.count("∂") >= 6:
            hard.append(i)  # 公式密集：MinerU 能还原为带 LaTeX 的 Markdown
    return hard


def run_mineru_hard_pages(course_data_dir: str, pdf_path: str, pages: list[int], on_log=None) -> int:
    """用 MinerU 重解析硬页（pipeline 后端），产物覆盖页缓存。返回成功页数。

    未安装 MinerU 直接返回 0（调用方记日志降级）；这是可选增强包，不在核心演示路径。
    """
    if not pages or not mineru_available():
        return 0
    import shutil as _shutil
    import subprocess
    import tempfile

    import fitz as _fitz

    ok = 0
    for page in pages:
        with tempfile.TemporaryDirectory() as td:
            # 抽出单页 PDF 交给 MinerU（避免整本重跑）
            src = fitz.open(pdf_path)
            out = _fitz.open()
            out.insert_pdf(src, from_page=page - 1, to_page=page - 1)
            src.close()
            single = Path(td) / f"p{page}.pdf"
            out.save(str(single))
            out.close()

            cli = _shutil.which("mineru") or _shutil.which("magic-pdf")
            cmd = [cli, "-p", str(single), "-o", td, "-m", "pipeline", "-b", "1"]
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=600, check=False)
            except (OSError, subprocess.TimeoutExpired):
                r = None
            md = next(iter(Path(td).rglob("*.md"))) if r and r.returncode == 0 else None
            if md:
                body = md.read_text(encoding="utf-8", errors="ignore").strip()
                if body:
                    _page_file(course_data_dir, page).write_text(
                        f"--- [PAGE {page}] ---\n{body}", encoding="utf-8"
                    )
                    ok += 1
                    continue
            if on_log:
                on_log(f"MinerU 解析 P{page} 失败，保留原缓存")
    return ok


def toc_from_bookmarks(pdf_path: str) -> list[TocEntry] | None:
    """fitz.get_toc() → 层级树。至少要有 2 个条目才可用。"""
    doc = fitz.open(pdf_path)
    toc_flat = doc.get_toc()  # [(level, title, page)]
    doc.close()
    if len(toc_flat) < 2:
        return None

    roots: list[TocEntry] = []
    stack: list[TocEntry] = []
    for level, title, page in toc_flat:
        entry = TocEntry(title=title.strip()[:200], page=page, level=min(level, 3))
        while stack and stack[-1].level >= entry.level:
            stack.pop()
        if not stack:
            roots.append(entry)
        else:
            stack[-1].children.append(entry)
        stack.append(entry)
    return roots


class _TocItem(BaseModel):
    """flash 提取目录的输出契约。"""

    title: str
    page: int
    level: int = 1
    children: list["_TocItem"] = Field(default_factory=list)


class _TocList(BaseModel):
    root: list[_TocItem] = Field(default_factory=list)


async def toc_from_llm(db: Session, course_data_dir: str, total_pages: int) -> list[TocEntry]:
    """无书签兜底：flash 从目录前 15 页文本提取「章→节→起始页」。"""
    sample = load_cached_pages(course_data_dir, list(range(1, min(16, total_pages) + 1)))
    result = await chat_json(
        db,
        "toc_extract",
        "你从教材目录页文本中提取层级目录索引树。页码取目录标注的物理页码。",
        (
            f"目录页文本（含 [PAGE N] 锚点）：\n{sample[:12000]}\n\n"
            '输出 JSON：{"root": [{title, page:int 起始物理页, level:1章|2节, children:[同构]}]}'
        ),
        _TocList,
        max_tokens=4096,
    )
    return _convert_toc_items(result.root)


def _convert_toc_items(items: list[_TocItem]) -> list[TocEntry]:
    return [
        TocEntry(
            title=it.title[:200],
            page=max(1, it.page),
            level=it.level,
            children=_convert_toc_items(it.children),
        )
        for it in items
    ]


def save_toc(course_data_dir: str, roots: list[TocEntry]) -> None:
    path = textbook_dir(course_data_dir) / "toc.json"
    path.write_text(_TOC_ADAPTER.dump_json(roots).decode("utf-8"), encoding="utf-8")


def load_cached_toc(course_data_dir: str) -> list[TocEntry] | None:
    path = textbook_dir(course_data_dir) / "toc.json"
    if not path.exists():
        return None
    try:
        return _TOC_ADAPTER.validate_json(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def page_has_text(course_data_dir: str, page: int) -> bool:
    """该教材页是否缓存到了文字层（扫描页未 OCR 时为空）。"""
    return _page_file_has_text(_page_file(course_data_dir, page))


def trim_blank_edges(course_data_dir: str, start: int, end: int) -> tuple[int, int]:
    """裁掉对齐区间两端没有文字层的页（章间空白页等），至少保留一页。

    实测：模型按目录树给出的区间常把空白页一并带入；裁边后区间与真实内容页吻合。
    整个区间都没有文字层（扫描版未 OCR）时原样返回，不臆测内容在哪一页。
    """
    if not any(page_has_text(course_data_dir, p) for p in range(start, end + 1)):
        return start, end
    s, e = start, end
    while s < e and not page_has_text(course_data_dir, s):
        s += 1
    while e > s and not page_has_text(course_data_dir, e):
        e -= 1
    return s, e


def load_cached_pages(course_data_dir: str, pages: list[int]) -> str:
    """按页码加载缓存的教材原文（锚点已含在文件头）。"""
    parts: list[str] = []
    for p in pages:
        f = _page_file(course_data_dir, p)
        if f.exists():
            parts.append(f.read_text(encoding="utf-8"))
    return "\n".join(parts)


def render_toc_tree(roots: list[TocEntry], max_children: int = 40) -> str:
    """目录树渲染为紧凑文本（粗对齐 prompt 输入）。"""
    lines: list[str] = []

    def walk(entries: list[TocEntry], depth: int = 0):
        for e in entries[:max_children]:
            lines.append(f"{'  ' * depth}- {e.title} → 起始P{e.page}")
            walk(e.children, depth + 1)

    walk(roots)
    return "\n".join(lines) or "（空目录）"


_CH_TOKEN = re.compile(r"第[0-9一二三四五六七八九十百零〇两]+[章节讲单元]")


def chapter_label_for_page(page: int, toc: list[TocEntry] | None) -> str:
    """由目录树确定某教材页所属章节标注（如「第3章」）；无法确定返回空串（溯源省略章节）。"""
    if not toc:
        return ""
    best_page, label = 0, ""

    def walk(entries: list[TocEntry]) -> None:
        nonlocal best_page, label
        for e in entries:
            m = _CH_TOKEN.search(e.title)
            if m and e.page <= page and e.page >= best_page:
                best_page, label = e.page, m.group(0)
            walk(e.children)

    walk(toc)
    return label
