"""录音挂载（P4，PLAN 难题3 前半）：转写分段 → 语义匹配 + 考点关键词 → 挂到知识树。

- 考点关键词捕捉：必考 / 画星号 / 大题 / 注意看图 / 选择题 / 重点（命中 is_emphasis）；
- audio_align（flash）把分段匹配到节；代码侧只挂载真实存在的节点：
  * 普通段 → 目标节点 sources 追加 {"type": "audio", "time": mm:ss}
  * emphasis 段 → 额外生成一个 extension 子节点（content=录音原句，sources=[audio 时间戳]）
    ——录音原句不增删，溯源格式「录音 mm:ss」与红线3 天然兼容。
"""
import re
from difflib import SequenceMatcher

from sqlalchemy.orm import Session

from app.pipeline.transcript import Transcript, format_ts, parse_ts
from app.schemas.pipeline import AudioMount, AudioMountResult
from app.services.llm import chat_json

# PLAN §4.2/难题3：录音里的考点强调词
EMPHASIS_KEYWORDS = ("必考", "画个星号", "画星号", "大题", "注意看图", "选择题", "重点", "考试要", "会考")
_PUNCT = re.compile(r"[\s，。、！？；：“”‘’（）()《》,.!?:;\"'\-—…·]+")

ALIGN_SYSTEM = (
    "你把课堂录音转写分段匹配到知识树节点。规则：只挂「有信息量」的段——老师念 PPT 原文/口头语/"
    "与课程无关的段直接跳过；解释、补充、强调、举例子、考点提示才挂载；section_title 与 node_title "
    "都必须从给出的树里原样选择。每个知识点最多挂 5 段，同一处讲解优先只挑最关键的；没有合适节点就不挂。\n"
    "转写是机器听写的，会有同音字错误（如「传书层」应为「传输层」、「围首部」应为「伪首部」、"
    "「SIN」应为「SYN」）。point 字段：把该段改写成一句通顺的课堂要点，纠正这类错字，"
    "但不添加原句没有的信息；time 必须原样取自对应分段行首的时间戳。只输出 JSON。"
)

_MIN_LEN = 12          # 过短的段不参与
_MAX_SEGMENTS = 160    # 每章录音分段上限（约 2.5 小时课）


def split_interesting(tr: Transcript) -> list[tuple[str, str, bool]]:
    """筛出值得挂载的段：返回 [(time_str, text, is_emphasis)]。带考点关键词的短句不因长度被丢弃。"""
    out = []
    for s in tr.segments:
        text = s.text.strip()
        emphasized = any(k in text for k in EMPHASIS_KEYWORDS)
        if len(text) < _MIN_LEN and not emphasized:
            continue
        if not emphasized and re.match(r"^(好的|那么|就是说|呃|嗯|对吧|下课|上课)[，。！？\s]", text) and len(text) < 25:
            continue
        out.append((format_ts(s.start), text, emphasized))
    return out[:_MAX_SEGMENTS]


async def align_audio(
    db: Session, tr: Transcript, tree_outline: list[tuple[str, list[str]]]
) -> AudioMountResult:
    """录音分段 × 树（(节标题, [节点标题...])）→ 挂载建议。"""
    interesting = split_interesting(tr)
    if not interesting or not tree_outline:
        return AudioMountResult()
    tree_desc = "\n".join(
        f"## {sec}\n" + "\n".join(f"- {n}" for n in nodes[:20]) for sec, nodes in tree_outline
    )
    segs_desc = "\n".join(f"[{t}] {'★' if e else ''}{txt}" for t, txt, e in interesting)
    user = (
        f"## 知识树（section_title / node_title 只能从这里原样选）\n{tree_desc}\n\n"
        f"## 录音转写分段（★=命中考点关键词，必须挂载）\n{segs_desc}\n\n"
        "输出 JSON：{\"mounts\": [{section_title, node_title, time:\"分段行首的时间戳\", "
        "point:\"纠正错字后的通顺课堂要点\", is_emphasis:true|false}]}。普通解释段适度挂载，★段一条不漏。"
    )
    return await chat_json(db, "audio_align", ALIGN_SYSTEM, user, AudioMountResult, max_tokens=12000)


def _norm_text(s: str) -> str:
    return _PUNCT.sub("", s or "")


