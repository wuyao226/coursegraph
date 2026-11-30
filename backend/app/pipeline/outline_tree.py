"""结构骨架：把 PPT 的初步节组织成「章 → 节 → 主题 → 小节」。

为什么需要这一层：用户手做的导图（细胞生物学 884 节点）里，根是课程、第二层是章、
第三层是教材的「第X节」或更粗的主题（内膜系统 / 内质网 / 高尔基复合体 …），节本身是
**纯容器**，知识从节下面才开始。程序原来把每个初步节平铺挂在章下，于是「一、吸收」
和「药物的体内过程」并列，读的人看不出谁概括谁。

做法（用户选定）：规则优先 + 一次快模型归类——
1. 课件「目录」页给出本章主题清单（pptx_track.detect_agenda），标题能对上的先归位；
2. 拿不准的交给模型：输入主题清单 + 教材目录节名 + 各初步节标题/页码，输出最多三层结构树；
3. 模型失败/不合格就退回规则树（目录页主题当节），再不行保持原来的两层并写日志。
"""
import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.pipeline.pptx_track import Agenda, SectionPlan
from app.schemas.pipeline import TocEntry
from app.services.llm import LLMError, chat_json

MAX_STRUCT_DEPTH = 3       # 结构层最多三层（章下面）：节 → 主题 → 小节

_TITLE_NOISE = re.compile(r"[\s、，,。.．()（）【】\[\]：:\-—_·★☆*]+")
_PAGE_TAIL = re.compile(r"\s*[（(]\s*P?\d+\s*[-–~]\s*P?\d+\s*[）)]\s*$|\s*[（(]\s*P\d+\s*[）)]\s*$")
_HEADING_PREFIX = re.compile(
    r"^(?:第[一二三四五六七八九十\d]+[章节讲单元]|[一二三四五六七八九十]+[、.．]|"
    r"[（(][一二三四五六七八九十\d]+[）)]|\d+(?:\.\d+)*)"
)


def _norm(title: str) -> str:
    """标题归一化：去掉编号与标点空白，用于「目录主题 ↔ 小节标题」的包含匹配。"""
    t = (title or "").strip()
    for _ in range(3):  # 「第3节 3.1 概述」这类叠加编号最多剥三层
        stripped = _HEADING_PREFIX.sub("", t).strip()
        if stripped == t:
            break
        t = stripped
    return _TITLE_NOISE.sub("", t).lower()


@dataclass
class OutlineItem:
    """结构树节点。plans 是它**自身**承载的初步节下标；children 是更细的小节/主题。"""
    title: str
    plans: list[int] = field(default_factory=list)
    children: list["OutlineItem"] = field(default_factory=list)
    synthetic: bool = True   # True = 没有对应初步节，只做分组容器


class _RawNode(BaseModel):
    title: str = ""
    plans: list[int] = Field(default_factory=list)
    children: list["_RawNode"] = Field(default_factory=list)


class _RawOutline(BaseModel):
    nodes: list[_RawNode] = Field(default_factory=list)


OUTLINE_SYSTEM = (
    "你是课程导图的结构整理员。给出一章的**结构骨架**（只输出标题层级，不写任何内容）。\n"
    "要求：\n"
    "- 第一层必须是「第X节 …」形式的节：教材目录里有节名就用目录原名；目录不全时按顺序补"
    "「第一节/第二节…」，并把课件目录页的主题按教材讲法归并进这些节（一个节可以包含几个主题）。\n"
    "- 如果某个目录页主题/初步节本身就是教材的一节（如「药物的体内过程」「房室模型」），"
    "它可以直接充当节节点，再把它的下级挂在节下面。\n"
    "- 如果某个目录页主题单独成节后只剩一个同名下级（如「第三节 房室模型」里只装着「房室模型」），"
    "说明它是相邻节里的主题：并进相邻节，作为那个节下面的主题节点。\n"
    "- 不要输出没有下级的空节；同类主题（模型 / 动力学 / 参数）按教材讲法放在同一个节下。\n"
    "- 最多三层：节 → 主题/方面 → 更细的小节标题；内容很少时两层就够。\n"
    "- 给出的每个初步节都要恰好出现一次（用它的编号 index 放进 plans）；初步节标题原样使用，不要改写。\n"
    "- 若某个初步节的标题本身就是所在节点的名字，把它的编号放进该节点自己的 plans，不要再建同名子节点。\n"
    "- 标题里不要带页码、页范围或「（P12-15）」这类标注；不要编造不存在的小节。\n"
    "- 只输出 JSON。\n"
)


