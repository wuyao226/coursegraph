"""S2 上传建库 API 测试：multipart 上传校验 + 可选增强文件 + 任务创建（管线 mock 掉，隔离库）。"""
from pathlib import Path

import pytest

import app.pipeline.runner  # noqa: F401
from app.models.entities import IngestJob


@pytest.fixture
def client(isolated_app, monkeypatch):
    client, S = isolated_app
    started: list[str] = []

    def fake_start(job_id: str):
        started.append(job_id)

    monkeypatch.setattr("app.api.ingest.start_pipeline", fake_start)
    return client, S, started


def _samples(tmp_path):
    from scripts.make_samples import make_pdf, make_pptx

    make_pptx(str(tmp_path / "ch3.pptx"))
    make_pdf(str(tmp_path / "tb.pdf"))
    return tmp_path / "ch3.pptx", tmp_path / "tb.pdf"


def test_ingest_upload_creates_job(client, tmp_path):
    c, S, started = client
    pptx, pdf = _samples(tmp_path)
    course = c.post("/api/courses", json={"name": "t"}).json()
    with open(pptx, "rb") as f1, open(pdf, "rb") as f2:
        r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第3章"},
                   files={"pptx_file": ("ch3.pptx", f1), "pdf_file": ("tb.pdf", f2)})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert started == [job_id]

    job = c.get(f"/api/ingest/{job_id}").json()
    assert job["chapter_name"] == "第3章" and len(job["stages"]) == 6
    db = S()
    assert db.get(IngestJob, job_id).audio_path == "" and db.get(IngestJob, job_id).focus_paths == []
    db.close()


def test_ingest_requires_at_least_one_file(client):
    """课件与教材不是都必须：一项都没有才拒绝。"""
    c, _, _ = client
    course = c.post("/api/courses", json={"name": "t2"}).json()
    r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "x"})
    assert r.status_code == 400 and "至少上传" in r.json()["detail"]


def test_current_job_lets_the_page_reattach_after_navigation(client, tmp_path):
    """建库页离开再回来：按课程查最近一次任务，就能接上还在跑的进度，而不是回到空表单。"""
    c, S, started = client
    pptx, _ = _samples(tmp_path)
    course = c.post("/api/courses", json={"name": "药理"}).json()
    assert c.get(f"/api/courses/{course['id']}/ingest/current").json() == {"job": None}

    with open(pptx, "rb") as f:
        r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第二十六章"},
                   files={"pptx_file": ("ch.pptx", f)})
    job_id = r.json()["job_id"]
    cur = c.get(f"/api/courses/{course['id']}/ingest/current").json()["job"]
    assert cur["id"] == job_id and cur["status"] == "running" and cur["chapter_name"] == "第二十六章"
    assert len(cur["stages"]) == 6 and cur["created_at"]

    # 同一门课再建一章：current 指向最新那次
    with open(pptx, "rb") as f:
        c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第二十七章"},
               files={"pptx_file": ("ch2.pptx", f)})
    assert c.get(f"/api/courses/{course['id']}/ingest/current").json()["job"]["chapter_name"] == "第二十七章"
    assert c.get("/api/courses/nope/ingest/current").status_code == 404


def test_ingest_accepts_courseware_only(client, tmp_path):
    """只有课件：教材路径留空，任务照常创建（管线走单源模式）。"""
    c, S, started = client
    pptx, _ = _samples(tmp_path)
    course = c.post("/api/courses", json={"name": "deck-only"}).json()
    with open(pptx, "rb") as f1:
        r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第3章"},
                   files={"pptx_file": ("ch3.pptx", f1)})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert started == [job_id]
    db = S()
    job = db.get(IngestJob, job_id)
    assert job.pptx_path.endswith(".pptx") and job.pdf_path == ""
    db.close()


def test_ingest_accepts_textbook_only(client, tmp_path):
    """只有教材：课件路径留空，教材文件照常落盘。"""
    c, S, started = client
    _, pdf = _samples(tmp_path)
    course = c.post("/api/courses", json={"name": "book-only"}).json()
    with open(pdf, "rb") as f2:
        r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第3章"},
                   files={"pdf_file": ("tb.pdf", f2)})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert started == [job_id]
    db = S()
    job = db.get(IngestJob, job_id)
    assert job.pdf_path.endswith(".pdf") and job.pptx_path == ""
    assert Path(job.pdf_path).is_file()
    db.close()


def test_ingest_rejects_wrong_ext(client):
    c, _, _ = client
    course = c.post("/api/courses", json={"name": "t3"}).json()
    r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "x"},
               files={"pptx_file": ("a.docx", b"x"), "pdf_file": ("b.pdf", b"x")})
    assert r.status_code == 400 and ".pptx / .pdf / .ppt" in r.json()["detail"]
    r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "x"},
               files={"pptx_file": ("a.pptx", b"x"), "pdf_file": ("b.pdf", b"x"),
                      "focus_files": ("截图.png", b"x", "image/png")})
    assert r.status_code == 400 and "PDF/Word/TXT/MD" in r.json()["detail"]


# ---------- 课件格式：.pptx / .pdf / .ppt（P6 · 6.1a / 6.1b） ----------

