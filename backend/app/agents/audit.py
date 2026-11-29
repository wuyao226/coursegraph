"""语义审计 Agent（P1/P5，PLAN §4.3 第二层）：强模型、看独立证据、直改式修复。

护栏（PLAN 决策）：
- 审计员直接给出改写文本（省 worker 修复一跳）；
- 改写后的节点必须再过确定性闸门——改写不能绕过红线，重验失败则回退并**只标记该节点**待人工；
- 每次改写留变更日志（前后、理由、证据页码）；
- 分层覆盖：高风险节点（定义/带引文/高频考点/低相关转述）全量定向复核，其余扫漏点；
- 已在硬闸门失败的节点不送审（语义审计修不了硬错误），避免「一处出错、整节待确认」。
"""
import re
from collections.abc import Iterator

from sqlalchemy.orm import Session

from app.pipeline import gate
from app.schemas.pipeline import AlignedSection, AuditResult, MapNode, SectionMap, SlideCard, SourceRef
from app.services.llm import LLMError, chat_json, chat_vision

AUDIT_SYSTEM = (
    "你是语义审计员，对按节合成的知识导图子树做审查。证据只有两份：本节 PPT 页面文本与教材页原文。"
    "导图靠层次取胜：分类标签负责分组，知识点是一条完整的陈述或带属性的概念，细节逐层往下挂。审查四类问题：\n"
    "1) 对齐忠实度：节点内容是否与教材原文/slide 一致，有无编造、曲解；\n"
    "2) 准确性：定义、数值、分类、过程步骤的表述是否准确完整；\n"
    "3) 完整性：slide 与教材中的关键点是否有遗漏——漏掉的内容用 add 补在它该在的位置"
    "（parent_title 写它上位节点的标题：一条细节写所属知识点，一个独立知识点写所属分类标签）；\n"
    "4) 层次：上位说了「三类 / 四个方面」而下级数目对不上；多条信息挤在一个节点；有名字的概念和它的事实被揉成"
    "一句话（「法压壶：粉水一起浸泡约 4 分钟，然后压下滤网过滤」应是概念节点「法压壶」加两条事实子节点）；只有标题读不出内容的空壳节点"
    "（「主要」「功能多」）；概括性知识点没有任何下级展开。缺的下级用 add 补成节点（parent_title 写上位节点），"
    "挤在一起的用 rewrite 把标题改成名称或概括、再用 add 把各条内容补成它的下级，空壳用 rewrite 改写成能读懂的陈述，"
    "改不出来就 delete。\n"
    "教材讲到的机制细节、分类依据、参数、例子，要按层次并入对应位置，不要另起「教材补充」分支。"
    "补出来的内容必须有教材依据（evidence_page），不许自己发挥。\n"
    "处置方式：能依据证据修正的用 rewrite（输出修正后的完整标题；rewritten_content 留空——知识都写成节点，不写解释段落；"
    "标题不超过 40 字，一个节点只写一条信息）；"
    "毫无证据支持、对学习没有价值的节点（凭空出现的结论、『PPT 页面标题是…』这类页面元信息、『课件备注：…』『学习定位：…』"
    "『…（原文）』这类教学安排或备课提示）用 delete 删除；拿不准就不动。\n"
    "区分「编造」与「释义」：对课件/教材中已有术语和定义的同义转述、拆解与通俗解释属于正常释义，"
    "应当保留，不要把节点削成只剩术语；只有证据中完全不存在的结论、数字、机制、适用范围才删除。\n"
    "引号纪律（硬性，违反会被闸门整条回退）：「」只能用于逐字复制的证据原文；"
    "你自己的描述、概括、说明、举例一律不加「」。\n"
    "改写文本必须严格来自给定证据，禁止引入外部知识；"
    "evidence_page 必须是证据所在的教材物理页码且在本节区间内。"
    "没有问题就输出空 findings。只输出 JSON。"
)

_CHAPTER_RE = re.compile(r"(第[0-9一二三四五六七八九十百零〇两]+[章节讲单元])")