def _toc_section_titles(toc: list[TocEntry] | None) -> list[str]:
    """教材目录里的节名（「第X节 …」）；扫描版目录常不全，只当提示。"""
    if not toc:
        return []
    out: list[str] = []

    def walk(entries: list[TocEntry], depth: int = 0) -> None:
        for e in entries:
            if depth >= 1 or e.title.strip().startswith("第") and "节" in e.title[:8]:
                out.append(e.title.strip()[:80])
            walk(e.children, depth + 1)

    walk(toc)
    return out


def _is_first_level(key: str) -> bool:
    """编号回到「一、」「1.」的位置：多半是下一个板块的开始（同一节里不会出现两个「一、」）。"""
    return key.startswith("cn:一") or key.startswith("dot:1")


def _chunks(plans: list[SectionPlan], idx: list[int]) -> list[list[int]]:
    """把一段连续的小节按「编号回到一」切成若干块。"""
    from app.pipeline.pptx_track import _number_key

    out: list[list[int]] = []
    for pos, i in enumerate(idx):
        if out and pos > 0 and _is_first_level(_number_key(plans[i].title)):
            out.append([])
        if not out:
            out.append([])
        out[-1].append(i)
    return [c for c in out if c]


def _spread(chunks: list[list[int]], topic_idx: list[int]) -> list[tuple[list[int], int]]:
    """区块按顺序分给主题；区块多于主题时余下的并给最后一个主题。"""
    if not chunks or not topic_idx:
        return []
    if len(chunks) <= len(topic_idx):
        return list(zip(chunks, topic_idx))
    keep = topic_idx[:-1]
    out = list(zip(chunks[:len(keep)], keep))
    out.append(([i for c in chunks[len(keep):] for i in c], topic_idx[-1]))
    return out


def _draft(plans: list[SectionPlan], agenda: Agenda | None) -> list[OutlineItem] | None:
    """规则树：目录页的主题当「节」，能对上的初步节挂到它下面；其余按编号板块就近分给相邻主题。

    只在模型失败时兜底——它保证「每个主题是一段连续的小节」，不会把后面的小节全堆到某个主题里。
    """
    topics = [t.title for t in agenda.topics] if agenda else []
    if not topics:
        return None
    anchors: list[tuple[int, int]] = []      # (初步节下标, 主题下标)
    last_topic = -1
    for i, p in enumerate(plans):
        nt = _norm(p.title)
        for j, t in enumerate(topics):
            to = _norm(t)
            if nt and to and (nt == to or nt in to or to in nt) and j > last_topic:
                anchors.append((i, j))
                last_topic = j
                break

    nodes = [OutlineItem(title=t) for t in topics]

    def add(plan_ids: list[int], topic: int) -> None:
        if not plan_ids:
            return
        nt = _norm(topics[topic])
        own = [i for i in plan_ids if _norm(plans[i].title) == nt]
        node = nodes[topic]
        node.plans.extend(own)
        node.children.extend(
            OutlineItem(title=plans[i].title, plans=[i], synthetic=False)
            for i in plan_ids if i not in own
        )

    # 区段：[0, anchor0) → 主题 0..anchor0.topic-1；每两个 anchor 之间 → 相邻主题；最后一个 anchor 之后 → 剩余主题
    prev_plan, prev_topic = 0, -1
    for pos, (ai, aj) in enumerate(anchors):
        if ai > prev_plan:
            region = list(range(prev_plan, ai))
            targets = [j for j in range(prev_topic + 1, aj)] or ([prev_topic] if prev_topic >= 0 else [aj])
            for chunk, topic in _spread(_chunks(plans, region), targets):
                add(chunk, topic)
        add([ai], aj)                       # 锚点本身：同名初步节并入主题节点
        prev_plan, prev_topic = ai + 1, aj
    if prev_plan < len(plans):
        region = list(range(prev_plan, len(plans)))
        targets = list(range(prev_topic + 1, len(topics))) or [prev_topic if prev_topic >= 0 else 0]
        for chunk, topic in _spread(_chunks(plans, region), targets):
            add(chunk, topic)
    return [n for n in nodes if n.plans or n.children]


