"""S1 课程工作台 API：列表 + 掌握度总览 + 新建/删除。"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, select
from sqlalchemy.orm import Session

from app.core.config import DATA_DIR
from app.core.database import get_db
from app.models.entities import Course, KnowledgeNode

router = APIRouter(prefix="/api/courses", tags=["courses"])


class CourseCreate(BaseModel):
    name: str
    chapter: str = ""
    is_medical: bool = False


def _mastery_stats(db: Session, course_id: str) -> dict:
    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    points = [n for n in nodes if n.kind == "point"]
    counts = {"mastered": 0, "reviewing": 0, "weak": 0, "unseen": 0}
    for n in points:
        state = n.mastery.state if n.mastery else "unseen"
        counts[state] += 1
    total = len(points) or 1
    percent = round((counts["mastered"] + 0.5 * counts["reviewing"]) / total * 100)
    return {"counts": counts, "percent": percent, "total_points": len(points)}


@router.post("")
def create_course(body: CourseCreate, db: Session = Depends(get_db)):
    from app.models.entities import _uid

    course = Course(
        id=_uid(),
        name=body.name.strip(),
        chapter=body.chapter.strip(),
        is_medical=body.is_medical,
    )
    course.data_dir = str(DATA_DIR / course.id)
    (DATA_DIR / course.id / "uploads").mkdir(parents=True, exist_ok=True)
    db.add(course)
    db.commit()
    return course_out(db, course)


@router.get("")
def list_courses(db: Session = Depends(get_db)):
    # 样板课排在最后：用户自己的课程优先
    courses = db.execute(
        select(Course).order_by(case((Course.bundle_key != "", 1), else_=0), Course.created_at.desc())
    ).scalars().all()
    return [course_out(db, c) for c in courses]


@router.get("/{course_id}")
def get_course(course_id: str, db: Session = Depends(get_db)):
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    return course_out(db, course)


@router.delete("/{course_id}")
def delete_course(course_id: str, db: Session = Depends(get_db)):
    """删除课程及其全部关联数据（知识树/学情/抽查记录/建库任务/审计日志/敏感队列/磁盘目录）。"""
    from app.services.cleanup import delete_course as _delete_course

    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    _delete_course(db, course, DATA_DIR)
    db.commit()
    return {"ok": True}


def course_out(db: Session, course: Course) -> dict:
    return {
        "id": course.id,
        "name": course.name,
        "chapter": course.chapter,
        "is_medical": course.is_medical,
        "is_sample": bool(course.bundle_key),   # 样板课：由 samples/bundles 导入
        "bundle_key": course.bundle_key,
        "created_at": course.created_at.isoformat() if course.created_at else None,
        "stats": _mastery_stats(db, course.id),
    }
