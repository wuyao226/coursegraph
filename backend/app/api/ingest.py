"""S2 建库 API：上传（课件/教材至少一项）→ 后台流水线 → SSE 进度流。

两种资料不是都必须：只有课件时按课件节合成（溯源只用 PPT）；只有教材时按教材目录分节合成
（溯源只用教材页）。两者都有才是原来的「课件骨架 + 教材血肉」。"""
import asyncio
import json
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from sse_starlette.sse import EventSourceResponse

from app.core.database import get_db
from app.models.entities import Course, IngestEvent, IngestJob
from app.pipeline.runner import STAGES, start_pipeline

router = APIRouter(prefix="/api", tags=["ingest"])

# 课件：PLAN §2.2 的「.pptx / .pdf」，外加老格式 .ppt（入库时转换成 .pptx，P6 · 6.1b）
_ALLOWED_PPT = {".pptx", ".pdf", ".ppt"}
_ALLOWED_PDF = {".pdf"}
_ALLOWED_AUDIO = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".wma", ".mp4", ".mkv", ".amr",
                  ".txt", ".srt", ".vtt", ".json"}
_ALLOWED_FOCUS = {".pdf", ".docx", ".txt", ".md"}


class IngestStart(BaseModel):
    chapter_name: str


def _store(updir: str, upload: UploadFile) -> str:
    """文件落盘。文件名前加一段随机前缀：课件与教材现在都可能是 .pdf，
    同名时后者会盖掉前者；不同任务之间也不该互相覆盖。"""
    path = f"{updir}/{uuid.uuid4().hex[:8]}_{_safe_name(upload.filename)}"
    with open(path, "wb") as f:
        shutil.copyfileobj(upload.file, f)
    return path


async def _prepare_courseware(path: str) -> str:
    """课件入库前的整理：.ppt → .pptx；.pdf 课件先确认有文字层。

    问题在上传这一步就报给用户，而不是等建库任务跑起来才失败。
    """
    from app.pipeline import pdf_track, renderer

    if path.lower().endswith(".ppt"):
        try:
            return await asyncio.to_thread(renderer.convert_ppt_to_pptx, path, path[:-4] + ".pptx")
        except RuntimeError as e:
            raise HTTPException(400, str(e)) from e
    if path.lower().endswith(".pdf"):
        try:
            await asyncio.to_thread(pdf_track.extract_pdf_slides, path)
        except pdf_track.PdfTrackError as e:
            raise HTTPException(400, str(e)) from e
    return path


@router.post("/courses/{course_id}/ingest")
async def start_ingest(
    course_id: str,
    chapter_name: str = Form(...),
    pptx_file: UploadFile = None,
    pdf_file: UploadFile = None,
    audio_file: UploadFile = None,
    focus_files: list[UploadFile] | None = None,
    db: Session = Depends(get_db),
):
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    has_deck = bool(pptx_file and pptx_file.filename)
    has_book = bool(pdf_file and pdf_file.filename)
    if not has_deck and not has_book:
        raise HTTPException(400, "至少上传教学课件或课程教材（PDF）之一；两者都有时效果最好")
    if has_deck and not _has_ext(pptx_file.filename, _ALLOWED_PPT):
        raise HTTPException(400, "课件仅支持 .pptx / .pdf / .ppt（一章一个文件）")
    if has_book and not _has_ext(pdf_file.filename, _ALLOWED_PDF):
        raise HTTPException(400, "教材仅支持 .pdf")

    updir = f"{course.data_dir}/uploads"
    # 单源模式下缺的那一路留空：runner 据此决定跳过教材入库/目录或跳过课件渲染
    pptx_path = ""
    if has_deck:
        pptx_path = await asyncio.to_thread(_store, updir, pptx_file)  # 语义是「课件路径」
        pptx_path = await _prepare_courseware(pptx_path)
    pdf_path = await asyncio.to_thread(_store, updir, pdf_file) if has_book else ""

    # 可选增强（P4）：课堂录音 / 期末重点·真题 —— 无则平滑跳过
    audio_path = ""
    if audio_file and audio_file.filename:
        if not _has_ext(audio_file.filename, _ALLOWED_AUDIO):
            raise HTTPException(400, "录音支持 mp3/m4a/wav 等音频或 txt/srt/vtt/json 转写文件")
        audio_path = f"{updir}/{_safe_name(audio_file.filename)}"
        with open(audio_path, "wb") as f:
            shutil.copyfileobj(audio_file.file, f)
    focus_paths: list[str] = []
    for ff in focus_files or []:
        if not ff or not ff.filename:
            continue
        if not _has_ext(ff.filename, _ALLOWED_FOCUS):
            raise HTTPException(400, f"期末重点/真题不支持 {ff.filename.rsplit('.', 1)[-1]}（支持 PDF/Word/TXT/MD）")
        p = f"{updir}/{_safe_name(ff.filename)}"
        with open(p, "wb") as f:
            shutil.copyfileobj(ff.file, f)
        focus_paths.append(p)

    job = IngestJob(
        course_id=course.id,
        chapter_name=chapter_name.strip() or "未命名章节",
        stages=[dict(s) for s in STAGES],
        pptx_path=pptx_path,
        pdf_path=pdf_path,
        audio_path=audio_path,
        focus_paths=focus_paths,
    )
    db.add(job)
    db.commit()

    start_pipeline(job.id)  # fire-and-forget：返回后台 Task
    return {"job_id": job.id, "status": job.status}