def parse_chapter_label(chapter_name: str) -> str:
    """「第3章 传输层」→「第3章」（溯源 chapter 字段的规范格式）。"""
    if m := _CHAPTER_RE.search(chapter_name or ""):
        return m.group(1)
    return (chapter_name or "").strip()[:10]


# 空壳节点：既不是分类标签，又只有一个泛泛的词、读不出说的是什么。
# 短本身不是问题——「球形」「抗体」「脂溶性高」「一次性给完糖」都是合格的细节节点，所以只认这些固定写法。
_VAGUE_TITLE = re.compile(
    r"^(?:主要|其他|其它|等等|注意事项?|说明|要点|重点|补充|拓展|延伸|举例|例子|此外|另外|相关|有关|具体|如下|上述)[。．.]?$"
)


def is_vague_statement(node: MapNode) -> bool:
    """只有标题、读不出内容的空壳节点（「主要」「功能多」）：送审计改写成能读懂的陈述或删除。"""
    if node.kind in ("group", "figure"):
        return False
    title = (node.title or "").strip()
    return len(title) <= 4 and bool(_VAGUE_TITLE.fullmatch(title))


def collect_high_risk(nodes: list[MapNode], needs_audit: list[str] | None, skip=None) -> list[str]:
    """高风险节点标题：定义 / 带直接引文 / 高频考点 / 低相关转述 / 读不出内容的空壳节点（needs_audit）。"""
    titles: list[str] = []
    need = set(needs_audit or [])
    skip = skip or set()

    def walk(n: MapNode) -> None:
        if n.title not in skip:
            if (
                n.kind == "definition"
                or n.priority == 1
                or is_vague_statement(n)
                or bool(gate.extract_quotes(f"{n.title} {n.content}"))
                or any(n.title in x or x in n.title for x in need)
            ):
                titles.append(n.title)
        for c in n.children:
            walk(c)

    for n in nodes:
        walk(n)
    return titles


def _tree_desc(nodes: list[MapNode], skip: set[str]) -> list[str]:
    lines: list[str] = []

    def desc(node: MapNode, depth: int) -> None:
        if node.title not in skip:
            lines.append(
                f"{'  ' * depth}- title: {node.title} | kind: {node.kind} | content: {node.content} | 溯源: "
                + ",".join(
                    f"ppt:{s.ppt_page}" if s.type == "ppt" else f"教材:{s.start_page}"
                    for s in node.sources
                )
            )
        for c in node.children:
            desc(c, depth + 1)

    for n in nodes:
        desc(n, 0)
    return lines