def _prompt(
    chapter_name: str,
    plans: list[SectionPlan],
    agenda: Agenda | None,
    toc_titles: list[str],
) -> str:
    lines = [f"章：{chapter_name}", ""]
    if agenda and agenda.topics:
        lines.append("## 课件目录页的主题清单（同章各目录页反复出现，可作为节的依据）")
        lines += [f"- {t.title}" for t in agenda.topics]
        lines.append("")
    if toc_titles:
        lines.append("## 教材目录里的节名（可能不全，仅作命名提示）")
        lines += [f"- {t}" for t in toc_titles[:30]]
        lines.append("")
    lines.append("## 初步节（编号必须原样用；标题原样用，页码只是提示）")
    for i, p in enumerate(plans):
        pages = f"｜slide P{p.pages[0]}-P{p.pages[-1]}" if p.pages else ""
        lines.append(f"- [{i}] {p.title}{pages}")
    lines += [
        "",
        '输出 JSON：{"nodes": [{title, plans: [int], children: [{title, plans: [int], children: []}]}]}',
        "同一层的节点按教学顺序排列；节节点如果没有对应的初步节，plans 留空。",
    ]
    return "\n".join(lines)


def _collect_plans(items: list[OutlineItem]) -> list[int]:
    out: list[int] = []
    for it in items:
        out.extend(it.plans)
        out.extend(_collect_plans(it.children))
    return out


def _prune(items: list[OutlineItem], notes: list[str] | None = None) -> list[OutlineItem]:
    """去掉既没有初步节、也没有下级的空节点（模型/规则树都会出现这种空壳）。"""
    out: list[OutlineItem] = []
    for it in items:
        it.children = _prune(it.children, notes)
        if not it.plans and not it.children:
            if notes is not None:
                notes.append(f"节点「{it.title}」没有任何内容，已去掉")
            continue
        out.append(it)
    return out


def _contiguity_issue(tree: list[OutlineItem] | None, total: int) -> str:
    """结构树是否「每个节是一段连续的小节」：页码顺序被打乱多半是模型归错了。"""
    if not tree:
        return "输出为空"
    for node in tree:
        idx = sorted(_collect_plans([node]))
        if idx and idx != list(range(idx[0], idx[-1] + 1)):
            return f"节「{node.title}」下的小节不连续（{[i + 1 for i in idx]}）"
    spans = []
    for node in tree:
        idx = _collect_plans([node])
        if idx:
            spans.append((min(idx), max(idx)))
    for a, b in zip(spans, spans[1:]):
        if b[0] <= a[1]:
            return "节的先后顺序与小节页码顺序不一致"
    return ""


def _validate(raw: _RawOutline, plans: list[SectionPlan], log) -> list[OutlineItem] | None:
    """校验模型输出：编号合法且不重复、深度 ≤ MAX_STRUCT_DEPTH、标题非空。"""
    if not raw.nodes:
        return None
    seen: set[int] = set()
    notes: list[str] = []

    def conv(node: _RawNode, depth: int) -> OutlineItem | None:
        title = _PAGE_TAIL.sub("", (node.title or "").strip())[:120]
        own: list[int] = []
        for i in node.plans:
            if not (0 <= i < len(plans)):
                continue
            if i in seen:
                notes.append(f"初步节 {i}「{plans[i].title}」重复出现，已只保留第一次")
                continue
            seen.add(i)
            own.append(i)
        children = [c for c in (conv(ch, depth + 1) for ch in node.children) if c is not None]
        if depth >= MAX_STRUCT_DEPTH - 1 and children:
            # 超出允许的层数：把更深层的初步节压平到本节点，不再往下拆
            own.extend(_collect_plans(children))
            children = []
        if not title and own:
            title = plans[own[0]].title[:120]
        if not title and not own and not children:
            return None
        return OutlineItem(title=title, plans=own, children=children, synthetic=not own)

    nodes = [n for n in (conv(x, 0) for x in raw.nodes) if n is not None]
    nodes = _prune(nodes, notes)
    if not nodes:
        return None
    missing = [i for i in range(len(plans)) if i not in seen]
    if missing:
        notes.append(f"{len(missing)} 个初步节没被模型归位，已挂到末尾「其他」")
        nodes.append(OutlineItem(
            title="其他", synthetic=True,
            children=[OutlineItem(title=plans[i].title, plans=[i], synthetic=False) for i in missing],
        ))
    for n in notes:
        log(n)
    return nodes