def _deck_pdf(path, scanned=False):
    """两页的 PDF 课件（大字标题 + 正文）；scanned=True 时整页是一张图、没有文字层。"""
    import io

    import fitz
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (960, 540), "white")
    ImageDraw.Draw(img).rectangle((100, 100, 500, 400), outline="black", width=6)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    doc = fitz.open()
    for title in ("3.1 UDP", "3.2 TCP"):
        page = doc.new_page(width=960, height=540)
        if scanned:
            page.insert_image(page.rect, stream=buf.getvalue())
            continue
        page.insert_text((60, 96), title, fontsize=36, fontname="china-s")
        page.insert_text((60, 160), "面向连接的可靠传输", fontsize=20, fontname="china-s")
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    doc.close()
    return path


def _upload(client, name, courseware, textbook):
    """建课程并上传课件 + 教材，返回 (course_id, response)。"""
    from scripts.make_samples import make_pdf

    textbook.parent.mkdir(parents=True, exist_ok=True)
    make_pdf(str(textbook))
    course = client.post("/api/courses", json={"name": name}).json()
    with open(courseware[1], "rb") as f1, open(textbook, "rb") as f2:
        r = client.post(
            f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第3章"},
            files={"pptx_file": (courseware[0], f1), "pdf_file": (textbook.name, f2)},
        )
    return course["id"], r


def test_ingest_accepts_pdf_courseware_without_overwriting_textbook(client, tmp_path):
    """课件与教材都是 PDF 且同名：两个文件都要原样保留，课件路径以 .pdf 入库。"""
    c, S, started = client
    deck = _deck_pdf(tmp_path / "deck" / "第3章.pdf")
    textbook = tmp_path / "tb" / "第3章.pdf"  # 与课件同名：以前同名上传会互相覆盖
    _, r = _upload(c, "pdf-deck", ("第3章.pdf", deck), textbook)
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert started == [job_id]
    db = S()
    job = db.get(IngestJob, job_id)
    assert job.pptx_path.lower().endswith(".pdf") and job.pdf_path != job.pptx_path
    assert Path(job.pptx_path).read_bytes() == deck.read_bytes()   # 课件没有被同名的教材覆盖
    assert Path(job.pdf_path).stat().st_size == textbook.stat().st_size
    db.close()


def test_ingest_rejects_scanned_pdf_courseware_at_upload(client, tmp_path):
    """没有文字层的 PDF 课件在上传这一步就报错，不等到建库任务里才失败。"""
    c, _, started = client
    deck = _deck_pdf(tmp_path / "scan.pdf", scanned=True)
    _, r = _upload(c, "pdf-scan", ("scan.pdf", deck), tmp_path / "tb.pdf")
    assert r.status_code == 400 and "没有文字层" in r.json()["detail"]
    assert started == []


def test_ingest_converts_legacy_ppt(client, tmp_path, monkeypatch):
    """老格式 .ppt：入库时转成 .pptx，任务记录的是转换后的路径（转换引擎用替身，单测不碰 Office）。"""
    from app.pipeline import renderer
    from scripts.make_samples import make_pptx

    def fake_convert(src, dst):
        make_pptx(dst)
        return dst

    monkeypatch.setattr(renderer, "convert_ppt_to_pptx", fake_convert)
    c, S, started = client
    legacy = tmp_path / "old.ppt"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0 legacy")
    _, r = _upload(c, "ppt-legacy", ("old.ppt", legacy), tmp_path / "tb.pdf")
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert started == [job_id]
    db = S()
    job = db.get(IngestJob, job_id)
    assert job.pptx_path.lower().endswith(".pptx") and Path(job.pptx_path).is_file()
    assert legacy.is_file()   # 原文件保留
    db.close()


def test_ingest_reports_ppt_conversion_failure(client, tmp_path, monkeypatch):
    from app.pipeline import renderer

    def boom(src, dst):
        raise RuntimeError("无法把 .ppt 转换成 .pptx：本机没有可用的 PowerPoint / WPS / LibreOffice。请先另存为 .pptx 再上传")

    monkeypatch.setattr(renderer, "convert_ppt_to_pptx", boom)
    c, _, started = client
    legacy = tmp_path / "old.ppt"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0 legacy")
    _, r = _upload(c, "ppt-fail", ("old.ppt", legacy), tmp_path / "tb.pdf")
    assert r.status_code == 400 and "另存为 .pptx" in r.json()["detail"]
    assert started == []


def test_ingest_accepts_optional_audio_and_focus(client, tmp_path):
    """可选增强（P4）：课堂录音/转写 + 多份期末重点真题，无则平滑跳过。"""
    c, S, started = client
    pptx, pdf = _samples(tmp_path)
    course = c.post("/api/courses", json={"name": "t4"}).json()
    srt = "1\n00:00:01,000 --> 00:00:03,500\n那为什么不能两次握手？这个必考。\n".encode("utf-8")
    with open(pptx, "rb") as f1, open(pdf, "rb") as f2:
        r = c.post(
            f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第3章"},
            files=[
                ("pptx_file", ("ch3.pptx", f1)), ("pdf_file", ("tb.pdf", f2)),
                ("audio_file", ("lecture.srt", srt, "application/x-subrip")),
                ("focus_files", ("期末重点.txt", "三次握手 必考".encode("utf-8"), "text/plain")),
                ("focus_files", ("往年真题.pdf", b"%PDF-1.4", "application/pdf")),
            ],
        )
    assert r.status_code == 200, r.text
    db = S()
    job = db.get(IngestJob, r.json()["job_id"])
    assert job.audio_path.endswith("lecture.srt") and len(job.focus_paths) == 2
    db.close()
    assert len(started) == 1
