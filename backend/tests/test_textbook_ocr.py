"""扫描版教材：云端视觉转录兜底 + 页缓存不覆盖已有 OCR 文本。"""
import asyncio
import shutil

import fitz
import pytest
from PIL import Image

from app.pipeline import textbook


def _scanned_pdf(path, pages: int = 2) -> str:
    """做一份「有图无字」的 PDF：整页是一张图片，PyMuPDF 取不到文本层。"""
    png = path.parent / "page.png"
    Image.new("RGB", (600, 400), "white").save(png)
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=600, height=400)
        page.insert_image(fitz.Rect(0, 0, 600, 400), filename=str(png))
    doc.save(str(path))
    doc.close()
    return str(path)


def _fake_vlm(monkeypatch, text: str = "转录正文：药物代谢动力学研究药物的体内过程。") -> None:
    monkeypatch.setattr(textbook, "load_llm_config", lambda db: {"vision": "fake-vlm"})

    async def fake_chat_vision(db, role, system, prompt, images, schema, max_tokens=4096, tier="vision"):
        assert images and all(p.exists() for p in images)  # 页面确实渲染成 PNG 才交给模型
        return schema(text=text)

    monkeypatch.setattr(textbook, "chat_vision", fake_chat_vision)


def test_ocr_hard_pages_transcribes_scanned_pdf(tmp_path, monkeypatch):
    course = tmp_path / "course"
    pdf = _scanned_pdf(tmp_path / "scan.pdf", pages=2)

    total, text_pages = textbook.ingest_textbook(str(course), str(pdf))
    assert (total, text_pages) == (2, 0)
    hard = textbook.detect_hard_pages(str(course), total)
    assert hard == [1, 2]

    _fake_vlm(monkeypatch)
    logs: list[str] = []
    ok = asyncio.run(textbook.ocr_hard_pages(None, str(course), pdf, hard, on_log=logs.append))

    assert ok == 2
    assert textbook.page_has_text(str(course), 1) and textbook.page_has_text(str(course), 2)
    body = textbook.load_cached_pages(str(course), [1])
    assert body.startswith("--- [PAGE 1] ---")
    assert "药物代谢动力学" in body
    assert any("P1 转录完成" in m for m in logs)


def test_ocr_hard_pages_without_vision_model_is_noop(tmp_path, monkeypatch):
    course = tmp_path / "course"
    pdf = _scanned_pdf(tmp_path / "scan.pdf", pages=1)
    textbook.ingest_textbook(str(course), str(pdf))
    monkeypatch.setattr(textbook, "load_llm_config", lambda db: {"vision": ""})

    logs: list[str] = []
    ok = asyncio.run(textbook.ocr_hard_pages(None, str(course), pdf, [1], on_log=logs.append))
    assert ok == 0
    assert any("没有配置云端视觉模型" in m for m in logs)


def test_reingest_keeps_ocr_text(tmp_path):
    """再来一次建库时，ingest_textbook 不能把上一次云端转录的正文用空串盖掉。"""
    course = tmp_path / "course"
    pdf = _scanned_pdf(tmp_path / "scan.pdf", pages=2)
    textbook.ingest_textbook(str(course), str(pdf))
    ocr_file = textbook._page_file(str(course), 1)
    ocr_file.write_text("--- [PAGE 1] ---\n首过消除：口服药物经肝灭活后进入体循环的药量减少。", encoding="utf-8")

    total, text_pages = textbook.ingest_textbook(str(course), str(pdf))
    assert (total, text_pages) == (2, 0)
    assert textbook.page_has_text(str(course), 1)
    assert "首过消除" in ocr_file.read_text(encoding="utf-8")
    assert not textbook.page_has_text(str(course), 2)  # 没转录过的页仍然是空缓存


def test_switching_textbook_discards_the_previous_books_text(tmp_path):
    """同一门课换一份教材：上一份教材的转录正文必须清掉，不能配着新教材的页码进导图。"""
    course = tmp_path / "course"
    old = _scanned_pdf(tmp_path / "旧版.pdf", pages=2)
    textbook.ingest_textbook(str(course), str(old))
    textbook._page_file(str(course), 1).write_text(
        "--- [PAGE 1] ---\n【旧版教材】第 1 页的云端转录正文", encoding="utf-8"
    )
    textbook._page_file(str(course), 2).write_text(
        "--- [PAGE 2] ---\n【旧版教材】第 2 页的云端转录正文", encoding="utf-8"
    )

    new = _scanned_pdf(tmp_path / "新版.pdf", pages=3)
    total, text_pages = textbook.ingest_textbook(str(course), str(new))
    assert (total, text_pages) == (3, 0)
    assert not any(textbook.page_has_text(str(course), p) for p in (1, 2, 3))