def validate_mounts(result: AudioMountResult, tr: Transcript) -> AudioMountResult:
    """只保留能在转写里定位到真实分段的挂载；时间戳以转写分段为准。

    与溯源闸门同一精神：模型只建议，代码核对证据。
    - 优先按 time 精确命中分段起点；否则用模型给的要点文本去转写里找（包含 → 相似度兜底）；
    - 节点里展示的是模型纠错后的要点（point），找不到真实分段的一律丢弃；
    - 「课堂强调」标记 = 模型标记 或 转写原句命中考点关键词。
    """
    segs = tr.segments
    ok: list[AudioMount] = []
    used: set[int] = set()
    for m in result.mounts:
        point = (m.point or "").strip()
        text_n = _norm_text(point or m.text)
        cand = None
        t = parse_ts(m.time or "")
        if t is not None:  # 1) 时间戳落在某段起点附近
            cand = next((s for s in segs if abs(s.start - t) <= 1.0), None)
        if cand is None and len(text_n) >= 6:  # 2) 要点文本被某段包含
            cand = next((s for s in segs if text_n in _norm_text(s.text)), None)
        if cand is None and len(text_n) >= 8:  # 3) 相似度兜底
            best, best_r = None, 0.0
            for s in segs:
                r = SequenceMatcher(None, text_n, _norm_text(s.text)).ratio()
                if r > best_r:
                    best, best_r = s, r
            if best_r >= 0.6:
                cand = best
        if cand is None or id(cand) in used:
            continue
        used.add(id(cand))
        ok.append(AudioMount(
            section_title=m.section_title, node_title=m.node_title,
            time=format_ts(cand.start), text=(point or cand.text.strip())[:500],
            is_emphasis=m.is_emphasis or any(k in cand.text for k in EMPHASIS_KEYWORDS),
        ))
    return AudioMountResult(mounts=ok)


def _merge_time_ranges(times: list[float], gap: float = 60.0, max_ranges: int = 2) -> list[tuple[float, float]]:
    """把一组时间点合并成少量连续区间（相邻点间隔 ≤ gap 视为同一段讲解），最多 max_ranges 段。"""
    ranges: list[list[float]] = []
    for t in sorted(set(times)):
        if ranges and t - ranges[-1][1] <= gap:
            ranges[-1][1] = t
        else:
            ranges.append([t, t])
    while len(ranges) > max_ranges:  # 段数过多：合并间隔最小的一对
        _, i = min((ranges[j + 1][0] - ranges[j][1], j) for j in range(len(ranges) - 1))
        ranges[i][1] = ranges.pop(i + 1)[1]
    return [(a, b) for a, b in ranges]


def _range_label(a: float, b: float) -> str:
    return format_ts(a) if a == b else f"{format_ts(a)}-{format_ts(b)}"


def _short(text: str, limit: int = 50) -> str:
    """「课堂强调」节点的标题：在句读处截断并加省略号，不把一句话拦腰截断（导图上只看得到标题）。全文在 content 里。"""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cuts = [i for i in (t.rfind(p, 0, limit + 1) for p in "，。；！？、,;") if i >= limit // 2]
    return t[:max(cuts)] + "…" if cuts else t[:limit] + "…"


def apply_audio_mounts(db, course_id: str, result: AudioMountResult) -> dict:
    """回写：每个知识点最多 2 个录音区间来源（「录音 01:33-02:39」）；
    强调段生成「课堂强调」子节点（保留该段精确时间戳，每个知识点最多 3 条）。"""
    from sqlalchemy import select

    from app.models.entities import KnowledgeNode

    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    by_title: dict[str, KnowledgeNode] = {}
    for n in nodes:
        by_title.setdefault(n.title, n)

    by_node: dict[str, list[AudioMount]] = {}
    for m in result.mounts:
        if m.node_title in by_title and m.time:
            by_node.setdefault(m.node_title, []).append(m)

    mounted = 0
    emphasis_added = 0
    for title, mounts in by_node.items():
        node = by_title[title]
        times = [t for t in (parse_ts(m.time) for m in mounts) if t is not None]
        ranges = _merge_time_ranges(times)
        kept = [s for s in (node.sources or []) if s.get("type") != "audio"]
        new_sources = [*kept, *({"type": "audio", "time": _range_label(a, b)} for a, b in ranges)]
        if new_sources != list(node.sources or []):
            node.sources = new_sources
            db.add(node)
        mounted += len(mounts)
        # 强调段挂在目标节点自己下面：知识点和分类标签都能挂（标签是知识的容器）；
        # 目标是一条细节时才挂到它所属的知识点上
        parent_key = node.id if node.kind in ("point", "group") else (node.parent_id or node.id)
        existing = sum(1 for c in nodes if c.parent_id == parent_key and "课堂强调" in (c.labels or []))
        for m in [x for x in mounts if x.is_emphasis and x.text]:
            if existing >= 3:  # 每个知识点最多 3 条课堂强调
                break
            existing += 1
            db.add(KnowledgeNode(
                course_id=course_id,
                parent_id=parent_key,
                order_idx=90 + existing,
                title=f"课堂强调：{_short(m.text)}",
                kind="extension",
                content=m.text[:500],
                sources=[{"type": "audio", "time": m.time}],
                labels=["课堂强调"],
            ))
            emphasis_added += 1
    db.commit()
    return {"mounted": mounted, "emphasis_added": emphasis_added}
