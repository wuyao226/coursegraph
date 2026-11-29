"""考点加权（P4，PLAN 难题3 后半）：期末重点/真题 → 目标考点清单 → 匹配知识树。

文件解析（零新依赖）：PDF=PyMuPDF；docx=zipfile+正则剥 XML；txt/md 直读。
匹配结果由代码校验 node_title 真实存在后才写 priority/labels/exam_hints——
模型只建议，不直接写库（零幻觉红线同样适用于考点染色）。
出处里的页码同样由代码核对：给模型的资料带上 [第n页] 标记，写回来的页码不在资料里就删掉
（实测资料只有 1 页，模型却写出「期末重点 P3」——页码会显示在界面的考点提示里，不能是编的）。
"""
import re
import zipfile
from pathlib import Path

import fitz
from sqlalchemy.orm import Session

from app.schemas.pipeline import ExamFocus, ExamMatchResult
from app.services.llm import chat_json

EXTRACT_SYSTEM = (
    "你从「期末重点 / 往年真题」资料中提炼《目标考点清单》。只提取资料中真实出现的考点，"
    "禁止外推课程大纲以外的内容。evidence 写出处：资料名 + 页码标记 + 条目，如「期末重点 第1页 三、简答题」"
    "「真题2023 计算题」；页码只能照抄资料里给出的 [第n页] 标记，没有页码标记的资料不要写页码。只输出 JSON。"
)

MATCH_SYSTEM = (
    "你把考点清单匹配到知识树节点。规则：node_title 必须从「知识树节点列表」里原样选择；"
    "找不到合适节点时 is_new=true 并给 suggested_title；hints 用短语说明题型与出处，"
    "如「必考：会画图说明」「真题出现：2023 计算」。只输出 JSON。"
)

_PAGE_TOKEN = re.compile(r"第\s*(\d+)\s*页|[Pp]\s*(\d+)(?!\d)")   # 「第3页」「P3」


def read_focus_pages(path: str) -> list[str]:
    """按页读取重点/真题文件（PDF 每页一项；docx、txt、md 整体算一页）。"""
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".pdf":
        doc = fitz.open(str(p))
        pages = [pg.get_text("text") for pg in doc]
        doc.close()
        return pages
    if ext == ".docx":
        with zipfile.ZipFile(str(p)) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
        xml = re.sub(r"<w:p[ >]", "\n<w:p ", xml)
        return [re.sub(r"<[^>]+>", "", xml)]
    return [p.read_text(encoding="utf-8", errors="ignore")]


def read_focus_text(path: str) -> str:
    """读取重点/真题文件为纯文本（PDF / docx / txt / md）。"""
    return "\n".join(read_focus_pages(path))


def ground_evidence(evidence: str, valid_pages: set[int]) -> str:
    """出处里的页码只保留资料里真实存在的；模型自己编的页码（没有对应页）直接删掉，其余文字原样保留。"""
    def keep(match: re.Match) -> str:
        return match.group(0) if int(match.group(1) or match.group(2)) in valid_pages else ""

    cleaned = _PAGE_TOKEN.sub(keep, evidence or "")
    return re.sub(r"\s{2,}", " ", cleaned).strip(" ，,；;")


async def extract_exam_focus(db: Session, file_paths: list[str]) -> ExamFocus:
    """多份重点/真题 → 一份合并考点清单（出处页码经代码核对）。"""
    parts = []
    valid_pages: set[int] = set()
    for i, fp in enumerate(file_paths, 1):
        pages = [(n, t) for n, t in enumerate(read_focus_pages(fp), 1) if t.strip()]
        if pages:
            parts.append(
                f"## 资料{i}：{Path(fp).name}（共 {len(pages)} 页，每页前面有 [第n页] 标记）\n"
                + "\n".join(f"[第{n}页]\n{t}" for n, t in pages)[:20000]
            )
            valid_pages.update(n for n, _ in pages)
    if not parts:
        return ExamFocus()
    user = (
        "\n\n".join(parts)
        + "\n\n输出 JSON：{\"points\": [{topic, weight:1~3, question_types:[..], evidence}]}（按 weight 降序）"
    )
    focus = await chat_json(db, "exam_extract", EXTRACT_SYSTEM, user, ExamFocus, max_tokens=8192)
    for point in focus.points:
        point.evidence = ground_evidence(point.evidence, valid_pages)
    return focus


async def match_exam_points(
    db: Session, nodes_flat: list[str], focus: ExamFocus
) -> ExamMatchResult:
    """考点清单 × 知识树节点标题 → 匹配建议（代码侧校验存在性）。"""
    if not focus.points or not nodes_flat:
        return ExamMatchResult()
    tree = "\n".join(f"- {t}" for t in nodes_flat[:400])
    points = "\n".join(
        f"- {p.topic}（weight={p.weight}；题型：{'/'.join(p.question_types) or '未说明'}；出处：{p.evidence}）"
        for p in focus.points[:60]
    )
    user = (
        f"## 知识树节点列表（node_title 只能从这里选）\n{tree}\n\n## 考点清单\n{points}\n\n"
        "输出 JSON：{\"matches\": [{node_title, point_topics:[..], hints:[..], is_new:false, suggested_title:\"\"}]}"
    )
    return await chat_json(db, "exam_match", MATCH_SYSTEM, user, ExamMatchResult, max_tokens=8192)


def apply_exam_matches(db, course_id: str, matches: ExamMatchResult) -> dict:
    """校验 + 回写：priority=1、labels/exam_hints 落节点；树上没有的归入 unmatched。"""
    from sqlalchemy import select

    from app.models.entities import KnowledgeNode

    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    by_title: dict[str, KnowledgeNode] = {}
    for n in nodes:
        by_title.setdefault(n.title, n)

    applied = 0
    new_topics: list[str] = []
    for m in matches.matches:
        if m.is_new:
            new_topics.append(m.suggested_title or "；".join(m.point_topics))
            continue
        node = by_title.get(m.node_title)
        if node is None:
            new_topics.append(f"{m.node_title}（树上未找到）")
            continue
        labels = set(node.labels or [])
        hints = list(node.exam_hints or []) + list(m.hints)
        topics_joined = " ".join(m.point_topics + m.hints)
        if "真题" in topics_joined:
            labels.add("真题出现")
        if "必考" in topics_joined:
            labels.add("高频考点")
        node.priority = 1  # 匹配到考点即染 priority-1（GUI：考点是图标，薄弱是色点）
        node.labels = sorted(labels)
        node.exam_hints = hints[:8]
        db.add(node)
        applied += 1
    return {"applied": applied, "unmatched": new_topics[:20]}
