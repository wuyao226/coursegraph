"""附带导出：Markdown 大纲与 OPML（兼容更多导图软件）。"""
from xml.sax.saxutils import escape, quoteattr

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Course, KnowledgeNode
from app.schemas.pipeline import SourceRef, render_sources


def _children(db: Session, parent_id: str) -> list[KnowledgeNode]:
    return list(
        db.execute(
            select(KnowledgeNode)
            .where(KnowledgeNode.parent_id == parent_id)
            .order_by(KnowledgeNode.order_idx)
        ).scalars()
    )


def _source_line(node: KnowledgeNode) -> str:
    if not node.sources:
        return ""
    try:
        return render_sources([SourceRef.model_validate(s) for s in node.sources])
    except Exception:  # noqa: BLE001
        return ""


def _badge(state: str | None) -> str:
    return {"mastered": "🟢", "reviewing": "🟡", "weak": "🔴"}.get(state or "", "⚪")


def build_markdown(db: Session, course: Course) -> str:
    """Markdown 大纲：标题 + 教材口径的解释（content）+ 纯来源。

    .xmind 的注释按设计只放溯源（红线3）；教材原文的解释放在这个 Markdown 里，
    当作可打印的复习稿用（「导图看结构，Markdown 看解释」）。
    """
    lines: list[str] = [f"# {course.name}" + (f" · {course.chapter}" if course.chapter else "")]

    def body(node: KnowledgeNode, depth: int) -> None:
        if node.content and node.content.strip():
            for para in node.content.strip().splitlines():
                if para.strip():
                    lines.append("  " * (depth + 1) + para.strip())
        if src := _source_line(node):
            lines.append("  " * (depth + 1) + f"> {src}")

    def walk(parent_id, depth: int) -> None:
        for n in _children(db, parent_id):
            mark = "  " * depth + "- "
            title = n.title
            state = n.mastery.state if n.mastery and n.kind == "point" else None
            if n.kind == "point":
                title = f"{_badge(state)} {title}"
            if n.priority == 1:
                title += " 🏷高频考点"
            lines.append(mark + title)
            body(n, depth)
            walk(n.id, depth + 1)

    roots = db.execute(
        select(KnowledgeNode)
        .where(KnowledgeNode.course_id == course.id, KnowledgeNode.parent_id.is_(None))
        .order_by(KnowledgeNode.order_idx)
    ).scalars().all()
    for r in roots:
        state = None
        title = r.title
        if r.kind == "point":
            title = f"{_badge(r.mastery.state if r.mastery else None)} {title}"
        lines.append(f"\n## {title}")
        body(r, 0)
        walk(r.id, 1)
    return "\n".join(lines) + "\n"


def build_opml(db: Session, course: Course) -> str:
    def walk(parent_id: str) -> str:
        parts = []
        for n in _children(db, parent_id):
            attrs = f"text={quoteattr(n.title)}"
            if src := _source_line(n):
                attrs += f" _note={quoteattr(src)}"
            kids = walk(n.id)
            parts.append(f"<outline {attrs}>{kids}</outline>" if kids else f"<outline {attrs}/>")
        return "".join(parts)

    title = f"{course.name} · {course.chapter}" if course.chapter else course.name
    roots = db.execute(
        select(KnowledgeNode)
        .where(KnowledgeNode.course_id == course.id, KnowledgeNode.parent_id.is_(None))
        .order_by(KnowledgeNode.order_idx)
    ).scalars().all()
    body = "".join(walk(r.id) for r in roots)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<opml version="2.0"><head><title>{escape(title)}</title></head>'
        f"<body>{body}</body></opml>"
    )
