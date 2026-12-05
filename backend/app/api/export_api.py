"""导出 API：.xmind（校验摘要 + 下载）+ .md / .opml。"""
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.export.markdown_opml import build_markdown, build_opml
from app.export.xmind import build_xmind, export_summary
from app.models.entities import Course

router = APIRouter(prefix="/api/courses/{course_id}/export", tags=["export"])


def _course_or_404(course_id: str, db: Session) -> Course:
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    return course


@router.get("/summary")
def summary(course_id: str, db: Session = Depends(get_db)):
    return export_summary(db, _course_or_404(course_id, db))


@router.get("/xmind")
def xmind(course_id: str, include_pending: bool = True, clean: bool = False, db: Session = Depends(get_db)):
    """clean=true 下载纯净版：不带来源备注和掌握度标记，排除待确认节点。"""
    course = _course_or_404(course_id, db)
    data = build_xmind(db, course, include_pending, clean=clean)
    filename = quote(f"{course.name}-{course.chapter or '知识地图'}{'-纯净版' if clean else ''}.xmind")
    return Response(
        content=data,
        media_type="application/vnd.xmind.workbook",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.get("/markdown")
def markdown(course_id: str, db: Session = Depends(get_db)):
    course = _course_or_404(course_id, db)
    filename = quote(f"{course.name}-大纲.md")
    return Response(
        content=build_markdown(db, course),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.get("/opml")
def opml(course_id: str, db: Session = Depends(get_db)):
    course = _course_or_404(course_id, db)
    filename = quote(f"{course.name}-大纲.opml")
    return Response(
        content=build_opml(db, course),
        media_type="text/x-opml+xml; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