async def audit_section(
    db: Session,
    chapter_name: str,
    section: AlignedSection,
    sm: SectionMap,
    cards: list[SlideCard],
    textbook_text: str,
    needs_audit: list[str] | None = None,
    skip_titles: set[str] | None = None,
    slide_images: list | None = None,
) -> AuditResult:
    """对一节执行语义审计，返回结构化 findings（不在此应用）。skip_titles = 硬闸门失败节点，不送审。

    slide_images：本节 slide 的原始渲染图（PLAN §4.3「看原始 slide 图，不只读 worker 的 JSON」）。
    图上的文字、流程图标注、时序箭头都是证据——否则审计员会把来自图的内容误判为无依据。
    强模型支持看图时由强模型审图；否则退回视觉模型；带图调用失败再退回纯文本审计。
    """
    skip = set(skip_titles or set())
    # 单源模式：只有课件或只有教材时，另一路证据不存在，提示词里必须说清楚，
    # 否则审计员会以「教材没有依据」/「PPT 没有讲到」为由把正确内容删掉。
    has_slides = bool(cards)
    has_textbook = bool(textbook_text.strip())
    # 演讲者备注也是证据（老师常把「必考」写在备注里，实测中审计员因看不到备注而误删了必考标注）
    slides_txt = "\n".join(
        f"[P{c.page}] {c.title}｜{'；'.join(c.bullets[:6])}" + (f"｜备注：{c.notes[:200]}" if c.notes else "")
        for c in cards
    )
    focus = collect_high_risk(sm.nodes, needs_audit, skip)
    ranges = []
    if has_textbook:
        ranges.append(f"教材 P{section.textbook_start}-P{section.textbook_end}")
    if has_slides:
        ranges.append(f"PPT P{min(section.slide_pages)}-P{max(section.slide_pages)}")
    user = (
        f"章：{chapter_name}｜节：{section.title}" + (f"（{'；'.join(ranges)}）" if ranges else "") + "\n\n"
        "## 合成导图子树\n" + "\n".join(_tree_desc(sm.nodes, skip)) + "\n\n"
    )
    if has_slides:
        user += f"## 本节 PPT 页面（漏点审查依据）\n{slides_txt}\n\n"
    if has_textbook:
        user += f"## 本节教材原文（忠实性审查依据，含 [PAGE N] 锚点）\n{textbook_text[:45000]}\n"
    if not has_textbook:
        user += (
            "\n## 本节没有教材原文\n"
            "- 证据只有上面的课件页（含备注）：不要以「教材没有依据」为由删改节点，也不要给节点补教材页码或教材来源；\n"
            "- 不要输出 action=add（没有教材页码可作为补点的证据）。\n"
        )
    if not has_slides:
        user += (
            "\n## 本节没有课件页\n"
            "- 证据只有教材原文：只依据教材审查，不要要求 PPT 页码或 PPT 来源。\n"
        )
    if focus:
        user += "\n## 定向复核节点（高风险：定义/引文/高频考点/低相关转述，必须逐个审查）\n- " + "\n- ".join(focus[:30]) + "\n"
    if skip:
        # 待确认节点不出现在上面的子树里。不说明的话审计员会以为这些内容漏了，再补一遍（实测出现过重复节点）
        user += (
            "\n## 以下节点没通过校验、暂不送审（它们仍然在树上，**不要**为相同的内容补点）\n- "
            + "\n- ".join(sorted(skip)[:20]) + "\n"
        )
    user += (
        "\n输出 JSON：{\"findings\": [{node_title(被处置节点标题，原样复制；add 时留空), "
        "action:'rewrite'|'add'|'delete', issue, rewritten_title(改写后的标题；add 时就是新节点的标题，必填——"
        "一条事实一句话，不超过 40 字), rewritten_content(留空), reason, "
        "evidence_page:int, parent_title(add 时写它该挂在哪个节点下面：原样写那个节点的标题)}]}。"
    )
    if slide_images:
        from app.core.config import settings as env_settings

        with_images = (
            f"随附 {len(slide_images)} 张本节 slide 的原始渲染图（按页序）。图中的文字、流程图标注、"
            "箭头与时序同样是证据：节点里来自图的内容不算无依据。但「」里只能逐字引用上面给出的课件文字"
            "或教材原文——校验只比对文字，图里的标注请用自己的话转述，不要加「」。\n\n" + user
        )
        try:
            return await chat_vision(
                db, "audit", AUDIT_SYSTEM, with_images, slide_images, AuditResult, max_tokens=8192,
                tier="strong" if env_settings.strong_supports_vision else "vision",
            )
        except LLMError:  # 带图调用失败（模型不支持图片等）→ 退回纯文本审计，不让该节漏审
            pass
    return await chat_json(db, "audit", AUDIT_SYSTEM, user, AuditResult, max_tokens=8192)


# ---------- 直改应用（纯逻辑，可单测） ----------

def _find_with_holder(nodes: list[MapNode], title: str, skip: set[str]) -> tuple[MapNode, list[MapNode]] | None:
    """按标题定位节点及其所在列表：先精确匹配，再前缀/包含匹配（避免短标题抢先命中）。"""

    def walk(lst: list[MapNode], exact: bool) -> tuple[MapNode, list[MapNode]] | None:
        for n in lst:
            if n.title not in skip and title and (n.title == title if exact else (title in n.title or n.title in title)):
                return n, lst
        for n in lst:
            if n.title not in skip and (hit := walk(n.children, exact)):
                return hit
        return None

    return walk(nodes, True) or walk(nodes, False)


