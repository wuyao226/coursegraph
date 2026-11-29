"""S3 学习工作台 API：大纲树 / 节点详情 / 费曼抽查（出题·判分·提示）。"""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.entities import Course, KnowledgeNode, QuizMessage, QuizSession
from app.schemas.pipeline import render_sources, SourceRef
from app.services import tutor

router = APIRouter(prefix="/api", tags=["study"])


def node_out(db: Session, node: KnowledgeNode, with_children: bool = True) -> dict:
    children = db.execute(
        select(KnowledgeNode)
        .where(KnowledgeNode.parent_id == node.id)
        .order_by(KnowledgeNode.order_idx)
    ).scalars().all()
    out = {
        "id": node.id,
        "parent_id": node.parent_id,
        "title": node.title,
        "kind": node.kind,
        "content": node.content,
        "order_idx": node.order_idx,
        "priority": node.priority,
        "labels": node.labels or [],
        "exam_hints": node.exam_hints or [],
        "pending_review": node.pending_review,
        "audited": node.audited,
        "gate_errors": node.gate_errors or [],
        "image": node.image,
        "mastery": node.mastery.state if node.mastery else ("unseen" if node.kind == "point" else None),
        "streak": node.mastery.streak if node.mastery else 0,
        "sources_rendered": _render(node),
        "sources": node.sources or [],
        "child_count": len(children),
    }
    if with_children:
        out["children"] = [node_out(db, c) for c in children]
    return out


def _render(node: KnowledgeNode) -> str:
    if not node.sources:
        return ""
    try:
        return render_sources([SourceRef.model_validate(s) for s in node.sources])
    except Exception:  # noqa: BLE001
        return ""


@router.get("/courses/{course_id}/outline")
def get_outline(course_id: str, db: Session = Depends(get_db)):
    """大纲树（章→节→知识点），带掌握度/考点/标签/待确认标记。查询前惰性遗忘衰减。"""
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    from app.services.mastery import apply_decay_for_course

    apply_decay_for_course(db, course_id)
    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    by_parent: dict[str | None, list[KnowledgeNode]] = {}
    for n in sorted(nodes, key=lambda x: x.order_idx):
        by_parent.setdefault(n.parent_id, []).append(n)

    def build(parent_id) -> list[dict]:
        return [
            {
                "id": n.id,
                "title": n.title,
                "kind": n.kind,
                "priority": n.priority,
                "labels": n.labels or [],
                "pending_review": n.pending_review,
                "mastery": n.mastery.state if n.mastery else ("unseen" if n.kind == "point" else None),
                "children": build(n.id),
            }
            for n in by_parent.get(parent_id, [])
        ]

    return {"course_id": course_id, "chapter": course.chapter, "nodes": build(None)}


@router.post("/nodes/{node_id}/priority")
def set_priority(node_id: str, body: dict, db: Session = Depends(get_db)):
    """标为重点 / 取消重点（GUI §5.3 底部行动）。"""
    node = db.get(KnowledgeNode, node_id)
    if not node:
        raise HTTPException(404, "节点不存在")
    priority = 1 if body.get("priority") == 1 else 0
    node.priority = priority
    labels = set(node.labels or [])
    if priority == 1:
        labels.add("高频考点")
    else:
        labels.discard("高频考点")
    node.labels = sorted(labels)
    db.commit()
    return {"ok": True, "priority": node.priority}


@router.get("/courses/{course_id}/textbook/pages")
def textbook_pages(course_id: str, pages: str, db: Session = Depends(get_db)):
    """教材原文查看（S3 详情卡「查看教材原文」）：pages=214-216 或 214,216。"""
    course = db.get(Course, course_id)
    if not course or not course.data_dir:
        raise HTTPException(404, "课程不存在")
    from app.pipeline.textbook import load_cached_pages, _page_file

    nums: list[int] = []
    for part in pages.replace(",", "-").split("-"):
        part = part.strip()
        if part.isdigit():
            nums.append(int(part))
    nums = sorted(set(nums))[:12]
    if not nums:
        raise HTTPException(400, "页码格式：214-216 或 214,216")
    out = []
    for p in nums:
        f = _page_file(course.data_dir, p)
        text = ""
        if f.exists():
            body = f.read_text(encoding="utf-8", errors="ignore")
            text = body.split(f"--- [PAGE {p}] ---", 1)[-1].strip()
        out.append({"page": p, "text": text[:4000]})
    return {"pages": out}


