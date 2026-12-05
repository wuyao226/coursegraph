"""视觉轨基础设施（P2/P5/P6，PLAN 难题1 双轨解析）：

- 渲染轨引擎链（按速度与保真度排序，逐个降级）：
  1) PowerPoint COM（本机实测 6 页约 10s；LibreOffice 同一文件需数分钟）
  2) WPS Presentation COM（KWPP.Application）
  3) LibreOffice headless 转 PDF → PyMuPDF 逐页 PNG
  .pdf 课件不需要任何 Office：PyMuPDF 直接逐页渲染。
  全部不可用时返回 None，管线回退文本轨。COM 调用进程内串行（桌面应用单实例）。
- 缓存认课件指纹：渲染图与逐页视觉缓存都跟着课件文件走，换一章 / 重传改过的课件时旧缓存作废。
- 嵌入图直提：python-pptx 抽取独立嵌入图片（不需要任何 Office），
  尺寸/频次启发式过滤校徽与背景装饰（同图出现≥3 页判装饰）。
- bbox 裁剪：从渲染整页图按归一化 bbox 用 Pillow 裁出流程图入 resources/。
- .ppt 老格式：入库时经 PowerPoint / WPS COM 或 LibreOffice 转成 .pptx。
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import fitz
from PIL import Image

from app.core.config import BACKEND_DIR

RENDER_WIDTH, RENDER_HEIGHT = 1440, 1080
_COM_LOCK = threading.Lock()  # PowerPoint/WPS COM 必须串行调用


def find_soffice() -> str | None:
    """探测 LibreOffice 可执行文件（PATH → 常见安装路径）。"""
    if p := shutil.which("soffice"):
        return p
    candidates = [
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/usr/bin/soffice",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def render_pptx_to_pdf(pptx_path: str, out_dir: Path) -> Path | None:
    """LibreOffice headless 转 PDF；失败返回 None（调用方降级）。"""
    soffice = find_soffice()
    if not soffice:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = out_dir / "_lo_profile"
    cmd = [
        soffice, "--headless", "--norestore",
        f"-env:UserInstallation=file:///{profile.as_posix().lstrip('/')}",
        "--convert-to", "pdf", "--outdir", str(out_dir), pptx_path,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    pdf = out_dir / (Path(pptx_path).stem + ".pdf")
    return pdf if pdf.exists() else None


def render_pdf_pages(pdf_path: Path, out_dir: Path, zoom: float = 2.0, width: int | None = None) -> list[Path]:
    """PDF 逐页渲染高清 PNG（slide_01.png…）。给 width 时按页宽自适应缩放到该像素宽（PDF 课件轨）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    pages: list[Path] = []
    doc = fitz.open(str(pdf_path))
    for i in range(1, len(doc) + 1):
        png = out_dir / f"slide_{i:02d}.png"
        if not png.exists():  # 缓存复用
            page = doc[i - 1]
            z = zoom
            if width and page.rect.width > 0:
                z = min(max(width / page.rect.width, 1.0), 4.0)
            page.get_pixmap(matrix=fitz.Matrix(z, z)).save(str(png))
        pages.append(png)
    doc.close()
    return pages


def courseware_signature(path: str) -> str:
    """课件文件的内容指纹（SHA-1 前 16 位）。渲染图与视觉缓存都认它，不认课程目录。"""
    try:
        h = hashlib.sha1()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError:
        return "missing"


def _sorted_slides(slides_dir: Path) -> list[Path]:
    return sorted(slides_dir.glob("slide_*.png"), key=lambda p: int(p.stem.split("_")[-1]))


COM_TIMEOUT = 300  # 秒：空闲时 6 页约 10~25s，机器繁忙时实测近 90s；超时视为该引擎不可用


def _debug(message: str) -> None:
    if os.environ.get("ZHIMAI_RENDER_DEBUG"):
        print(message, flush=True)


def _com_available() -> bool:
    if os.name != "nt":
        return False
    try:
        import win32com.client  # noqa: F401 pywin32 可选依赖
        return True
    except ImportError:
        return False


