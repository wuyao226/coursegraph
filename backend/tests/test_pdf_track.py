"""PDF 课件轨与 .ppt 转换测试（P6 · 6.1a / 6.1b）。

PDF 课件没有占位符和备注，标题与要点全靠字号和位置判断；这里的用例都在验证这些判断，
以及渲染缓存必须跟着课件文件走（换一章不能复用上一章的幻灯片图）。
单测不碰 Office：COM 与 LibreOffice 一律用替身。
"""
import io
import os
import subprocess
import sys
from pathlib import Path

import fitz
import pytest
from PIL import Image

from app.pipeline import pdf_track, renderer
from app.schemas.pipeline import SlideCard

_CJK = "china-s"  # MuPDF 内置中文字体


def _png(w=420, h=300, color=None) -> bytes:
    """一张图：默认填随机噪声（不可压缩，远超装饰图的 4KB 体积门槛）；给 color 时是纯色小体积图。"""
    img = (
        Image.frombytes("RGB", (w, h), os.urandom(w * h * 3)) if color is None
        else Image.new("RGB", (w, h), color)
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_pdf(path: Path, pages: list[tuple[str, list[str]]], header: str = "计算机网络 · 第3章") -> Path:
    """每页：页眉（小字，每页重复）、大字号标题、正文行、右下角页码。"""
    doc = fitz.open()
    for i, (title, lines) in enumerate(pages, 1):
        page = doc.new_page(width=960, height=540)
        if header:
            page.insert_text((60, 24), header, fontsize=10, fontname=_CJK)
        if title:
            page.insert_text((60, 96), title, fontsize=36, fontname=_CJK)
        for j, line in enumerate(lines):
            page.insert_text((60, 150 + j * 32), line, fontsize=20, fontname=_CJK)
        page.insert_text((900, 530), str(i), fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


# ---------- 文本轨 ----------

def test_extracts_title_and_bullets_and_drops_header_footer(tmp_path):
    pdf = _make_pdf(tmp_path / "deck.pdf", [
        ("3.1 UDP", ["• 无连接", "• • 尽最大努力交付", "- 面向报文"]),  # PowerPoint 导出的项目符号字符
        ("3.2 TCP", ["面向连接", "可靠传输"]),
        ("TCP 三次握手", ["SYN", "SYN+ACK", "ACK"]),
    ])
    cards = pdf_track.extract_pdf_slides(str(pdf))
    assert [c.page for c in cards] == [1, 2, 3]
    assert cards[0].title == "3.1 UDP" and cards[0].bullets == ["无连接", "尽最大努力交付", "面向报文"]
    assert cards[1].title == "3.2 TCP" and cards[2].title == "TCP 三次握手"
    assert all(c.notes == "" for c in cards)             # PDF 没有演讲者备注
    flat = [b for c in cards for b in c.bullets] + [c.title for c in cards]
    assert not any("计算机网络" in t for t in flat)        # 每页重复的页眉不进要点
    assert not any(t.strip() in {"1", "2", "3"} for t in flat)  # 页码不进要点


def test_strip_bullet_keeps_negative_numbers():
    assert pdf_track._strip_bullet("• • SYN") == "SYN"
    assert pdf_track._strip_bullet("– 面向报文") == "面向报文"
    assert pdf_track._strip_bullet("-20 dB 的信噪比") == "-20 dB 的信噪比"
    assert pdf_track._strip_bullet("*第 3 章") == "*第 3 章"
    assert pdf_track._strip_bullet("　▪  慢开始") == "慢开始"


def test_title_merges_wrapped_line_and_falls_back_to_first_line(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=960, height=540)  # 换行的长标题 + 正文
    page.insert_text((60, 96), "可靠传输的工作原理：", fontsize=36, fontname=_CJK)
    page.insert_text((60, 140), "停止等待协议", fontsize=36, fontname=_CJK)
    page.insert_text((60, 220), "无差错情况", fontsize=20, fontname=_CJK)
    page.insert_text((60, 400), "结论：可靠", fontsize=36, fontname=_CJK)  # 页面下方同样字号的结论句，不是标题
    page2 = doc.new_page(width=595, height=842)  # 通篇同一字号的讲义：只取首行当标题
    page2.insert_text((50, 60), "一、传输层的功能", fontsize=12, fontname=_CJK)
    page2.insert_text((50, 78), "提供端到端的逻辑通信", fontsize=12, fontname=_CJK)  # 行距很紧也不能并进标题
    page2.insert_text((50, 96), "复用与分用", fontsize=12, fontname=_CJK)
    doc.save(str(tmp_path / "t.pdf"))
    doc.close()
    cards = pdf_track.extract_pdf_slides(str(tmp_path / "t.pdf"))
    assert cards[0].title == "可靠传输的工作原理： 停止等待协议"
    assert cards[0].bullets == ["无差错情况", "结论：可靠"]
    assert cards[1].title == "一、传输层的功能"
    assert cards[1].bullets == ["提供端到端的逻辑通信", "复用与分用"]


def test_pdf_without_text_layer_is_rejected(tmp_path):
    doc = fitz.open()  # 扫描版：整页是一张图
    page = doc.new_page(width=960, height=540)
    page.insert_image(page.rect, stream=_png(960, 540, color=(200, 200, 200)))
    doc.save(str(tmp_path / "scan.pdf"))
    doc.close()
    with pytest.raises(pdf_track.PdfTrackError, match="没有文字层"):
        pdf_track.extract_pdf_slides(str(tmp_path / "scan.pdf"))


def test_mostly_scanned_pdf_is_rejected(tmp_path):
    """大部分页面是图、只有零星几页有文字：节划分靠不住，同样按没有文字层处理。"""
    doc = fitz.open()
    for i in range(5):
        page = doc.new_page(width=960, height=540)
        if i == 0:
            page.insert_text((60, 96), "目录", fontsize=30, fontname=_CJK)
        else:
            page.insert_image(page.rect, stream=_png(960, 540, color=(200, 200, 200)))
    doc.save(str(tmp_path / "mixed.pdf"))
    doc.close()
    with pytest.raises(pdf_track.PdfTrackError, match="几乎没有文字层"):
        pdf_track.extract_pdf_slides(str(tmp_path / "mixed.pdf"))


# ---------- 嵌入图直提 ----------

def test_extract_pdf_images_keeps_diagrams_drops_background_and_logo(tmp_path):
    doc = fitz.open()
    logo = _png(150, 150)  # 够大够重：只能靠「三页重复」这条规则被排除
    for i in range(3):
        page = doc.new_page(width=960, height=540)
        page.insert_image(fitz.Rect(840, 20, 930, 110), stream=logo)       # 每页一枚校徽
        if i == 0:
            page.insert_image(fitz.Rect(200, 150, 560, 420), stream=_png())  # 流程图
        if i == 1:
            page.insert_image(page.rect, stream=_png(960, 540))             # 铺满整页的背景图
            page.insert_image(fitz.Rect(300, 200, 640, 440), stream=_png())
        if i == 2:
            page.insert_image(fitz.Rect(100, 100, 140, 130), stream=_png(40, 30))  # 小图标
    doc.save(str(tmp_path / "imgs.pdf"))
    doc.close()

    assets = pdf_track.extract_pdf_images(str(tmp_path / "imgs.pdf"), str(tmp_path / "data"))
    assert sorted((a.page, a.width, a.height) for a in assets) == [(1, 420, 300), (2, 420, 300)]
    assert all(a.origin == "embedded" and a.rel_path.startswith("resources/ppt_p") for a in assets)
    assert all((tmp_path / "data" / a.rel_path).is_file() for a in assets)
    assert assets[0].rel_path != assets[1].rel_path


# ---------- 渲染缓存：跟着课件指纹走 ----------

def test_render_slides_renders_pdf_without_office_and_caches_by_signature(tmp_path):
    data = tmp_path / "data"
    deck_a = _make_pdf(tmp_path / "a.pdf", [("3.1 UDP", ["无连接"]), ("3.2 TCP", ["面向连接"])])
    pages = renderer.render_slides(str(deck_a), str(data))
    assert [p.name for p in pages] == ["slide_01.png", "slide_02.png"]
    with Image.open(pages[0]) as im:
        assert abs(im.width - renderer.RENDER_WIDTH) <= 2   # 与 COM 渲染同宽，VLM 的 bbox 裁剪口径一致
    done = data / "slides" / ".done"
    assert done.read_text(encoding="utf-8") == f"PDF|{renderer.courseware_signature(str(deck_a))}"

    stamp = pages[0].stat().st_mtime_ns
    assert renderer.render_slides(str(deck_a), str(data)) == pages   # 同一份课件：命中缓存
    assert pages[0].stat().st_mtime_ns == stamp

    # 换了一份课件（下一章 / 改过的文件）：旧渲染和逐页视觉缓存一并作废
    (data / "vision").mkdir()
    (data / "vision" / "page_01.json").write_text("{}", encoding="utf-8")
    deck_b = _make_pdf(tmp_path / "b.pdf", [("3.3 拥塞控制", ["慢开始"])] * 3)
    pages_b = renderer.render_slides(str(deck_b), str(data))
    assert len(pages_b) == 3 and not (data / "slides" / "slide_04.png").exists()
    assert not (data / "vision" / "page_01.json").exists()
    assert done.read_text(encoding="utf-8").endswith(renderer.courseware_signature(str(deck_b)))


def test_pptx_render_cache_is_keyed_by_courseware(tmp_path, monkeypatch):
    """.pptx 走引擎链；引擎用替身。课件指纹没变才复用，变了就重渲染——
    以前缓存只认课程目录，同一门课建第二章会直接拿到第一章的幻灯片图。"""
    from scripts.make_samples import make_pptx

    deck = tmp_path / "a.pptx"
    make_pptx(str(deck))
    data = tmp_path / "data"
    renders: list[str] = []

    def fake_engine(pptx_path, slides_dir, n=2):
        renders.append(Path(pptx_path).name)
        slides_dir = Path(slides_dir)
        slides_dir.mkdir(parents=True, exist_ok=True)
        for i in range(1, n + 1):
            Image.new("RGB", (1440, 1080), "white").save(slides_dir / f"slide_{i:02d}.png")
        return renderer._sorted_slides(slides_dir)

    monkeypatch.setattr(renderer, "_render_via_com", lambda progid, p, d: fake_engine(p, d))
    monkeypatch.setattr(renderer, "_render_pptx_soffice", lambda p, d: None)
    monkeypatch.setattr(renderer, "find_soffice", lambda: None)

    assert len(renderer.render_slides(str(deck), str(data))) == 2
    assert len(renderer.render_slides(str(deck), str(data))) == 2 and renders == ["a.pptx"]  # 缓存命中
    with open(deck, "ab") as f:  # 课件内容变了（哪怕只有一丁点）
        f.write(b"\n# v2")
    assert len(renderer.render_slides(str(deck), str(data))) == 2 and renders == ["a.pptx", "a.pptx"]
    assert (data / "slides" / ".done").read_text(encoding="utf-8") == f"PowerPoint|{renderer.courseware_signature(str(deck))}"


def test_render_slides_returns_none_when_no_engine(tmp_path, monkeypatch):
    from scripts.make_samples import make_pptx

    deck = tmp_path / "a.pptx"
    make_pptx(str(deck))
    monkeypatch.setattr(renderer, "_render_via_com", lambda *a: None)
    monkeypatch.setattr(renderer, "_render_pptx_soffice", lambda *a: None)
    assert renderer.render_slides(str(deck), str(tmp_path / "data")) is None
    assert renderer.render_slides(str(tmp_path / "nope.pdf"), str(tmp_path / "data")) is None


def test_build_section_plans_skips_sections_xml_for_pdf():
    from app.pipeline.pptx_track import build_section_plans

    cards = [SlideCard(page=1, title="3.1 UDP", bullets=[]), SlideCard(page=2, title="3.2 TCP", bullets=[])]
    plans = build_section_plans("deck.pdf", cards)  # 不是 zip：sections.xml 解析不能把事情搞砸
    assert [p.title for p in plans] == ["3.1 UDP", "3.2 TCP"] and plans[1].pages == [2]


# ---------- .ppt → .pptx（引擎全用替身，单测不碰 Office） ----------

@pytest.fixture
def no_office(monkeypatch):
    monkeypatch.setattr(renderer, "_com_available", lambda: False)
    monkeypatch.setattr(renderer, "find_soffice", lambda: None)


def test_convert_ppt_uses_com_first(monkeypatch, tmp_path):
    src, dst = tmp_path / "old.ppt", tmp_path / "old.pptx"
    src.write_bytes(b"ppt bytes")
    seen: list[list[str]] = []

    def fake_run(script, args, label):
        seen.append(args)
        dst.write_bytes(b"converted")
        return True

    monkeypatch.setattr(renderer, "_com_available", lambda: True)
    monkeypatch.setattr(renderer, "_run_com", fake_run)
    monkeypatch.setattr(renderer, "find_soffice", lambda: pytest.fail("COM 成功后不该再找 LibreOffice"))
    assert renderer.convert_ppt_to_pptx(str(src), str(dst)) == str(dst.resolve())
    assert seen[0][0] == "PowerPoint.Application" and seen[0][2] == str(dst.resolve())


def test_convert_ppt_falls_back_to_libreoffice(monkeypatch, tmp_path):
    src, dst = tmp_path / "old.ppt", tmp_path / "old.pptx"
    src.write_bytes(b"ppt bytes")
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        Path(cmd[cmd.index("--outdir") + 1], "old.pptx").write_bytes(b"from soffice")
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(renderer, "_com_available", lambda: False)   # PowerPoint / WPS 都不行
    monkeypatch.setattr(renderer, "find_soffice", lambda: "/fake/soffice.exe")
    monkeypatch.setattr(renderer.subprocess, "run", fake_run)
    assert renderer.convert_ppt_to_pptx(str(src), str(dst)) == str(dst.resolve())
    assert dst.read_bytes() == b"from soffice"
    assert calls[0][calls[0].index("--convert-to") + 1] == "pptx" and calls[0][-1] == str(src.resolve())


def test_convert_ppt_without_any_engine_is_an_actionable_error(no_office, tmp_path):
    src = tmp_path / "old.ppt"
    src.write_bytes(b"ppt bytes")
    with pytest.raises(RuntimeError, match="另存为 .pptx"):
        renderer.convert_ppt_to_pptx(str(src), str(tmp_path / "old.pptx"))
    assert not (tmp_path / "old.pptx").exists()


# ---------- 真机验证：真 PowerPoint 导出的 .ppt / .pdf（默认跳过） ----------

_SAVE_AS_WORKER = r"""
import sys
import pythoncom
import win32com.client

src, ppt, pdf = sys.argv[1], sys.argv[2], sys.argv[3]
pythoncom.CoInitialize()
app = pres = None
try:
    app = win32com.client.DispatchEx("PowerPoint.Application")
    pres = app.Presentations.Open(src, True, False, False)
    pres.SaveAs(ppt, 1)    # ppSaveAsPresentation（.ppt）
    pres.SaveAs(pdf, 32)   # ppSaveAsPDF
finally:
    for closer in ((lambda: pres.Close()) if pres is not None else (lambda: None),
                   (lambda: app.Quit()) if app is not None else (lambda: None)):
        try:
            closer()
        except Exception:
            pass
    pythoncom.CoUninitialize()
"""


@pytest.mark.skipif(
    os.environ.get("ZHIMAI_OFFICE") != "1",
    reason="真机验证：需要本机装了 PowerPoint。设置 ZHIMAI_OFFICE=1 后运行",
)
def test_real_powerpoint_ppt_and_pdf_roundtrip(tmp_path):
    """示例课件 → PowerPoint 另存为 .ppt / .pdf → 再走 .ppt 转换与 PDF 课件轨。

    验证的是真 PowerPoint 写出来的文件，不是替身：转换后的 .pptx 能进管线，
    导出的 PDF 能取回同样的标题，嵌入的流程图也能被直提出来。
    """
    from pptx import Presentation
    from scripts.make_samples import make_pptx

    from app.pipeline.pptx_track import extract_slides

    make_pptx(str(tmp_path / "sample.pptx"))
    original = extract_slides(str(tmp_path / "sample.pptx"))
    assert len(original) == 6
    # 这段「另存为 .ppt / .pdf」只在测试里用：直接跑解释器，不经过 com_worker（那里只有渲染与转换两个动作）
    done = subprocess.run(
        [sys.executable, "-c", _SAVE_AS_WORKER,
         str(tmp_path / "sample.pptx"), str(tmp_path / "old.ppt"), str(tmp_path / "deck.pdf")],
        capture_output=True,
    )
    assert done.returncode == 0, f"PowerPoint 另存为 .ppt / .pdf 失败：{done.stderr.decode('utf-8', 'ignore')[-400:]}"
    assert (tmp_path / "old.ppt").stat().st_size > 1000 and (tmp_path / "deck.pdf").stat().st_size > 1000

    # .ppt → .pptx
    out = tmp_path / "out.pptx"
    assert renderer.convert_ppt_to_pptx(str(tmp_path / "old.ppt"), str(out)) == str(out.resolve())
    assert len(Presentation(str(out)).slides) == 6
    converted = extract_slides(str(out))
    assert [c.title for c in converted] == [c.title for c in original]
    assert converted[1].notes == original[1].notes == "UDP 考选择题"       # 演讲者备注保留
    assert converted[4].bullets == original[4].bullets

    # PDF 课件轨
    cards = pdf_track.extract_pdf_slides(str(tmp_path / "deck.pdf"))
    assert [c.title for c in cards] == [c.title for c in original], [c.title for c in cards]
    assert cards[4].bullets[:3] == ["SYN", "SYN+ACK", "ACK"] and all(c.notes == "" for c in cards)
    assets = pdf_track.extract_pdf_images(str(tmp_path / "deck.pdf"), str(tmp_path / "data"))
    assert [a.page for a in assets] == [5] and assets[0].width == 560      # 握手流程图被直提
    pages = renderer.render_slides(str(tmp_path / "deck.pdf"), str(tmp_path / "data"))
    assert [p.name for p in pages] == [f"slide_{i:02d}.png" for i in range(1, 7)]
    with Image.open(pages[0]) as im:
        # python-pptx 默认版式是 4:3（960×720pt）：按页宽自适应到 1440，高 1080
        assert abs(im.width - renderer.RENDER_WIDTH) <= 2 and abs(im.height - 1080) <= 4
