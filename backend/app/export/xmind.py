"""XMindBuilder（PLAN 难题4）：原生 `.xmind` = ZIP 容器。

结构：content.json（导图树）+ manifest.json + metadata.json。
版式：顺时针放射（STRUCTURE）——与用户手做的导图一致：一级分支绕中心展开，往下逐层细化。
单章课程以章为根（与手做导图一样从「第 N 章 …」开始），课程名放在画布标题上；多章课程以课程名为根。
掌握度烘焙为 task-* marker + emoji label 快照（单向，以 Web 数据库为权威源）：
- 🟢 已掌握 → task-done；🟡 待巩固 → task-half；🔴 薄弱 → task-oct；⚪ 未学 → 无 marker
- 考点 priority=1 → priority-1 marker
注释仅来源（红线3）：notes.plain.content = 「来源：PPT P18 | 教材第3章 P214-216」。
"""
import io
import json
import uuid
import zipfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import Course, KnowledgeNode
from app.schemas.pipeline import SourceRef, render_sources

STRUCTURE = "org.xmind.ui.map.clockwise"   # 与 XMind 里的「顺时针」结构相同

MASTERY_MARKERS = {
    "mastered": "task-done",
    "reviewing": "task-half",
    "weak": "task-oct",
    "unseen": None,
}
MASTERY_LABELS = {
    "mastered": "🟢 已掌握",
    "reviewing": "🟡 待巩固",
    "weak": "🔴 薄弱",
    "unseen": None,
}


def _uid() -> str:
    return uuid.uuid4().hex


def _notes(node: KnowledgeNode) -> dict | None:
    if not node.sources:
        return None
    try:
        refs = [SourceRef.model_validate(s) for s in node.sources]
        content = render_sources(refs)
    except Exception:  # noqa: BLE001 来源异常不阻断导出
        return None
    return {"plain": {"content": content}}


def _topic(db: Session, node: KnowledgeNode, include_pending: bool, resources: dict, data_dir: Path,
           clean: bool = False) -> dict | None:
    """clean=True 是纯净版：不带掌握度标记、标签和来源备注——与用户手做的导图同一个样子
    （手做导图里备注≈0、没有图标/标签）。页码溯源仍在 Web 数据库里，导出纯净版不丢任何东西。"""
    if node.pending_review and not include_pending:
        return None
    mastery = node.mastery.state if node.mastery else "unseen"

    markers = []
    if not clean:
        if mid := MASTERY_MARKERS.get(mastery):
            markers.append({"markerId": mid})
        if node.priority == 1:
            markers.append({"markerId": "priority-1"})

    labels = []
    if not clean:
        if lab := MASTERY_LABELS.get(mastery):
            labels.append(lab)
        labels.extend(l for l in (node.labels or []) if l not in labels)  # 高频考点 / 真题出现 / 课堂强调
        if node.pending_review:
            labels.append("⚠ 待人工确认")

    children = db.execute(
        select(KnowledgeNode)
        .where(KnowledgeNode.parent_id == node.id)
        .order_by(KnowledgeNode.order_idx)
    ).scalars().all()
    attached = [t for c in children if (t := _topic(db, c, include_pending, resources, data_dir, clean))]

    topic = {
        "id": _uid(),
        "class": "topic",
        "title": node.title,
        "structureClass": STRUCTURE,
    }
    if attached:
        topic["children"] = {"attached": attached}
    if markers:
        topic["markers"] = markers
    if labels:
        topic["labels"] = labels
    if not clean and (notes := _notes(node)):
        topic["notes"] = notes
    # 原图嵌入（红线2）：resources/ppt_p05_fig1.png → xap:resources/ppt_p05_fig1.png。
    # 文件不在磁盘上就不引用：manifest 里列了、包里却没有，XMind 打开时找不到这个资源
    src = (node.image or {}).get("src")
    if src and (data_dir / src).is_file():
        resources[src] = True
        topic["image"] = {"src": f"xap:{src}", **fit_image_size(
            node.image.get("width"), node.image.get("height")
        )}
    return topic


IMAGE_MAX_BOX = 450   # 导图里嵌入图的最大边长（px）