def _has_ext(name: str | None, exts: set[str]) -> bool:
    return bool(name) and "." + name.rsplit(".", 1)[-1].lower() in exts


def _safe_name(name: str) -> str:
    return "".join(c for c in name.replace("\\", "_").replace("/", "_") if c not in ':*?"<>|')[:120]


@router.get("/ingest/{job_id}")
def job_status(job_id: str, db: Session = Depends(get_db)):
    job = db.get(IngestJob, job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    return {
        "id": job.id,
        "course_id": job.course_id,
        "chapter_name": job.chapter_name,
        "status": job.status,
        "stages": job.stages,
        "total_pages": job.total_pages,
        "error": job.error,
    }


@router.get("/courses/{course_id}/ingest/current")
def current_job(course_id: str, db: Session = Depends(get_db)):
    """这门课最近一次建库任务（含已结束的）。

    建库页离开再回来时用它接上进度：job_id 原先只存在组件状态里，切页就丢了；
    任务本身还在后台跑，重新进来要能看到它，而不是回到「没传文件」的空表单。
    """
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    job = db.execute(
        select(IngestJob)
        .where(IngestJob.course_id == course_id)
        .order_by(IngestJob.created_at.desc(), IngestJob.id.desc())
    ).scalars().first()
    if job is None:
        return {"job": None}
    return {
        "job": {
            "id": job.id,
            "course_id": job.course_id,
            "chapter_name": job.chapter_name,
            "status": job.status,
            "stages": job.stages,
            "total_pages": job.total_pages,
            "error": job.error,
            "created_at": job.created_at.isoformat() if job.created_at else None,
        }
    }


@router.post("/ingest/{job_id}/cancel")
def cancel_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(IngestJob, job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    if job.status == "running":
        job.status = "cancelled"
        db.add(IngestEvent(job_id=job.id, type="log", data={"message": "已请求取消"}))
        db.commit()
    return {"ok": True, "status": job.status}


@router.get("/ingest/{job_id}/events")
async def job_events(job_id: str, last_id: int = 0, db: Session = Depends(get_db)):
    """SSE 进度流：轮询 IngestEvent 表按 id 增量推送（断线重连带 last_id 续传）。"""
    job = db.get(IngestJob, job_id)
    if not job:
        raise HTTPException(404, "任务不存在")

    async def gen():
        cursor = last_id
        idle = 0.0
        while True:
            events = db.execute(
                select(IngestEvent)
                .where(IngestEvent.job_id == job_id, IngestEvent.id > cursor)
                .order_by(IngestEvent.id)
            ).scalars().all()
            for ev in events:
                cursor = ev.id
                yield {
                    "id": str(ev.id),
                    "event": ev.type,
                    "data": json.dumps(ev.data, ensure_ascii=False),
                }
            done = db.get(IngestJob, job_id).status in ("done", "error", "cancelled")
            if done and not events:
                yield {"event": "end", "data": json.dumps({"status": db.get(IngestJob, job_id).status})}
                break
            idle = 0.0 if events else idle + 0.7
            await asyncio.sleep(0.7)

    return EventSourceResponse(gen())
