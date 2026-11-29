"""费曼抽查服务：出题 / 判分 / 分级提示（PLAN §3.1 rubric，GUI §六）。

人设「温和严格的学霸助教」：鼓励但不放水，提示永远不直接吐答案。
"""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import KnowledgeNode, QuizMessage, QuizSession
from app.schemas.pipeline import QuizJudge, QuizQuestion
from app.services.llm import chat_json
from app.services.mastery import apply_verdict, next_green_hint

TUTOR_SYSTEM = (
    "你是一名温和但严格的学霸助教。你基于学生课程知识库中的具体节点出题，"
    "采用苏格拉底式追问或概念辨析题，考查对定义、机制、因果链的真实理解。"
    "永远不要在题目里泄露答案。语气鼓励但标准不放松。"
)

JUDGE_SYSTEM = (
    "你是费曼式抽查的判分员。按三维 rubric 给学生自由文本回答打分（各 0~2 分）：\n"
    "- points 要点命中率：节点关键要点的覆盖比例\n"
    "- terms 关键术语准确性：核心术语（含公式/定义关键词）是否用对\n"
    "- logic 逻辑链完整度：因果/步骤链是否完整、有无跳步或倒置\n"
    "判定：总分>=5 且无关键性错误=pass（准确完整）；总分>=3=partial（模糊）；"
    "其余或存在关键性知识错误=fail。必须给出具体的命中/缺失要点作为证据，"
    "判 partial/fail 时补充教材原例题与通俗类比帮助重讲。杜绝凭感觉打分。"
)


def _subtree_outline(db: Session, node: KnowledgeNode, max_depth: int = 4, max_items: int = 60) -> str:
    """知识点下属的节点标题（缩进表示层次）。

    层次导图里知识都写在子节点上（概念下面挂属性，属性下面还能再分），节点自己往往只有一句标题：
    出题与判分都要看得到它的下级，才能围绕「这个知识点包括什么」来考。
    """
    lines: list[str] = []

    def walk(parent_id: str, depth: int) -> None:
        if depth > max_depth or len(lines) >= max_items:
            return
        kids = db.execute(
            select(KnowledgeNode).where(KnowledgeNode.parent_id == parent_id).order_by(KnowledgeNode.order_idx)
        ).scalars().all()
        for c in kids:
            if len(lines) >= max_items:
                lines.append("  " * depth + "- …")
                return
            lines.append("  " * depth + "- " + c.title + (f"：{c.content}" if c.content else ""))
            walk(c.id, depth + 1)

    walk(node.id, 1)
    return "\n".join(lines)


def _node_context(db: Session, node: KnowledgeNode) -> str:
    src = " | ".join(
        f"{s.get('type')}:{s.get('ppt_page') or s.get('start_page') or s.get('time')}"
        for s in (node.sources or [])
    )
    parts = [f"节点：{node.title}"]
    if node.content:
        parts.append(f"内容：{node.content}")
    if kids := _subtree_outline(db, node):
        parts.append(f"下属要点（这个知识点包含的内容，出题与判分都以它为范围）：\n{kids}")
    parts.append(f"溯源：{src}")
    return "\n".join(parts)


def _textbook_excerpt(course, node: KnowledgeNode, max_chars: int = 3000) -> str:
    """按节点溯源拉取对应教材页原文（判分与重讲的独立证据通道）。"""
    from app.pipeline.textbook import load_cached_pages

    pages: list[int] = []
    for s in node.sources or []:
        if s.get("type") == "textbook" and s.get("start_page"):
            pages.extend(range(s["start_page"], (s.get("end_page") or s["start_page"]) + 1))
    if not pages:
        return "（本节点无教材页溯源）"
    text = load_cached_pages(course.data_dir, pages[:6])
    return text[:max_chars] if text else "（教材页缓存缺失）"


async def start_quiz(db: Session, node: KnowledgeNode, course) -> QuizSession:
    """开启抽查会话并生成第一题。"""
    excerpt = _textbook_excerpt(course, node)
    q = await chat_json(
        db,
        "feynman_tutor",
        TUTOR_SYSTEM,
        (
            f"{_node_context(db, node)}\n\n教材原文片段：\n{excerpt}\n\n"
            "请针对该节点出一道苏格拉底式追问或概念辨析题（中文），"
            "考查最容易含糊的核心机制或因果链。只输出 JSON："
            '{"question": "...", "node_context": "节点标题"}'
        ),
        QuizQuestion,
        max_tokens=1024,
    )
    session = QuizSession(node_id=node.id)
    db.add(session)
    db.flush()
    db.add(QuizMessage(session_id=session.id, role="assistant", content=q.question))
    db.commit()
    return session


