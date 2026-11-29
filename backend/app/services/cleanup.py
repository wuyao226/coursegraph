"""彻底删除一门课程：知识树、学情、抽查会话与历史、建库任务与事件、审计日志、敏感队列、磁盘数据目录。

课程删除接口与清理脚本共用。SQLite 默认不强制外键，ORM 级联只覆盖「节点 → 学情」，
其余关联数据必须显式清理，否则会在库里留下孤儿行。
"""
import shutil
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.entities import (
    AuditChangeLog,
    Course,
    IngestEvent,
    IngestJob,
    KnowledgeNode,
    MasteryHistory,
    MasteryState,
    QuizMessage,
    QuizSession,
    SensitiveSlide,
)

_CHUNK = 400  # SQLite IN 子句参数上限安全值


def _chunks(ids: list, size: int = _CHUNK):
    for i in range(0, len(ids), size):
        yield ids[i : i + size]


def delete_course(db: Session, course: Course, data_root: Path | None = None) -> None:
    """删除课程及其全部关联数据与磁盘目录（不 commit，由调用方决定）。"""
    cid = course.id
    node_ids = list(db.execute(
        select(KnowledgeNode.id).where(KnowledgeNode.course_id == cid)
    ).scalars())
    job_ids = list(db.execute(select(IngestJob.id).where(IngestJob.course_id == cid)).scalars())
    session_ids = [
        sid for ch in _chunks(node_ids)
        for sid in db.execute(select(QuizSession.id).where(QuizSession.node_id.in_(ch))).scalars()
    ]
    for ch in _chunks(session_ids):
        db.execute(delete(QuizMessage).where(QuizMessage.session_id.in_(ch)))
    for ch in _chunks(node_ids):
        db.execute(delete(QuizSession).where(QuizSession.node_id.in_(ch)))
        db.execute(delete(MasteryHistory).where(MasteryHistory.node_id.in_(ch)))
        db.execute(delete(MasteryState).where(MasteryState.node_id.in_(ch)))
    for ch in _chunks(node_ids):
        db.execute(delete(KnowledgeNode).where(KnowledgeNode.id.in_(ch)))
    for ch in _chunks(job_ids):
        db.execute(delete(IngestEvent).where(IngestEvent.job_id.in_(ch)))
        db.execute(delete(AuditChangeLog).where(AuditChangeLog.job_id.in_(ch)))
        db.execute(delete(IngestJob).where(IngestJob.id.in_(ch)))
    db.execute(delete(SensitiveSlide).where(SensitiveSlide.course_id == cid))
    db.delete(course)
    db.flush()

    data_dir = course.data_dir
    if data_dir:
        path = Path(data_dir)
        # 只清理位于数据根目录之内的课程目录，绝不碰路径上的其他位置
        if path.is_dir() and (data_root is None or path.resolve().is_relative_to(Path(data_root).resolve())):
            shutil.rmtree(path, ignore_errors=True)