def _compact_prompt(chapter_name: str, plans: list[SectionPlan], agenda: Agenda | None) -> str:
    """短提示：模型第一次输出不合法时用，只留最必要的约束。"""
    lines = [f"章：{chapter_name}"]
    if agenda and agenda.topics:
        lines.append("主题（按教学顺序）：")
        lines += [f"- {t.title}" for t in agenda.topics]
    lines.append("小节（编号必须原样用）：")
    lines += [f"- [{i}] {p.title}" for i, p in enumerate(plans)]
    lines += [
        "",
        "把上面的大节组织成「第X节 …」→ 主题 → 小节：每个节对应**连续的一段**小节，按编号顺序，"
        '节之间不要交叉。只输出 JSON：{"nodes":[{title, plans:[int], children:[...]}]}',
    ]
    return "\n".join(lines)


async def build_outline(
    db: Session | None,
    chapter_name: str,
    plans: list[SectionPlan],
    agenda: Agenda | None,
    toc: list[TocEntry] | None = None,
    on_log=None,
) -> list[OutlineItem] | None:
    """章以下的骨架。没有课件目录页时返回 None（保持原来的两层结构，也不白花一次模型调用）。"""
    def log(msg: str) -> None:
        if on_log:
            on_log(msg)

    toc_titles = _toc_section_titles(toc)
    if not plans or not (agenda and agenda.topics):
        return None
    draft = _prune(_draft(plans, agenda) or []) or None
    attempts = [
        _prompt(chapter_name, plans, agenda, toc_titles),
        _compact_prompt(chapter_name, plans, agenda),
    ]

    got = None
    for i, prompt in enumerate(attempts):
        try:
            raw = await chat_json(db, "outline_group", OUTLINE_SYSTEM, prompt, _RawOutline, max_tokens=8192)
        except LLMError as e:
            log(f"结构骨架：第 {i + 1} 次归类失败（{str(e)[:100]}）")
            continue
        got = _validate(raw, plans, log)
        issue = _contiguity_issue(got, len(plans))
        if not issue:
            break
        log(f"结构骨架：{issue}，换一种说法重做")
        got = None
    if got is None:
        log("结构骨架：模型输出不可用，按目录页主题分块")
        return draft
    log("结构骨架：" + " / ".join(_render(got, plans)))
    return got


def _render(nodes: list[OutlineItem], plans: list[SectionPlan]) -> list[str]:
    """日志用的一行摘要：节标题（含几个小节）。"""
    out = []
    for n in nodes:
        cnt = len(n.plans) + sum(len(c.plans) + sum(len(x.plans) for x in c.children) for c in n.children)
        out.append(f"{n.title}({cnt})")
    return out


def plan_spans(plans: list[SectionPlan], slide_pages: list[int]) -> list[int]:
    """这一节的课件页落在哪些初步节里（下标升序）。

    对齐后的节与初步节不是一一对应：模型会把相邻的两个初步节并成一节、或把一节拆成两节，
    所以结果是 0 个、1 个或多个。入库时按它找这个节在结构骨架里的位置。
    """
    if not plans or not slide_pages:
        return []
    pages = set(slide_pages)
    return [i for i, p in enumerate(plans) if p.pages and pages & set(p.pages)]


def plan_lookup(plans: list[SectionPlan], slide_pages: list[int]) -> int:
    """对齐后的节落在哪个初步节（取首个）；一个都不落返回 -1。"""
    spans = plan_spans(plans, slide_pages)
    return spans[0] if spans else -1