def _find_node(nodes: list[MapNode], title: str, skip: set[str]) -> MapNode | None:
    return hit[0] if (hit := _find_with_holder(nodes, title, skip)) else None


def _find_all(nodes: list[MapNode], title: str, renamed: dict[str, str], skip: set[str]) -> list[MapNode]:
    """标题完全相同的全部节点（先上层后下层）；一个都没有时退回原来的模糊定位。

    层次导图里同一节会有同名节点（UDP 和 TCP 下各有一个「通信方式」）。审计员是按标题指节点的，
    只认树里靠前的那个会把改写落到错的节点上。renamed：本轮已被改写过的节点（旧标题 → 新标题）。
    """
    title = renamed.get(title, title)
    out: list[MapNode] = []

    def walk(lst: list[MapNode]) -> None:
        for n in lst:
            if n.title == title and n.title not in skip:
                out.append(n)
            walk(n.children)

    walk(nodes)
    if not out:
        hit = _find_node(nodes, title, skip)
        out = [hit] if hit else []
    return out


_META_PREFIX = re.compile(r"^(?:考点拓展|拓展|补充|说明|要点|注意)[：:]\s*")
_TITLE_NOISE = re.compile(r"[\s：:，,。.、（）()\-—·\[\]/+＝=→]+")


def _bigrams(s: str) -> set[str]:
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _near_duplicate(a: str, b: str) -> bool:
    """两个标题是不是在说同一件事：去掉标点后的字符二元组，较短一方有六成以上出现在另一方里。"""
    ba, bb = _bigrams(_TITLE_NOISE.sub("", a or "")), _bigrams(_TITLE_NOISE.sub("", b or ""))
    if not ba or not bb:
        return False
    return len(ba & bb) / min(len(ba), len(bb)) >= 0.6


def most_related_point(nodes: list[MapNode], title: str, min_shared: int = 2) -> MapNode | None:
    """补点该归到哪个知识点/分类标签下面：整棵子树里（任意深度）与它最相关的那个。

    先比节点**自己的标题**与补点共享多少字符二元组，再比连同子节点标题的共享数：
    分类标签的子节点标题合起来一定比其中任何一个知识点「沾」得多，只按总量比的话补点永远挂到标签上、
    而不是它该在的那个知识点下面（「UDP 首部长度字段」应归「UDP 首部格式」，不是「UDP首部」）。
    连同子节点一起算的共享数用于兜底：知识点自己的标题很概括时（「TCP 报文段首部格式」），
    补点可能与它的子节点同题。共享太少就返回 None——宁可让补点留在节这一层，也不硬塞到不相干的节点下面。
    """
    key = _bigrams(_TITLE_NOISE.sub("", _META_PREFIX.sub("", title)))
    best, best_key = None, (0, 0, -1)
    for n, depth in _knowledge_holders(nodes):
        own = len(key & _bigrams(_TITLE_NOISE.sub("", n.title)))
        with_children = len(key & _bigrams(_TITLE_NOISE.sub("", n.title + "".join(c.title for c in n.children))))
        if with_children >= min_shared and (own, with_children, depth) > best_key:
            best, best_key = n, (own, with_children, depth)
    return best


def _knowledge_holders(nodes: list[MapNode], depth: int = 1) -> Iterator[tuple[MapNode, int]]:
    """子树里的知识点与分类标签（先上层后下层）及其深度：补点的候选挂载位置。"""
    for n in nodes:
        if n.kind in ("point", "group"):
            yield n, depth
        yield from _knowledge_holders(n.children, depth + 1)