@router.get("/nodes/{node_id}")
def get_node(node_id: str, db: Session = Depends(get_db)):
    node = db.get(KnowledgeNode, node_id)
    if not node:
        raise HTTPException(404, "节点不存在")
    return node_out(db, node)


@router.get("/courses/{course_id}/resources/{name}")
def get_resource(course_id: str, name: str, db: Session = Depends(get_db)):
    """figure 节点嵌入图服务（仅本课程 data_dir 内，防路径穿越）。"""
    from fastapi.responses import FileResponse

    course = db.get(Course, course_id)
    if not course or not course.data_dir:
        raise HTTPException(404, "课程不存在")
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(400, "非法文件名")
    f = Path(course.data_dir) / "resources" / name
    if not f.is_file():
        raise HTTPException(404, "资源不存在")
    media = "image/png" if name.lower().endswith(".png") else "image/jpeg"
    return FileResponse(f, media_type=media)


@router.get("/courses/{course_id}/audit-logs")
def audit_logs(course_id: str, db: Session = Depends(get_db)):
    """审计变更日志（GUI §11.3：前后对比 + 理由 + 证据页码），按时间倒序。"""
    from app.models.entities import AuditChangeLog, IngestJob

    job_ids = [
        j.id for j in db.execute(select(IngestJob).where(IngestJob.course_id == course_id)).scalars()
    ]
    if not job_ids:
        return []
    logs = db.query(AuditChangeLog).filter(AuditChangeLog.job_id.in_(job_ids)).all()
    logs.sort(key=lambda x: x.id, reverse=True)
    return [
        {
            "id": lg.id,
            "action": lg.action,
            "node_title": lg.node_title,
            "before_title": lg.before_title,
            "before_content": lg.before_content,
            "after_title": lg.after_title,
            "after_content": lg.after_content,
            "reason": lg.reason,
            "evidence_pages": lg.evidence_pages,
            "created_at": lg.created_at.isoformat() if lg.created_at else None,
        }
        for lg in logs
    ]


class AnswerBody(BaseModel):
    text: str


@router.post("/nodes/{node_id}/quiz/start")
async def quiz_start(node_id: str, db: Session = Depends(get_db)):
    node = db.get(KnowledgeNode, node_id)
    if not node:
        raise HTTPException(404, "节点不存在")
    if node.kind not in ("point", "definition", "extension", "steps"):
        raise HTTPException(400, "仅知识点节点支持抽查")
    course = db.get(Course, node.course_id)
    session = await tutor.start_quiz(db, node, course)
    return {
        "session_id": session.id,
        "question": db.execute(
            select(QuizMessage)
            .where(QuizMessage.session_id == session.id)
            .order_by(QuizMessage.id.desc())
        ).scalars().first().content,
        "history": [],
    }


@router.post("/quiz/{session_id}/answer")
async def quiz_answer(session_id: str, body: AnswerBody, db: Session = Depends(get_db)):
    session = db.get(QuizSession, session_id)
    if not session or session.status != "active":
        raise HTTPException(404, "会话不存在或已关闭")
    if not body.text.strip():
        raise HTTPException(400, "回答不能为空")
    node = db.get(KnowledgeNode, session.node_id)
    course = db.get(Course, node.course_id)
    result = await tutor.judge_answer(db, course, node, session, body.text.strip())
    result["history"] = quiz_history(db, session)
    return result


@router.post("/quiz/{session_id}/hint")
async def quiz_hint(session_id: str, db: Session = Depends(get_db)):
    session = db.get(QuizSession, session_id)
    if not session:
        raise HTTPException(404, "会话不存在")
    node = db.get(KnowledgeNode, session.node_id)
    course = db.get(Course, node.course_id)
    return await tutor.get_hint(db, course, node, session)


@router.get("/quiz/{session_id}/history")
def quiz_history_api(session_id: str, db: Session = Depends(get_db)):
    session = db.get(QuizSession, session_id)
    if not session:
        raise HTTPException(404, "会话不存在")
    return quiz_history(db, session)


def quiz_history(db: Session, session: QuizSession) -> list[dict]:
    msgs = db.execute(
        select(QuizMessage).where(QuizMessage.session_id == session.id).order_by(QuizMessage.id)
    ).scalars().all()
    return [
        {"role": m.role, "content": m.content, "result": m.result}
        for m in msgs
        if m.role != "judge" or m.result  # 判分卡由前端即时展示，历史里保留
    ]