def fit_image_size(width, height) -> dict:
    """嵌入图在导图里的显示尺寸：等比缩到 IMAGE_MAX_BOX 见方以内（只缩不放，宽高比不变）。

    嵌入图直提保留原始尺寸，课件里的流程图普遍比 450px 宽；原先只把宽截到 450、高照抄原值，
    一张 1440×900 的图导出后会被压成 450×900。
    """
    w, h = int(width or 0), int(height or 0)
    if w <= 0 or h <= 0:
        return {"width": 300, "height": 200}
    scale = min(1.0, IMAGE_MAX_BOX / w, IMAGE_MAX_BOX / h)
    return {"width": max(1, round(w * scale)), "height": max(1, round(h * scale))}


def _course_roots(db: Session, course: Course) -> list[KnowledgeNode]:
    return db.execute(
        select(KnowledgeNode)
        .where(KnowledgeNode.course_id == course.id, KnowledgeNode.parent_id.is_(None))
        .order_by(KnowledgeNode.order_idx)
    ).scalars().all()


def _sheet(db: Session, course: Course, include_pending: bool, resources: dict, data_dir: Path,
           clean: bool = False) -> dict:
    """一张画布的 content.json 条目。"""
    roots = _course_roots(db, course)
    topics = [t for r in roots if (t := _topic(db, r, include_pending, resources, data_dir, clean))]
    single_chapter = topics[0] if len(topics) == 1 and roots[0].kind == "chapter" else None
    if single_chapter is not None:
        # 只有一章：章就是中心主题（与手做导图一样从「第 N 章 …」开始），课程名放到画布标题上
        root_topic, sheet_title = single_chapter, course.name
    else:
        root_topic = {
            "id": _uid(),
            "class": "topic",
            "title": f"{course.name} · {course.chapter}" if course.chapter else course.name,
            "structureClass": STRUCTURE,
        }
        if topics:
            root_topic["children"] = {"attached": topics}
        sheet_title = course.chapter or course.name
    return {
        "id": _uid(),
        "class": "sheet",
        "title": sheet_title,
        "rootTopic": root_topic,
    }


def build_xmind(db: Session, course: Course, include_pending: bool = True, clean: bool = False) -> bytes:
    """打包当前知识树 + 掌握度快照为 .xmind 字节流（含嵌入图 resources/）。

    clean=True：纯净版——不带来源备注、掌握度标记和标签，并排除待确认节点（纯净版没有标注它们的手段）。
    包里的 resources/ 条目、manifest 的 file-entries 和 content.json 里的 xap: 引用一一对应。
    """
    if clean:
        include_pending = False
    data_dir = Path(course.data_dir)
    resources: dict[str, bool] = {}
    content = [_sheet(db, course, include_pending, resources, data_dir, clean)]
    metadata = {
        "creator": {"name": "知脉 CourseGraph", "version": "0.1.0"},
        "dataStructureVersion": "2",
    }
    manifest = {
        "file-entries": {
            "content.json": {},
            "metadata.json": {},
            **{name: {} for name in resources},
        }
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.json", json.dumps(content, ensure_ascii=False, indent=1))
        zf.writestr("metadata.json", json.dumps(metadata, ensure_ascii=False))
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for rel in resources:  # 嵌入原图入包
            zf.write(data_dir / rel, rel)
    return buf.getvalue()


def export_summary(db: Session, course: Course) -> dict:
    """导出前校验摘要（GUI §5.4）：按知识点（point）层统计，避免子节点虚高。

    子节点待确认的知识点也算待确认：「排除待确认节点」导出时它会被挖掉一块，
    摘要却显示 0 就是在骗人（样板课实测：33 个知识点全过，但有一个分步拆解子节点带标记）。
    """
    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course.id)
    ).scalars().all()
    by_parent: dict[str | None, list[KnowledgeNode]] = {}
    for n in nodes:
        by_parent.setdefault(n.parent_id, []).append(n)

    def tainted(n: KnowledgeNode) -> bool:
        return n.pending_review or any(tainted(c) for c in by_parent.get(n.id, []))

    points = [n for n in nodes if n.kind == "point"]
    pending = [n for n in points if tainted(n)]
    return {
        "total": len(points),
        "passed": len(points) - len(pending),
        "pending": len(pending),
    }