def apply_findings(
    sm: SectionMap,
    findings,
    chapter_label: str,
    section: AlignedSection,
    valid_ppt_pages: set[int],
    total_textbook_pages: int,
    textbook_text: str,
    tb_pages_by_page: dict[int, str] | None = None,
    section_tb_range: tuple[int, int] | None = None,
    skip_titles: set[str] | None = None,
    ppt_text_by_page: dict[int, str] | None = None,
) -> tuple[SectionMap, list[dict], list[dict]]:
    """应用审计处置（改写/补点/删除）。返回 (新子树, 变更日志, 未应用项)；未应用项带 flag=True 的需标待人工。

    先改写、再补点、最后删除（各类内部保持审计员给出的顺序）：补点要挂到的上位节点可能刚被改写过，
    得等它改完名再找；被删掉的节点不该再往下面挂东西。
    """
    skip = set(skip_titles or set())
    logs: list[dict] = []
    pending: list[dict] = []
    first_slide = min(section.slide_pages) if section.slide_pages else None
    renamed: dict[str, str] = {}       # 改写过的节点：旧标题 → 新标题（补点可能还用旧标题指它）
    order = {"rewrite": 0, "add": 1, "delete": 2}

    def _valid(node: MapNode) -> list[str]:
        return gate.node_errors(node, valid_ppt_pages, total_textbook_pages, textbook_text,
                                tb_pages_by_page, section_tb_range, ppt_text_by_page)

    def _find(title: str) -> MapNode | None:
        return _find_node(sm.nodes, renamed.get(title, title), skip)

    for f in sorted(findings, key=lambda f: order.get(f.action, 9)):
        if f.action == "delete":
            hit = _find_with_holder(sm.nodes, f.node_title, skip)
            if hit is None:
                pending.append({"node_title": f.node_title, "issue": f.issue,
                                "detail": "未找到被审节点", "flag": False})
                continue
            node, holder = hit
            holder.remove(node)
            logs.append({
                "action": "delete", "node_title": node.title,
                "before_title": node.title, "before_content": node.content,
                "after_title": "", "after_content": "",
                "reason": f.reason or f.issue, "evidence_pages": str(f.evidence_page or ""),
            })
        elif f.action == "rewrite":
            # 同一节里可能有同名节点（UDP 和 TCP 下各有一个「通信方式」）：审计员是按标题指的，未必是树里靠前的那个。
            # 逐个试，改写在哪个节点上能过闸门就落在哪个上；全都过不了才回退，并且只标第一个同名节点
            hits = _find_all(sm.nodes, f.node_title, renamed, skip)
            if not hits:
                pending.append({"node_title": f.node_title, "issue": f.issue,
                                "detail": "未找到被审节点", "flag": False})
                continue
            new_title = f.rewritten_title.strip()[: gate.TITLE_HARD_CEILING]
            new_content = f.rewritten_content.strip()[: gate.MAX_CONTENT_LEN]
            applied, before_applied, last_errs = None, ("", ""), []
            for cand in hits:
                before = (cand.title, cand.content)
                # 不按闸门上限硬截：截出来的是半句话。超过上限的改写交给闸门校验去拒绝、换下一个同名节点
                cand.title = new_title or cand.title
                cand.content = new_content
                errs = _valid(cand)  # 改写必须再过确定性闸门
                if not errs:
                    applied, before_applied = cand, before
                    break
                cand.title, cand.content = before
                last_errs = errs
            if applied is None:
                first = hits[0]
                pending.append({"node": first, "node_title": first.title, "issue": f.issue, "flag": True,
                                "detail": "审计改写未过闸门，已回退：" + "；".join(last_errs[:3])})
                continue
            renamed[f.node_title] = applied.title
            logs.append({
                "action": "rewrite", "node_title": before_applied[0],
                "before_title": before_applied[0], "before_content": before_applied[1],
                "after_title": applied.title, "after_content": applied.content,
                "reason": f.reason or f.issue, "evidence_pages": str(f.evidence_page or ""),
            })
        elif f.action == "add":
            if total_textbook_pages <= 0:   # 只有课件：补点没有教材页码可作证据，审计提示词也已要求不要 add
                pending.append({"node_title": f.rewritten_title[:60], "issue": f.issue, "flag": False,
                                "detail": "本节没有教材证据，审计补点已忽略（只有课件的节不补教材来源节点）"})
                continue
            page = f.evidence_page
            in_range = page is not None and 1 <= page <= total_textbook_pages and (
                section_tb_range is None or section_tb_range[0] <= page <= section_tb_range[1]
            )
            if not in_range:
                pending.append({"node_title": f.rewritten_title[:60], "issue": f.issue, "flag": False,
                                "detail": "补点缺有效证据页码（须在本节教材区间内）"})
                continue
            sources = [SourceRef(type="textbook", chapter=chapter_label, start_page=page)]
            if first_slide is not None:
                sources.append(SourceRef(type="ppt", ppt_page=first_slide))
            # 审计员偶尔把事实写进 rewritten_content、标题留空。层次导图里节点就是那条事实本身，
            # 不能用「补充要点」这类占位名顶上（实测最终一轮留下两个空壳节点）：有内容就拿内容当标题
            title = f.rewritten_title.strip() or f.rewritten_content.strip()
            if not title:
                pending.append({"node_title": "", "issue": f.issue, "flag": False,
                                "detail": "补点没有写出内容，已忽略"})
                continue
            new_node = MapNode(
                title=title[: gate.TITLE_HARD_CEILING],
                kind="extension",
                sources=sources,
            )
            if parts := gate.split_packed_title(new_node.title):   # 补点也挤了几条信息：和合成结果一样拆开
                new_node.title, clauses = parts
                new_node.children = [MapNode(title=c, kind="extension", sources=[s.model_copy() for s in sources])
                                     for c in clauses]
            if errs := _valid(new_node):
                pending.append({"node_title": new_node.title, "issue": f.issue, "flag": False,
                                "detail": "补点未过闸门：" + "；".join(errs[:3])})
                continue
            if gate.is_meta_title(new_node.title):  # 「学习定位：…」这类备课提示不是知识
                pending.append({"node_title": new_node.title, "issue": f.issue, "flag": False,
                                "detail": "补点属于教学安排或元信息节点，已忽略"})
                continue
            # 待确认节点不在审计员的视野里（硬错误不送审），审计员会以为内容漏了再补一遍——
            # 实测第一轮里「第二次握手」因此出现两次。和待确认节点说的是同一件事的补点不要
            dup = next((s for s in skip if _near_duplicate(new_node.title, s)), None)
            if dup is not None:
                pending.append({"node_title": new_node.title, "issue": f.issue, "flag": False,
                                "detail": f"补点与待确认节点「{dup[:24]}」说的是同一件事，已忽略"})
                continue
            # 补点按层次归位：审计员指明了上位节点就挂那里（图节点下面只放图的内容，不挂）；
            # 没指明就找最相关的知识点/分类标签；都找不到才留在节这一层
            parent = _find(f.parent_title) if f.parent_title else None
            if parent is not None and parent.kind == "figure":
                parent = None
            if parent is None:
                parent = most_related_point(sm.nodes, new_node.title)
            if parent is not None:
                if len(parent.children) >= gate.MAX_CHILDREN:
                    pending.append({"node_title": new_node.title, "issue": f.issue, "flag": False,
                                    "detail": f"补点未安置：「{parent.title[:20]}」的子节点已满"})
                    continue
                # 挂在分类标签下的是一条独立的知识点；挂在知识点下面的是它的细节
                new_node.kind = "point" if parent.kind == "group" else "extension"
                parent.children.append(new_node)
            elif len(sm.nodes) < gate.MAX_CHILDREN:
                new_node.kind = "point"
                sm.nodes.append(new_node)
            else:
                pending.append({"node_title": new_node.title, "issue": f.issue, "flag": False,
                                "detail": "补点未安置：本节知识点已满"})
                continue
            logs.append({
                "action": "add", "node_title": new_node.title,
                "before_title": "", "before_content": "",
                "after_title": new_node.title, "after_content": new_node.content,
                "reason": f.reason or f.issue, "evidence_pages": str(page),
            })
    return sm, logs, pending