_BULLET = re.compile(r"^[\s×✗✓√•·\-–—*#、，,;；]+")  # 模型有时把项目符号写进列表项


def _clean_items(items: list[str]) -> list[str]:
    """去掉命中/缺失要点里的项目符号与空项（实测出现过孤立的「×」）。"""
    out: list[str] = []
    for it in items or []:
        s = _BULLET.sub("", str(it or "")).strip()
        if s:
            out.append(s)
    return out


async def judge_answer(db: Session, course, node: KnowledgeNode, session: QuizSession, answer: str) -> dict:
    """判分 → 状态转移 → 返回判分卡与追问。"""
    history = db.execute(
        select(QuizMessage)
        .where(QuizMessage.session_id == session.id)
        .order_by(QuizMessage.id)
    ).scalars().all()
    # 取最后一条助教消息：答错后的追问同样存为 assistant 消息，学生第二轮回答的是追问而不是第一题
    question = next((m.content for m in reversed(history) if m.role == "assistant"), "")

    db.add(QuizMessage(session_id=session.id, role="user", content=answer))
    excerpt = _textbook_excerpt(course, node)
    judge = await chat_json(
        db,
        "quiz_judge",
        JUDGE_SYSTEM,
        (
            f"题目：{question}\n\n学生回答：{answer}\n\n"
            f"{_node_context(db, node)}\n\n教材原文片段（判分依据）：\n{excerpt}\n\n"
            "输出 JSON：{points,terms,logic:int 0-2, key_error:bool, key_error_detail,"
            " hits:[...], misses:[...], verdict:'pass'|'partial'|'fail',"
            " reteach_example:'教材原例题', reteach_analogy:'通俗类比',"
            " followup_question:'针对缺失要点的下一问'}"
        ),
        QuizJudge,
        max_tokens=2048,
    )
    judge.hits = _clean_items(judge.hits)
    judge.misses = _clean_items(judge.misses)

    # 状态机转移（PLAN §3.2）
    if node.mastery is None:
        from app.models.entities import MasteryState

        node.mastery = MasteryState(node_id=node.id)
    apply_verdict(node.mastery, judge.verdict)
    from datetime import datetime, timezone

    node.mastery.last_quiz_at = datetime.now(timezone.utc)
    db.add(
        QuizMessage(
            session_id=session.id,
            role="judge",
            content=judge.verdict,
            result=judge.model_dump(),
        )
    )
    # 抽查历史（P5：曲线/连续天数/本周抽查的数据源）
    from app.models.entities import MasteryHistory

    db.add(MasteryHistory(
        course_id=course.id, node_id=node.id, verdict=judge.verdict, score=judge.total,
    ))
    if judge.verdict != "pass" and judge.followup_question:
        db.add(QuizMessage(session_id=session.id, role="assistant", content=judge.followup_question))
    db.commit()

    return {
        "judge": judge.model_dump(),
        "total": judge.total,
        "mastery_state": node.mastery.state,
        "streak": node.mastery.streak,
        "green_hint": next_green_hint(node.mastery),
    }


HINT_TEMPLATES = [
    "💡 方向提示：回想这道题考查的核心机制是什么、因果链的起点在哪里。",
    "💡 术语提示：注意使用节点定义里的关键术语来表达，避免口语化替换。",
    None,  # level 3 由模型按教材原文生成定位提示
]


async def get_hint(db: Session, course, node: KnowledgeNode, session: QuizSession) -> dict:
    """分级提示：方向 → 关键术语 → 教材原文定位（始终不直接吐答案）。"""
    session.hint_level += 1
    level = session.hint_level
    db.commit()

    if level <= 2:
        return {"level": level, "hint": HINT_TEMPLATES[level - 1]}

    excerpt = _textbook_excerpt(course, node, max_chars=1500)
    q = await chat_json(
        db,
        "feynman_tutor",
        TUTOR_SYSTEM,
        (
            f"{_node_context(db, node)}\n\n教材原文定位片段：\n{excerpt}\n\n"
            "学生已两次需要提示。给出教材原文定位提示：指出该看教材哪一页的哪个位置、"
            "原文的关键句在讲什么方向——但仍不要复述答案本身。"
            '只输出 JSON：{"question": "定位提示文本", "node_context": "教材原文定位"}'
        ),
        QuizQuestion,
        max_tokens=1024,
    )
    return {"level": level, "hint": q.question}