def _worker_command(action: str, args: list[str]) -> list[str]:
    """COM 子进程的命令行。

    开发 / Docker 有独立解释器，直接跑 com_worker 模块；打包成单个 exe 后 sys.executable 就是
    程序自己，没有解释器可用，改为让 exe 接住 `--zhimai-com-worker`（desktop_main.py 里分发），
    否则子进程会把整个 Web 服务再起一遍。
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--zhimai-com-worker", action, *args]
    return [sys.executable, "-m", "app.pipeline.com_worker", action, *args]


def _run_com(action: str, args: list[str], label: str) -> bool:
    """在独立子进程里执行一个 COM 动作（串行、带超时）。成功返回 True，失败原因只在调试开关下打印。"""
    if not _com_available():
        return False
    with _COM_LOCK:
        try:
            r = subprocess.run(
                _worker_command(action, args),
                cwd=str(BACKEND_DIR),  # `-m app.pipeline.com_worker` 要能找到 app 包
                capture_output=True, text=True, timeout=COM_TIMEOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            _debug(f"[{label}] FAIL {type(e).__name__}: {e}")
            return False
    if r.returncode != 0:
        _debug(f"[{label}] rc={r.returncode} {r.stderr[-400:]}")
        return False
    return True


def _render_via_com(progid: str, pptx_path: str, slides_dir: Path) -> list[Path] | None:
    """PowerPoint / WPS COM：子进程逐页 Slide.Export 为 PNG（保真度与速度俱佳）。"""
    if not _com_available():
        return None
    slides_dir = Path(slides_dir).resolve()
    slides_dir.mkdir(parents=True, exist_ok=True)
    if not _run_com(
        "render",
        [progid, str(Path(pptx_path).resolve()), str(slides_dir), str(RENDER_WIDTH), str(RENDER_HEIGHT)],
        f"render:{progid}",
    ):
        return None
    pages = _sorted_slides(slides_dir)
    return pages if pages else None


def render_slides(pptx_path: str, course_data_dir: str) -> list[Path] | None:
    """渲染轨入口：课件 → 逐页高清 PNG（slide_01.png…）。

    .pptx → 引擎链 PowerPoint → WPS → LibreOffice；.pdf 课件 → PyMuPDF 直接渲染（不需要 Office）。
    全部不可用返回 None，管线回退文本轨。
    缓存认课件指纹而不是课程目录：同一门课换一章、或重传改过的课件时，旧渲染与逐页视觉缓存一并作废
    （否则第二章会直接复用第一章的幻灯片图）。
    """
    if not Path(pptx_path).is_file():
        return None  # 课件不存在：别去拉起 Office，会弹出「找不到文件」的模态框把进程挂住
    slides_dir = Path(course_data_dir) / "slides"
    done_marker = slides_dir / ".done"
    sig = courseware_signature(pptx_path)
    if done_marker.exists() and done_marker.read_text(encoding="utf-8").strip().endswith(sig):
        pages = _sorted_slides(slides_dir)
        if pages:
            return pages
    if slides_dir.exists():  # 换了课件：旧渲染作废（连同逐页视觉缓存与 LibreOffice 的中间产物）
        shutil.rmtree(slides_dir, ignore_errors=True)
        shutil.rmtree(Path(course_data_dir) / "vision", ignore_errors=True)

    if str(pptx_path).lower().endswith(".pdf"):
        pages = render_pdf_pages(Path(pptx_path), slides_dir, width=RENDER_WIDTH) if Path(pptx_path).is_file() else None
        engine_used = "PDF"
    else:
        pages, engine_used = None, None
        for name, engine in (
            ("PowerPoint", lambda: _render_via_com("PowerPoint.Application", pptx_path, slides_dir)),
            ("WPS", lambda: _render_via_com("KWPP.Application", pptx_path, slides_dir)),
            ("LibreOffice", lambda: _render_pptx_soffice(pptx_path, slides_dir)),
        ):
            pages = engine()
            if pages:
                engine_used = name
                break
    if not pages:
        return None
    done_marker.write_text(f"{engine_used or 'ok'}|{sig}", encoding="utf-8")
    return pages


def _render_pptx_soffice(pptx_path: str, slides_dir: Path) -> list[Path] | None:
    """LibreOffice 兜底（无 MS Office/WPS 的机器）。"""
    pdf = render_pptx_to_pdf(pptx_path, slides_dir)
    if pdf is None:
        return None
    return render_pdf_pages(pdf, slides_dir)


# ---------- 老格式 .ppt → .pptx（P6 · 6.1b） ----------

def convert_ppt_to_pptx(ppt_path: str, pptx_path: str) -> str:
    """老格式 .ppt 入库时转成 .pptx：PowerPoint COM → WPS COM → LibreOffice。

    返回 .pptx 路径；三个引擎都不可用（或文件损坏）时抛 RuntimeError，消息是给用户看的中文说明。
    """
    src, dst = Path(ppt_path).resolve(), Path(pptx_path).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    for progid in ("PowerPoint.Application", "KWPP.Application"):
        if _run_com("convert", [progid, str(src), str(dst)], f"convert:{progid}") and dst.is_file():
            return str(dst)
        dst.unlink(missing_ok=True)  # 引擎留下了残缺文件：清掉再试下一个
    soffice = find_soffice()
    if soffice:  # soffice 的输出名跟输入名走（a.ppt → a.pptx），先转进临时目录再挪到目标位置
        with tempfile.TemporaryDirectory(prefix="zhimai_ppt_") as td:
            profile = Path(td) / "_lo_profile"
            cmd = [
                soffice, "--headless", "--norestore",
                f"-env:UserInstallation=file:///{Path(td).as_posix().lstrip('/')}",
                "--convert-to", "pptx", "--outdir", td, str(src),
            ]
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=600, check=False)
                produced = Path(td) / (src.stem + ".pptx")
                if r.returncode == 0 and produced.is_file() and produced.stat().st_size > 0:
                    shutil.copyfile(produced, dst)
                    return str(dst)
            except (OSError, subprocess.TimeoutExpired, shutil.Error):
                pass
    raise RuntimeError(
        "无法把 .ppt 转换成 .pptx：本机没有可用的 PowerPoint / WPS / LibreOffice，或文件已损坏。"
        "请先用 Office 打开并另存为 .pptx 再上传"
    )


# ---------- 嵌入图片直提 ----------

@dataclass
class FigureAsset:
    """一张可嵌入的图（嵌入原图或 bbox 裁剪图），相对 course data dir。"""
    rel_path: str                 # resources/ppt_p05_fig1.png
    page: int
    width: int
    height: int
    origin: str = "embedded"      # embedded | crop
    desc: str = ""                # VLM 对图的描述（合成 prompt 用）
    kind: str = ""                # VLM 给的图类型（mechanism / curve / structure / flow / table / chart / photo / decoration）
    verified: bool = True         # 裁图核验是否通过：嵌入原图直提、或没开核验时视为通过
    review_note: str = ""         # 核验留下的说明（重裁过、哪里不合格）


def extract_embedded_images(pptx_path: str, course_data_dir: str) -> list[FigureAsset]:
    """python-pptx 直提独立嵌入图片，过滤装饰后登记为 FigureAsset。"""
    from pptx import Presentation

    res_dir = Path(course_data_dir) / "resources"
    res_dir.mkdir(parents=True, exist_ok=True)
    prs = Presentation(pptx_path)

    raw: list[tuple[int, bytes, str]] = []  # (page, blob, ext)
    for idx, slide in enumerate(prs.slides, start=1):
        for shape in slide.shapes:
            if shape.shape_type == 13 or getattr(shape, "image", None) is not None:  # PICTURE
                try:
                    img = shape.image
                except Exception:  # noqa: BLE001 非图片占位等
                    continue
                ext = (img.ext or "png").lower()
                if ext in ("emf", "wmf"):  # 矢量小图标，跳过
                    continue
                raw.append((idx, img.blob, ext))

    # 频次过滤：同一内容出现 ≥3 页 → 校徽/水印/背景装饰
    freq = Counter(hashlib.md5(b).hexdigest() for _, b, _ in raw)

    assets: list[FigureAsset] = []
    per_page: Counter[int] = Counter()
    for page, blob, ext in raw:
        if freq[hashlib.md5(blob).hexdigest()] >= 3:
            continue
        if len(blob) < 4 * 1024:  # <4KB 小图标/分隔线
            continue
        import io

        try:
            with Image.open(io.BytesIO(blob)) as im:
                w, h = im.size
        except Exception:  # noqa: BLE001
            continue
        if w < 100 or h < 100:  # 尺寸过小的装饰
            continue
        per_page[page] += 1
        name = f"ppt_p{page:02d}_fig{per_page[page]}.{ext}"
        (res_dir / name).write_bytes(blob)
        assets.append(
            FigureAsset(rel_path=f"resources/{name}", page=page, width=w, height=h, origin="embedded")
        )
    return assets


# ---------- bbox 裁剪（VLM 归一化坐标 → Pillow） ----------

def crop_figure(
    rendered_png: Path,
    bbox_norm: tuple[float, float, float, float],
    out_path: Path,
    page: int,
    pad: float = 0.01,
) -> FigureAsset | None:
    """按归一化 bbox（x1,y1,x2,y2 ∈ [0,1]）从整页渲染图裁剪。失败返回 None。"""
    try:
        with Image.open(rendered_png) as im:
            W, H = im.size
            x1 = max(0, int(bbox_norm[0] * W - pad * W))
            y1 = max(0, int(bbox_norm[1] * H - pad * H))
            x2 = min(W, int(bbox_norm[2] * W + pad * W))
            y2 = min(H, int(bbox_norm[3] * H + pad * H))
            if x2 - x1 < 50 or y2 - y1 < 50:  # 裁剪区域过小
                return None
            out_path.parent.mkdir(parents=True, exist_ok=True)
            crop = im.crop((x1, y1, x2, y2))
            crop.save(str(out_path))
            w, h = crop.size
    except Exception:  # noqa: BLE001
        return None
    return FigureAsset(
        rel_path=f"resources/{out_path.name}", page=page, width=w, height=h, origin="crop"
    )
