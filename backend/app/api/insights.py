"""S4 学情统计 + S5 考前急救清单 API（P5，GUI §七/§八）。

学情：总掌握度/连续天数/本周抽查、章节四色堆叠、薄弱 Top、按日曲线（MasteryHistory 聚合）。
急救清单：全部非绿节点（支持 state 筛选），带最近一次抽查的题目与错因；
导出：精简 .xmind（非绿子树 + 掌握度快照）与 PDF 手册（reportlab，中文需注册字体）。
"""
import io
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.entities import (
    Course,
    KnowledgeNode,
    MasteryHistory,
    MasteryState,
    QuizMessage,
    QuizSession,
)
from app.services.mastery import apply_decay_for_course
from app.schemas.pipeline import SourceRef, render_sources

router = APIRouter(prefix="/api/courses/{course_id}", tags=["insights"])


def _course_or_404(course_id: str, db: Session) -> Course:
    course = db.get(Course, course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    return course


def _mastery(n: KnowledgeNode) -> str:
    return n.mastery.state if n.mastery else "unseen"


def _aware(dt: datetime | None) -> datetime:
    """SQLite DateTime 返回 naive；统一按 UTC 补 tz 再比较。"""
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _render(node: KnowledgeNode) -> str:
    if not node.sources:
        return ""
    try:
        return render_sources([SourceRef.model_validate(s) for s in node.sources])
    except Exception:  # noqa: BLE001
        return ""


def _ancestor_lookup(nodes: list[KnowledgeNode]):
    """→ (node_by_id, nearest)：nearest(id, kind) 沿父链向上找最近的某一类祖先（节 / 章），找不到返回 None。

    知识点可以出现在节的任意深度（概念下面挂属性，属性下面还能再分），按节、按章归集时不能只看直接父节点。
    """
    node_by_id = {n.id: n for n in nodes}
    parent_of = {n.id: n.parent_id for n in nodes}

    def nearest(node_id: str, kind: str) -> KnowledgeNode | None:
        cur = parent_of.get(node_id)
        while cur is not None:
            if cur in node_by_id and node_by_id[cur].kind == kind:
                return node_by_id[cur]
            cur = parent_of.get(cur)
        return None

    return node_by_id, nearest


@router.get("/insights")
def get_insights(course_id: str, db: Session = Depends(get_db)):
    course = _course_or_404(course_id, db)
    apply_decay_for_course(db, course_id)

    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    points = [n for n in nodes if n.kind == "point"]
    chapter_ids = {n.id for n in nodes if n.kind == "chapter"}
    # 热力图按「最外层节」归集：结构骨架里的节 → 主题 → 小节是嵌套的，
    # 只有挂章的那一层才是一章里的并列单元（否则主题会显示成空行，章名也会错成主题名）
    sections = [n for n in nodes if n.kind == "section" and n.parent_id in chapter_ids]
    node_by_id, nearest = _ancestor_lookup(nodes)

    def outermost_section(node_id: str) -> KnowledgeNode | None:
        sec = nearest(node_id, "section")
        while sec is not None:
            parent = node_by_id.get(sec.parent_id)
            if parent is not None and parent.kind == "section":
                sec = parent
                continue
            return sec if sec.parent_id in chapter_ids else None
        return None

    counts = {"mastered": 0, "reviewing": 0, "weak": 0, "unseen": 0}
    for n in points:
        counts[_mastery(n)] += 1
    total = len(points) or 1
    mastery_percent = round((counts["mastered"] + 0.5 * counts["reviewing"]) / total * 100)

    # 章节热力（节级四色堆叠）：节子树里的全部知识点（任意深度）
    by_section: dict[str, list[KnowledgeNode]] = {}
    for p in points:
        sec = outermost_section(p.id)
        if sec is not None:
            by_section.setdefault(sec.id, []).append(p)
    sec_stats = []
    for sec in sections:
        kids = by_section.get(sec.id, [])
        c = {"mastered": 0, "reviewing": 0, "weak": 0, "unseen": 0}
        for k in kids:
            c[_mastery(k)] += 1
        t = len(kids) or 1
        chapter = node_by_id.get(sec.parent_id)
        sec_stats.append({
            "id": sec.id,
            "title": sec.title,
            "chapter": chapter.title if chapter else course.chapter,
            "total": len(kids),
            "counts": c,
            "percent": round((c["mastered"] + 0.5 * c["reviewing"]) / t * 100),
        })

    # 薄弱 Top：红优先于黄，同级按考点优先
    order = {"weak": 0, "reviewing": 1}
    non_green = [n for n in points if _mastery(n) in ("weak", "reviewing")]
    non_green.sort(key=lambda n: (order[_mastery(n)], -n.priority))
    weak_top = []
    for n in non_green[:10]:
        sec = nearest(n.id, "section")
        weak_top.append({
            "node_id": n.id,
            "title": n.title,
            "state": _mastery(n),
            "priority": n.priority,
            "section_title": sec.title if sec else "",
            "sources_rendered": _render(n),
            "updated_at": n.mastery.updated_at.isoformat() if n.mastery and n.mastery.updated_at else None,
        })

    # 历史聚合：连续天数 / 本周抽查 / 按日曲线
    now = datetime.now(timezone.utc)
    history = db.execute(
        select(MasteryHistory).where(MasteryHistory.course_id == course_id)
    ).scalars().all()
    week_ago = now - timedelta(days=7)
    week_quizzes = sum(1 for h in history if _aware(h.created_at) >= week_ago)

    streak_days = 0
    days_set = {_aware(h.created_at).date() for h in history if h.created_at}
    d = now.date()
    while d in days_set:
        streak_days += 1
        d -= timedelta(days=1)

    curve = _daily_curve(db, course_id, points, days=14)

    return {
        "course_id": course_id,
        "total_points": len(points),
        "counts": counts,
        "mastery_percent": mastery_percent,
        "streak_days": streak_days,
        "week_quizzes": week_quizzes,
        "total_quizzes": len(history),
        "sections": sec_stats,
        "weak_top": weak_top,
        "curve": curve,
    }


def _daily_curve(db, course_id, points, days: int = 14) -> list[dict]:
    """按日回放抽查历史（状态机确定性重放）：每日抽查数 + 当日末掌握度。最多回看 days 天。"""
    from app.services.mastery import next_state

    history = [h for h in db.execute(
        select(MasteryHistory).where(MasteryHistory.course_id == course_id)
    ).scalars().all() if h.created_at]
    if not history:
        return []
    point_ids = {n.id for n in points}
    by_day: dict = {}
    for h in sorted(history, key=lambda x: _aware(x.created_at)):
        if h.node_id in point_ids:
            by_day.setdefault(_aware(h.created_at).date(), []).append(h)
    if not by_day:
        return []
    first = min(by_day)
    today = datetime.now(timezone.utc).date()
    start = max(first, today - timedelta(days=days - 1))
    total = len(point_ids) or 1
    state = {pid: ("unseen", 0) for pid in point_ids}
    out = []
    cur = first
    while cur <= today:
        for h in by_day.get(cur, []):
            state[h.node_id] = next_state(*state[h.node_id], h.verdict)
        if cur >= start:
            c = {"mastered": 0, "reviewing": 0, "weak": 0, "unseen": 0}
            for st, _ in state.values():
                c[st] += 1
            out.append({
                "date": cur.isoformat(), **c,
                "percent": round((c["mastered"] + 0.5 * c["reviewing"]) / total * 100),
                "quizzes": len(by_day.get(cur, [])),
            })
        cur += timedelta(days=1)
    return out


# ---------- S5 考前急救清单 ----------

def _last_quiz_context(db: Session, node_id: str) -> dict:
    """该节点最近一次抽查的题目/缺失要点/关键错误（急救清单的「上次错因」）。"""
    sessions = db.execute(
        select(QuizSession).where(QuizSession.node_id == node_id)
    ).scalars().all()
    if not sessions:
        return {}
    last = max(sessions, key=lambda s: _aware(s.created_at))
    msgs = db.execute(
        select(QuizMessage).where(QuizMessage.session_id == last.id).order_by(QuizMessage.id)
    ).scalars().all()
    question = next((m.content for m in msgs if m.role == "assistant"), "")
    judge = None
    for m in reversed(msgs):
        if m.role == "judge" and m.result:
            judge = m.result
            break
    return {
        "last_question": question[:200],
        "last_misses": (judge or {}).get("misses", [])[:4],
        "key_error_detail": (judge or {}).get("key_error_detail", ""),
    }


@router.get("/cram")
def get_cram(course_id: str, state: str = "all", db: Session = Depends(get_db)):
    """考前急救清单（PLAN §3.3）：汇总抽查过的薄弱（红）与待巩固（黄）知识点。

    未学（灰）节点不纳入：清单是「抽查后暴露的漏洞」，前端空态会另行提示还有多少未学知识点。
    """
    course = _course_or_404(course_id, db)
    apply_decay_for_course(db, course_id)
    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    _, nearest = _ancestor_lookup(nodes)

    items = []
    weak = reviewing = 0
    for n in nodes:
        if n.kind != "point":
            continue
        m = _mastery(n)
        if m == "weak":
            weak += 1
        elif m == "reviewing":
            reviewing += 1
        else:
            continue
        sec = nearest(n.id, "section")
        chap = nearest(n.id, "chapter")
        ctx = _last_quiz_context(db, n.id)
        items.append({
            "node_id": n.id,
            "title": n.title,
            "state": m,
            "priority": n.priority,
            "labels": n.labels or [],
            "exam_hints": n.exam_hints or [],
            "sources_rendered": _render(n),
            "section_title": sec.title if sec else "",
            "chapter": chap.title if chap else course.chapter,
            "streak": n.mastery.streak if n.mastery else 0,
            "updated_at": n.mastery.updated_at.isoformat() if n.mastery and n.mastery.updated_at else None,
            **ctx,
        })
    if state == "weak":
        items = [i for i in items if i["state"] == "weak"]
    elif state == "reviewing":
        items = [i for i in items if i["state"] == "reviewing"]
    # 考点优先，同级红先于黄
    items.sort(key=lambda i: (-i["priority"], 0 if i["state"] == "weak" else 1))
    return {"total": weak + reviewing, "weak": weak, "reviewing": reviewing, "items": items}


@router.get("/cram/export/xmind")
def cram_xmind(course_id: str, state: str = "all", db: Session = Depends(get_db)):
    """精简急救 .xmind：只含非绿知识点子树（含 ⚠ 状态与考点标记）。"""
    course = _course_or_404(course_id, db)
    cram = get_cram(course_id, state, db)
    if not cram["items"]:
        raise HTTPException(400, "没有非绿节点，无需急救清单")

    import json
    import uuid
    import zipfile

    marker = {"weak": "task-oct", "reviewing": "task-half"}
    label = {"weak": "🔴 薄弱", "reviewing": "🟡 待巩固"}

    def topic(n: KnowledgeNode) -> dict:
        t = {"id": uuid.uuid4().hex, "class": "topic", "title": n.title,
             "structureClass": "org.xmind.ui.logic.right"}
        state = _mastery(n)
        if state in marker:  # 只给非绿状态打标记；子树里可能混有未学的嵌套知识点
            t["markers"] = [{"markerId": marker[state]}]
            if n.priority == 1:
                t["markers"].append({"markerId": "priority-1"})
            t["labels"] = [label[state]] + (["高频考点"] if n.priority == 1 else [])
        if src := _render(n):
            t["notes"] = {"plain": {"content": src}}
        kids = db.execute(
            select(KnowledgeNode).where(KnowledgeNode.parent_id == n.id).order_by(KnowledgeNode.order_idx)
        ).scalars().all()
        if kids:
            t["children"] = {"attached": [topic(k) for k in kids]}
        return t

    root = {
        "id": uuid.uuid4().hex, "class": "topic",
        "title": f"考前急救清单 · {course.name}" + (f" · {course.chapter}" if course.chapter else ""),
        "structureClass": "org.xmind.ui.logic.right",
        "children": {"attached": [topic(node_by_id_of(db, course_id, i["node_id"])) for i in cram["items"]]},
    }
    content = [{"id": uuid.uuid4().hex, "class": "sheet", "title": "考前急救", "rootTopic": root}]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.json", json.dumps(content, ensure_ascii=False, indent=1))
        zf.writestr("metadata.json", json.dumps({"creator": {"name": "知脉 CourseGraph", "version": "0.1.0"}}))
        zf.writestr("manifest.json", json.dumps({"file-entries": {"content.json": {}, "metadata.json": {}}}))
    filename = quote(f"{course.name}-考前急救.xmind")
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.xmind.workbook",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


def node_by_id_of(db, course_id, node_id):
    return db.get(KnowledgeNode, node_id)


@router.get("/cram/export/pdf")
def cram_pdf(course_id: str, state: str = "all", db: Session = Depends(get_db)):
    """PDF 手册：非绿节点 + 溯源 + 上次错因 + 考点提示（reportlab；中文字体回退注册）。"""
    course = _course_or_404(course_id, db)
    cram = get_cram(course_id, state, db)
    if not cram["items"]:
        raise HTTPException(400, "没有非绿节点，无需急救清单")

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    from reportlab.lib.styles import ParagraphStyle

    font = _register_cjk_font()
    h1 = ParagraphStyle("h1", fontName=font, fontSize=16, spaceAfter=8, spaceBefore=4)
    h2 = ParagraphStyle("h2", fontName=font, fontSize=12, spaceAfter=4, spaceBefore=10, textColor="#B91C1C")
    body = ParagraphStyle("body", fontName=font, fontSize=10, leading=15, textColor="#1E293B")
    muted = ParagraphStyle("muted", parent=body, textColor="#64748B", fontSize=9)
    miss_style = ParagraphStyle("miss", parent=body, textColor="#B91C1C", leftIndent=12)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=f"{course.name} 考前急救清单")
    story = [
        Paragraph(f"考前急救清单 · {course.name}" + (f" · {course.chapter}" if course.chapter else ""), h1),
        Paragraph(
            f"共 {cram['total']} 个未掌握知识点（薄弱 {cram['weak']} · 待巩固 {cram['reviewing']}），"
            "按考点优先级排序。先看「× 待补盲区」，再回到「来源」标注的课件页 / 教材页 / 录音时间点精读。",
            muted,
        ),
        Spacer(1, 8),
    ]
    for i, it in enumerate(cram["items"], 1):
        # PDF 正文不用 emoji（中文字体无对应字形），改用文字标记 + 颜色
        tag = "【薄弱】" if it["state"] == "weak" else "【待巩固】"
        star = " 【高频考点】" if it["priority"] == 1 else ""
        story.append(Paragraph(f"{i}. {tag}{star} {it['title']}", h2))
        story.append(Paragraph(f"位置：{it['chapter']} › {it['section_title']}", muted))
        story.append(Paragraph(it["sources_rendered"] or "来源：无", muted))  # 渲染串自带「来源：」前缀
        for h in (it.get("exam_hints") or [])[:3]:
            story.append(Paragraph(f"考点提示：{h}", body))
        if it.get("last_question"):
            story.append(Paragraph(f"上次抽查：{it['last_question']}", body))
        for miss in (it.get("last_misses") or [])[:3]:
            story.append(Paragraph(f"× 待补盲区：{miss}", miss_style))
        if it.get("key_error_detail"):
            story.append(Paragraph(f"× 关键错误：{it['key_error_detail']}", miss_style))
    doc.build(story)
    filename = quote(f"{course.name}-考前急救手册.pdf")
    return Response(
        content=buf.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


def _register_cjk_font() -> str:
    """注册一个可用的中文字体（微软雅黑 → 黑体 → 宋体 → reportlab 内置 CID）。"""
    from pathlib import Path

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    for name, path in (
        ("MSYH", r"C:\Windows\Fonts\msyh.ttc"),
        ("SIMHEI", r"C:\Windows\Fonts\simhei.ttf"),
        ("SIMSUN", r"C:\Windows\Fonts\simsun.ttc"),
    ):
        try:
            pdfmetrics.registerFont(TTFont(name, path, subfontIndex=0))
            return name
        except Exception:  # noqa: BLE001
            continue
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))  # 跨平台兜底（无 emoji，但中文可渲染）
    return "STSong-Light"
