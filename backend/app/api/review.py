"""S6 敏感内容确认队列 API（P3，PLAN §4.4 第5层 / GUI §九）。

处理动作回写知识节点（与审计变更一致，绝不静默丢弃）：
- caption 手动补图注 → 图注写入该页 figure/point 节点
- text_fallback 采用文本降级 → 移除相关节点待确认标记
- ignore 忽略 → 仅关单，不动节点
"""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.entities import Course, KnowledgeNode, SensitiveSlide

router = APIRouter(prefix="/api", tags=["review"])


def _out(s: SensitiveSlide) -> dict:
    return {
        "id": s.id,
        "course_id": s.course_id,
        "page": s.page,
        "reason": s.reason,
        "route_trace": s.route_trace or [],
        "extracted_text": s.extracted_text,
        "has_thumb": bool(s.thumb_path),
        "thumb_url": f"/api/courses/{s.course_id}/review/{s.id}/thumb" if s.thumb_path else "",
        "status": s.status,
        "resolution": s.resolution,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


@router.get("/courses/{course_id}/review")
def list_review(course_id: str, db: Session = Depends(get_db)):
    rows = db.execute(
        select(SensitiveSlide)
        .where(SensitiveSlide.course_id == course_id)
        .order_by(SensitiveSlide.id.desc())
    ).scalars().all()
    return [_out(r) for r in rows]


@router.get("/review/pending-count")
def pending_count(db: Session = Depends(get_db)):
    """顶栏 🔔：全部课程待人工确认数。"""
    n = len(db.execute(select(SensitiveSlide).where(SensitiveSlide.status == "pending")).scalars().all())
    return {"count": n}


@router.get("/courses/{course_id}/review/{slide_id}/thumb")
def review_thumb(course_id: str, slide_id: int, db: Session = Depends(get_db)):
    """脱敏缩略图（仅本机显示，已打码/剥元数据）。"""
    row = db.get(SensitiveSlide, slide_id)
    if not row or not row.thumb_path or not Path(row.thumb_path).is_file():
        raise HTTPException(404, "缩略图不存在")
    return FileResponse(row.thumb_path, media_type="image/png")


class ResolveBody(BaseModel):
    action: str            # caption | text_fallback | ignore
    caption: str = ""


@router.post("/review/{slide_id}/resolve")
def resolve(slide_id: int, body: ResolveBody, db: Session = Depends(get_db)):
    row = db.get(SensitiveSlide, slide_id)
    if not row:
        raise HTTPException(404, "条目不存在")
    if row.status == "resolved":
        raise HTTPException(400, "已处理")

    touched = 0
    if body.action == "caption":
        if not body.caption.strip():
            raise HTTPException(400, "图注不能为空")
        touched = _apply_caption(db, row, body.caption.strip())
        row.resolution = f"手动补图注：{body.caption.strip()[:100]}"
    elif body.action == "text_fallback":
        touched = _clear_pending(db, row)
        row.resolution = "采用文本降级（保留文本轨内容）"
    elif body.action == "ignore":
        row.resolution = "忽略"
    else:
        raise HTTPException(400, "未知动作")

    row.status = "resolved"
    db.commit()
    return {"ok": True, "touched_nodes": touched}


def _page_nodes(db: Session, course_id: str, page: int) -> list[KnowledgeNode]:
    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    return [n for n in nodes if any(
        s.get("type") == "ppt" and s.get("ppt_page") == page for s in (n.sources or [])
    )]


def _apply_caption(db: Session, row: SensitiveSlide, caption: str) -> int:
    """图注写入该页 figure 节点（无 figure 则写首个节点）。"""
    nodes = _page_nodes(db, row.course_id, row.page)
    if not nodes:
        return 0
    target = next((n for n in nodes if n.kind == "figure"), nodes[0])
    target.content = f"{target.content}\n图注：{caption}".strip()[:600]
    target.pending_review = False
    db.add(target)
    return 1


def _clear_pending(db: Session, row: SensitiveSlide) -> int:
    nodes = _page_nodes(db, row.course_id, row.page)
    cleared = 0
    for n in nodes:
        if n.pending_review:
            n.pending_review = False
            db.add(n)
            cleared += 1
    return cleared
