"""红黄绿状态机单测（PLAN §3.2）。"""
from app.models.entities import MasteryState
from app.services.mastery import apply_verdict, next_green_hint


def _fresh() -> MasteryState:
    return MasteryState(state="unseen", streak=0)


def test_unseen_to_reviewing_on_partial():
    m = apply_verdict(_fresh(), "partial")
    assert m.state == "reviewing" and m.streak == 0


def test_unseen_to_weak_on_fail():
    m = apply_verdict(_fresh(), "fail")
    assert m.state == "weak" and m.streak == 0


def test_green_requires_two_consecutive_passes():
    m = apply_verdict(_fresh(), "pass")
    assert m.state == "reviewing" and m.streak == 1   # 防一次猜对
    m = apply_verdict(m, "pass")
    assert m.state == "mastered" and m.streak == 2


def test_green_falls_back():
    m = apply_verdict(apply_verdict(_fresh(), "pass"), "pass")
    assert m.state == "mastered"
    m = apply_verdict(m, "partial")
    assert m.state == "reviewing" and m.streak == 0
    m = apply_verdict(m, "fail")
    assert m.state == "weak"


def test_weak_recovers_to_reviewing():
    m = apply_verdict(apply_verdict(_fresh(), "fail"), "pass")
    assert m.state == "reviewing" and m.streak == 1


def test_hint_copy():
    assert "变绿" in next_green_hint(MasteryState(state="reviewing", streak=1))
    assert "已掌握" in next_green_hint(MasteryState(state="mastered", streak=2))
