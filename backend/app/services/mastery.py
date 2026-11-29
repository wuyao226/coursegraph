"""掌握度状态机（PLAN §3.2）。

转移规则：
- 灰(unseen) --抽查--> pass→黄(streak=1) | partial→黄(streak=0) | fail→红(streak=0)
- 黄(reviewing) --抽查--> pass 且 streak==1→绿(streak=2) | pass→黄(streak+1) | partial→黄(0) | fail→红(0)
- 红(weak) --抽查--> pass→黄(streak=1) | partial→黄(0) | fail→红(0)
- 绿(mastered) --抽查--> pass→绿 保持 | partial→黄(0) | fail→红(0)
绿需连续 2 次「准确完整」。遗忘衰减（7天降黄）P0 不做，阶段五接入。
"""
from app.models.entities import MasteryState

VERDICTS = ("pass", "partial", "fail")

STATE_LABELS = {
    "unseen": "⚪ 未学",
    "weak": "🔴 薄弱",
    "reviewing": "🟡 待巩固",
    "mastered": "🟢 已掌握",
}


def next_state(state: str, streak: int, verdict: str) -> tuple[str, int]:
    """纯函数版状态转移：(state, streak, verdict) → (新 state, 新 streak)。"""
    if verdict not in VERDICTS:
        raise ValueError(f"非法判分 {verdict}")
    if verdict == "pass":
        return ("mastered", streak + 1) if streak + 1 >= 2 else ("reviewing", streak + 1)
    if verdict == "partial":
        return "reviewing", 0
    return "weak", 0


def apply_verdict(mastery: MasteryState, verdict: str) -> MasteryState:
    """就地转移并返回同一对象；调用方负责持久化。"""
    mastery.state, mastery.streak = next_state(mastery.state, mastery.streak, verdict)
    return mastery


def next_green_hint(mastery: MasteryState) -> str:
    """「再答对 N 次即变绿」提示文案。"""
    if mastery.state == "mastered":
        return "已掌握，保持复习节奏即可"
    need = max(2 - mastery.streak, 1) if mastery.streak > 0 else 2
    return f"再连续答对 {need} 次即变绿"


# ---------- 遗忘衰减（P5，PLAN §3.2 可选项） ----------

def get_decay_days(db) -> int:
    """衰减窗口（天）：S7 未设置则跟随 env；返回 0 = 关闭。

    DB 三态：NULL/0 = 未设置（0 兼容旧库默认值）→ 用 env；-1 = 用户显式关闭；>0 = 天数。
    """
    from app.core.config import settings as env_settings
    from app.models.entities import AppSettings

    row = db.get(AppSettings, 1) if db is not None else None
    v = row.decay_days if row is not None else None
    if v is None or v == 0:
        return env_settings.decay_days
    return max(0, v)


def set_decay_days(db, days: int) -> None:
    """S7 保存：>0 = 天数；0 = 显式关闭（存 -1，与「未设置」区分）。"""
    from app.models.entities import AppSettings

    row = db.get(AppSettings, 1)
    if row is None:
        row = AppSettings(id=1)
        db.add(row)
    row.decay_days = days if days > 0 else -1
    db.commit()


def apply_decay_for_course(db, course_id: str, now=None) -> int:
    """惰性衰减：绿节点超过 N 天未复习 → 降为黄（待复验）。

    在大纲/学情/急救清单查询前调用；返回本次降级数量。
    """
    from datetime import datetime, timezone

    from sqlalchemy import select

    from app.models.entities import KnowledgeNode, MasteryState

    days = get_decay_days(db)
    if days <= 0:
        return 0
    now = now or datetime.now(timezone.utc)
    rows = db.execute(
        select(MasteryState).where(
            MasteryState.state == "mastered",
            MasteryState.node_id.in_(
                select(KnowledgeNode.id).where(KnowledgeNode.course_id == course_id)
            ),
        )
    ).scalars().all()

    def _aware(dt: datetime) -> datetime:
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)  # SQLite 存 naive

    decayed = 0
    for m in rows:
        if m.last_quiz_at is None:
            continue
        age = (now - _aware(m.last_quiz_at)).total_seconds() / 86400
        if age > days:
            m.state = "reviewing"
            m.streak = 0
            db.add(m)
            decayed += 1
    if decayed:
        db.commit()
    return decayed
