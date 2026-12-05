"""确定性闸门（阶段⑤，PLAN §4.3 第一层）：代码校验，零成本全量，硬阻塞。

检查项：
- 溯源纯度：渲染串必须匹配 SOURCE_PATTERN（红线3 可执行化）
- 证据边界（P5）：ppt_page ∈ 本节 slide 页；教材页码 ∈ 本节对齐区间——
  合成 worker 只见过这些页，区间外的页码必是编造或凭记忆
- 引文属实：节点里「」内的直接引用，必须是该节点**自身引用的教材页**原文的子串
- 转述相关度：无引文时，节点文本的字符二元组在证据原文中的覆盖率过低 → 不阻塞，
  交语义审计定向复核
- 结构限制（层次感导图，PLAN §十.2）：单层子节点 ≤ 12；一个节点只写一条信息（标题 ≤ 40 字，
  分类标签 ≤ 20 字）；分类标签至少 2 个子节点；节以下最多 8 层

长度线参考用户手做的导图（节以下 157 个节点）：59% 的标题不超过 8 字，九成不超过 22 字，最长的 42 字。
"""
import re

from app.schemas.pipeline import SOURCE_PATTERN, MapNode, SourceRef, render_sources

MAX_CHILDREN = 12
MAX_TITLE_LEN = 40            # 知识陈述 / 细节 / 图名的硬上限：超过又拆不开才判不合格、回炉
MAX_GROUP_TITLE_LEN = 20      # 分类标签：只写方面名
SPLIT_TITLE_LEN = 30          # 超过这个长度的标题先由代码在句读处拆成「上位 + 子句」（见 split_packed_title）
TITLE_HARD_CEILING = 90       # 兜底截断线：auto_fix 只截这个长度以上的；40~90 之间且拆不开的留给闸门报错回炉
MAX_CONTENT_LEN = 500
MAX_DEPTH = 8                 # 节以下的最大层数（参考用户手做的导图：最深 7 层）
GROUP_MIN_CHILDREN = 2        # 分类标签至少要有两个并列的子节点，只有一条内容时标签是多余的一层
PARAPHRASE_COVERAGE_THRESHOLD = 0.20   # 低于此值的转述交语义审计复核
_MIN_PARAPHRASE_LEN = 20

# 中英文引号对，用于提取「直接引用」片段
_QUOTE_PAIRS = [("「", "」"), ("“", "”"), ("\"", "\"")]
_WS = re.compile(r"\s+")
_PREFIX = re.compile(r"^(核心定义|定义|分步拆解|考点拓展|拓展|为什么|补充|说明|要点)[：:]\s*")


def extract_quotes(text: str) -> list[str]:
    """提取成对引号内的直接引用片段（≥6 字才算有效引文，避免普通词带引号）。"""
    quotes: list[str] = []
    for a, b in _QUOTE_PAIRS:
        start = 0
        while True:
            i = text.find(a, start)
            if i == -1:
                break
            j = text.find(b, i + 1)
            if j == -1:
                break
            frag = text[i + 1 : j]
            if len(frag) >= 6:
                quotes.append(frag)
            start = j + 1
    return quotes


def _norm(text: str) -> str:
    return _WS.sub("", text)


# 引文比对只忽略标点：词语必须逐字一致，但「seq=w，ack」与「seq=w、ack」这种标点差异不算编造
_PUNCT = re.compile(r"[\s，。；：、,.;:!?！？（）()「」『』“”\"'《》【】\[\]—–·…]+")


def _norm_quote(text: str) -> str:
    return _PUNCT.sub("", text)


def _bigrams(s: str) -> set[str]:
    return {s[i : i + 2] for i in range(len(s) - 1)}


def paraphrase_coverage(text: str, evidence: str) -> float:
    """text 的字符二元组有多大比例出现在 evidence 中（与文本长度无关的转述相关度）。"""
    bg = _bigrams(text)
    if not bg:
        return 1.0
    return len(bg & _bigrams(evidence)) / len(bg)


def node_evidence_text(
    node: MapNode,
    textbook_text: str,
    tb_pages_by_page: dict[int, str] | None,
    ppt_text_by_page: dict[int, str] | None = None,
) -> str:
    """该节点自己引用的证据原文：引用的课件页文本 + 引用的教材页文本。

    引文可以出自课件也可以出自教材，但必须是节点自己引用的那几页的原文；
    都取不到时退回整节教材文本（旧口径）。
    """
    parts: list[str] = []
    for src in node.sources:
        if src.type == "ppt" and ppt_text_by_page and src.ppt_page in ppt_text_by_page:
            parts.append(ppt_text_by_page[src.ppt_page])
    if tb_pages_by_page:
        for src in node.sources:
            if src.type == "textbook" and src.start_page:
                for p in range(src.start_page, (src.end_page or src.start_page) + 1):
                    if p in tb_pages_by_page:
                        parts.append(tb_pages_by_page[p])
    return "".join(parts) or textbook_text


def check_citations(
    node: MapNode,
    textbook_text: str,
    where: str,
    tb_pages_by_page: dict[int, str] | None = None,
    ppt_text_by_page: dict[int, str] | None = None,
) -> tuple[list[str], bool]:
    """引文属实校验（引文须是节点所引课件页/教材页的原文子串）。返回 (硬错误, 是否需审计复核转述)。"""
    errors: list[str] = []
    evidence = node_evidence_text(node, textbook_text, tb_pages_by_page, ppt_text_by_page)
    if not evidence:
        return errors, False
    norm_ev = _norm(evidence)
    norm_ev_quote = _norm_quote(evidence)
    body = f"{node.title} {node.content}"
    quotes = extract_quotes(body)
    for q in quotes:
        if _norm_quote(q) not in norm_ev_quote:
            errors.append(f"[{where}] 引文不属实：「{q[:30]}…」未见于所引课件页/教材页原文")

    has_tb_source = any(s.type == "textbook" for s in node.sources)
    text = _norm(_PREFIX.sub("", node.title) + node.content)
    if quotes or not has_tb_source or len(text) < _MIN_PARAPHRASE_LEN:
        return errors, False
    if paraphrase_coverage(text, norm_ev) < PARAPHRASE_COVERAGE_THRESHOLD:
        return errors, True
    return errors, False


def normalize_chapter_labels(nodes: list[MapNode], label: str) -> None:
    """教材来源的章节标注由代码按目录树统一回填（模型不必也不该自己猜）。"""
    for n in nodes:
        for s in n.sources:
            if s.type == "textbook" and label:
                s.chapter = label
        normalize_chapter_labels(n.children, label)


def _validate_source(
    s: SourceRef,
    valid_ppt_pages: set[int],
    total_textbook_pages: int,
    where: str,
    section_tb_range: tuple[int, int] | None = None,
) -> str | None:
    if s.type == "ppt":
        if not valid_ppt_pages:
            return f"[{where}] 本节没有课件页（未上传课件），不能使用 PPT 来源"
        if s.ppt_page not in valid_ppt_pages:
            return f"[{where}] PPT 页码不在本节范围内：P{s.ppt_page}"
    if s.type == "textbook":
        if total_textbook_pages <= 0:
            return f"[{where}] 本节没有教材证据（未上传教材），不能使用教材来源"
        if not (1 <= s.start_page <= total_textbook_pages):
            return f"[{where}] 教材页码越界：P{s.start_page}"
        if s.end_page is not None and not (s.start_page <= s.end_page <= total_textbook_pages):
            return f"[{where}] 教材页码区间非法：P{s.start_page}-P{s.end_page}"
        if section_tb_range:
            a, b = section_tb_range
            end = s.end_page or s.start_page
            if not (a <= s.start_page <= end <= b):
                return f"[{where}] 教材页码 P{s.start_page}{'-' + str(s.end_page) if s.end_page else ''} 不在本节证据区间 P{a}-P{b}"
    return None


def _own_errors(
    node: MapNode,
    here: str,
    valid_ppt_pages: set[int],
    total_textbook_pages: int,
    textbook_text: str,
    needs_audit: list[str] | None,
    tb_pages_by_page: dict[int, str] | None,
    section_tb_range: tuple[int, int] | None,
    ppt_text_by_page: dict[int, str] | None = None,
) -> list[str]:
    errors: list[str] = []
    title_limit = MAX_GROUP_TITLE_LEN if node.kind == "group" else MAX_TITLE_LEN
    if len(node.title) > title_limit:
        errors.append(
            f"[{here}] 标题超长（{len(node.title)}>{title_limit}）：一个节点只写一条信息，其余内容拆成子节点"
        )
    # 图的形态（对照用户手做的导图：首选「概念 → 纯图子节点」，图是补充不是替代）
    if node.kind == "figure" and not node.image_ref:
        errors.append(f"[{here}] 图节点没有选 image_ref：只能从本节图资产清单里选，没有合适的图就不要建图节点")
    elif node.kind != "figure" and not (node.title or "").strip():
        errors.append(f"[{here}] 节点没有标题（只有带 image_ref 的纯图子节点可以不写标题）")
    if len(node.content) > MAX_CONTENT_LEN:
        errors.append(f"[{here}] 内容超长（{len(node.content)}>{MAX_CONTENT_LEN}）")
    if len(node.children) > MAX_CHILDREN:
        errors.append(f"[{here}] 子节点过多（{len(node.children)}>{MAX_CHILDREN}）")
    if node.kind == "group" and len(node.children) < GROUP_MIN_CHILDREN:
        errors.append(
            f"[{here}] 分类标签只有 {len(node.children)} 个子节点（至少 {GROUP_MIN_CHILDREN} 个；"
            "只有一条内容时不要单独设标签，直接写在上位节点下）"
        )

    if not SOURCE_PATTERN.match(render_sources(node.sources)):
        errors.append(f"[{here}] 溯源格式不纯：{render_sources(node.sources)}")
    for s in node.sources:
        if err := _validate_source(s, valid_ppt_pages, total_textbook_pages, here, section_tb_range):
            errors.append(err)

    cite_errors, need_review = check_citations(node, textbook_text, here, tb_pages_by_page, ppt_text_by_page)
    errors.extend(cite_errors)
    if need_review and needs_audit is not None:
        needs_audit.append(here)
    return errors


def node_errors(
    node: MapNode,
    valid_ppt_pages: set[int],
    total_textbook_pages: int,
    textbook_text: str = "",
    tb_pages_by_page: dict[int, str] | None = None,
    section_tb_range: tuple[int, int] | None = None,
    ppt_text_by_page: dict[int, str] | None = None,
) -> list[str]:
    """只校验该节点自身（不含子孙），用于节点级待确认标记与 gate_errors 回写。"""
    return _own_errors(
        node, node.title, valid_ppt_pages, total_textbook_pages, textbook_text,
        None, tb_pages_by_page, section_tb_range, ppt_text_by_page,
    )


def bare_image_has_no_concept_parent(child_kind: str, child_title: str,
                                     parent_kind: str | None, parent_title: str) -> bool:
    """纯图子节点（没有标题的 figure）是不是没挂在带标题的概念之下——图是补充，不能没有文字上下文。
    parent_kind 为 None 表示直接挂在节下面。闸门的回炉信息和入库后的全量终检（quality/final_check.py）
    共用这一条判定：两处各写一份时，终检漏掉了「直接挂在节根下」这一种。"""
    return child_kind == "figure" and not (child_title or "").strip() and (
        parent_kind is None or parent_kind == "figure" or not (parent_title or "").strip()
    )


def _bare_image_error(child: MapNode, parent: MapNode | None) -> str | None:
    """回炉信息：纯图子节点挂错了位置时说清错在哪（判定见 bare_image_has_no_concept_parent）。"""
    if not bare_image_has_no_concept_parent(
        child.kind, child.title, parent.kind if parent else None, parent.title if parent else ""
    ):
        return None
    if parent is None:
        return "纯图节点不能直接挂在节下面：挂在它所解释的概念节点之下"
    return "纯图节点必须挂在带标题的概念之下（不能挂在另一个图节点或没有标题的节点下）"


def validate_node(
    node: MapNode,
    valid_ppt_pages: set[int],
    total_textbook_pages: int,
    path: str = "",
    textbook_text: str = "",
    needs_audit: list[str] | None = None,
    tb_pages_by_page: dict[int, str] | None = None,
    section_tb_range: tuple[int, int] | None = None,
    ppt_text_by_page: dict[int, str] | None = None,
    depth: int = 1,
) -> list[str]:
    errors: list[str] = []
    here = path or node.title
    if depth > MAX_DEPTH:
        errors.append(f"[{here}] 层级过深（节以下第 {depth} 层 > {MAX_DEPTH}）")
    errors.extend(_own_errors(
        node, here, valid_ppt_pages, total_textbook_pages, textbook_text,
        needs_audit, tb_pages_by_page, section_tb_range, ppt_text_by_page,
    ))
    for i, child in enumerate(node.children):
        if msg := _bare_image_error(child, node):
            errors.append(f"[{here}/{i + 1}.{child.title or '图'}] {msg}")
        errors.extend(validate_node(
            child, valid_ppt_pages, total_textbook_pages, f"{here}/{i + 1}.{child.title}",
            textbook_text, needs_audit, tb_pages_by_page, section_tb_range, ppt_text_by_page, depth + 1,
        ))
    return errors


def validate_section_map(
    nodes: list[MapNode],
    valid_ppt_pages: set[int],
    total_textbook_pages: int,
    textbook_text: str = "",
    needs_audit: list[str] | None = None,
    tb_pages_by_page: dict[int, str] | None = None,
    section_tb_range: tuple[int, int] | None = None,
    ppt_text_by_page: dict[int, str] | None = None,
    require_textbook_source: bool = False,
) -> list[str]:
    """校验一节的合成子树，返回全部错误（空列表 = 通过）。

    require_textbook_source：本节教材区间内有文字时，每个顶层知识点必须带教材来源——
    「PPT 骨架 + 教材血肉」是产品核心承诺，不能靠模型自觉（实测同一输入有时不带教材来源）。
    """
    errors: list[str] = []
    if len(nodes) > MAX_CHILDREN:
        errors.append(f"[节根] 知识点过多（{len(nodes)}>{MAX_CHILDREN}）")
    for i, n in enumerate(nodes):
        if msg := _bare_image_error(n, None):
            errors.append(f"[{i + 1}.{n.title or '图'}] {msg}")
        if require_textbook_source and (msg := _missing_textbook_source(n, section_tb_range)):
            errors.append(f"[{i + 1}.{n.title}] {msg}")
        errors.extend(validate_node(
            n, valid_ppt_pages, total_textbook_pages, f"{i + 1}.{n.title}",
            textbook_text, needs_audit, tb_pages_by_page, section_tb_range, ppt_text_by_page,
        ))
    return errors


def _missing_textbook_source(n: MapNode, section_tb_range: tuple[int, int] | None) -> str | None:
    if n.kind != "point" or any(s.type == "textbook" for s in n.sources):
        return None
    rng = f"P{section_tb_range[0]}-P{section_tb_range[1]}" if section_tb_range else "对应页"
    return f"知识点缺少教材来源（本节已对齐教材 {rng}，须至少引用其中一页作为 textbook 来源）"


def collect_node_errors(
    nodes: list[MapNode],
    valid_ppt_pages: set[int],
    total_textbook_pages: int,
    textbook_text: str = "",
    tb_pages_by_page: dict[int, str] | None = None,
    section_tb_range: tuple[int, int] | None = None,
    ppt_text_by_page: dict[int, str] | None = None,
    require_textbook_source: bool = False,
) -> dict[int, list[str]]:
    """按**节点**收集各自的闸门错误（节点级待确认标记）：{id(节点): [错误…]}。

    键是节点对象本身（id），不是标题：层次导图里同一节会有同名节点（UDP 和 TCP 下各有一个「通信方式」），
    按标题挂错误会让一个节点的错连坐到它的同名节点上（实测一次落错的审计改写让三个节点和整节都被标了待确认）。
    """
    by_node: dict[int, list[str]] = {}

    def walk(n: MapNode, parent: MapNode | None) -> None:
        if msg := _bare_image_error(n, parent):
            by_node.setdefault(id(n), []).append(msg)
        if errs := node_errors(n, valid_ppt_pages, total_textbook_pages, textbook_text,
                               tb_pages_by_page, section_tb_range, ppt_text_by_page):
            by_node.setdefault(id(n), []).extend(errs)
        for c in n.children:
            walk(c, n)

    for n in nodes:
        if require_textbook_source and (msg := _missing_textbook_source(n, section_tb_range)):
            by_node.setdefault(id(n), []).append(msg)
        walk(n, None)
    return by_node


def flagged_titles(nodes: list[MapNode], by_node: dict[int, list[str]]) -> set[str]:
    """出错节点的标题（送给审计员的「暂不送审」清单是按标题写的）。"""
    out: set[str] = set()

    def walk(n: MapNode) -> None:
        if id(n) in by_node:
            out.add(n.title)
        for c in n.children:
            walk(c)

    for n in nodes:
        walk(n)
    return out


def normalize_kinds(nodes: list[MapNode]) -> int:
    """definition / steps 归一为 point：定义和过程都是知识点，可抽查、计入掌握度
    （新合成只输出 group / point / extension / figure，这里兜住模型不听话的情况）。

    嵌套的 point 保持不变——层次导图里知识点可以在任意深度（概念下面挂属性，属性下面还能再分）。
    返回修正数。
    """
    fixed = 0

    def walk(n: MapNode) -> None:
        nonlocal fixed
        for c in n.children:
            if c.kind in ("definition", "steps"):
                c.kind = "point"
                fixed += 1
            walk(c)

    for n in nodes:
        walk(n)
    return fixed


def collapse_thin_groups(nodes: list[MapNode]) -> int:
    """去掉不成立的三级结构（就地修改）：分类标签没有子节点 → 整个删掉；
    只有 1 个子节点 → 用那个子节点顶替它（只装一条内容的标签是多余的一层）。

    提示词要求标签至少两个子节点，但模型不总是照做；与其为这个回炉一轮，不如代码直接收拢。
    返回去掉的标签数。
    """
    removed = 0
    kept: list[MapNode] = []
    for n in nodes:
        if n.kind == "group":
            removed += collapse_thin_groups(n.children)
            if not n.children:
                removed += 1
                continue
            if len(n.children) == 1:
                removed += 1
                kept.append(n.children[0])
                continue
        else:
            removed += collapse_thin_groups(n.children)
        kept.append(n)
    nodes[:] = kept
    return removed


# 「名称：内容」里的名称：2~14 个字，中间没有句读
_NAME_COLON = re.compile(r"^(?P<name>[^：:，；。]{2,14}?)(?P<colon>：|:)(?P<rest>.{5,})$")
_CLAUSE = re.compile(r"[，；;]")      # 子句边界。「、」不算：「FIN=1、ACK=1、seq=w」是同一条事实里的并列项
# 这些词后面的冒号不是「名称：内容」——拿它们当节点标题什么也说明不了
_NOT_A_NAME = {
    "也就是说", "换句话说", "例如", "比如", "注意", "注意事项", "说明", "补充", "总结", "此外", "另外",
    "同时", "因为", "所以", "但是", "而且", "并且", "具体", "如下", "包括", "包含", "主要有", "分为",
}


def split_packed_title(title: str, limit: int = SPLIT_TITLE_LEN) -> tuple[str, list[str]] | None:
    """「一个节点里挤了不止一条信息」的标题 → (留在节点上的标题, 拆出去的子句)；不需要或拆不了返回 None。

    只在句读处拆，不改动任何文字（溯源、引文校验的结果都不变）：
    - 「名称：内容」：名称是概念或属性，内容是它的事实——名称留作节点，内容按子句拆成下级节点。
      「源端口：需要对方回信时选用，不需要时置为全 0」→「源端口」+ 两条。内容只有一个子句且整体不长时不动。
    - 没有名称的过长标题（> limit 字）：第一个分句留作节点，其余分句作为它的细化。
      「把应用程序交下来的数据看成无结构的字节流，并不关心应用层的报文边界」→ 前半句 + 后半句。

    为什么用代码拆而不是回炉：实测第一轮里「名称：一串事实」式标题超过 60 字后被标待确认，
    审计员看不到它们、又补了一遍同样的内容，结果一个知识点出现两次。拆开既缩短了标题、多出一层，
    又不会留下待确认的洞。
    """
    t = (title or "").strip()
    m = _NAME_COLON.match(t)
    if m and m.group("name").strip() not in _NOT_A_NAME:
        name, rest = m.group("name").strip(), m.group("rest").strip()
        if not (m.group("colon") == ":" and (name[-1].isdigit() or rest[0].isdigit())):   # 「比例 1:2」不是名称
            parts = _clauses(rest)
            if parts and (len(parts) >= 2 or len(t) > limit):
                return name, parts
            return None
    if len(t) <= limit:
        return None
    parts = _clauses(t)
    if len(parts) < 2 or not parts[0]:
        return None
    return parts[0], parts[1:]


def _clauses(text: str) -> list[str]:
    return [c for c in (p.strip(" 。") for p in _CLAUSE.split(text)) if c]


def drop_repeated_children(nodes: list[MapNode]) -> int:
    """删掉只是重复上级名字的子节点（「可用窗口 → 可用窗口」），它不增加任何信息，同级兄弟已经写出了内容。
    只删没有下级的；带着下级的保留（它可能是同名概念的一层展开）。返回删除数。"""
    removed = 0
    for n in nodes:
        kept: list[MapNode] = []
        for c in n.children:
            if not c.children and _norm(n.title) and _norm(c.title) == _norm(n.title):
                removed += 1
                continue
            kept.append(c)
        n.children = kept
        removed += drop_repeated_children(kept)
    return removed


def split_packed_titles(nodes: list[MapNode]) -> int:
    """把子树里挤了多条信息的标题拆成「上位 + 子句」（就地修改）。返回拆过的节点数。

    拆出来的子句作为下级节点（kind=extension），沿用原节点的溯源，排在原有子节点前面；
    分类标签和图节点不拆（标签只写方面名，图的标题是图名）。
    拆了会让子节点超过上限的也不拆——不能为了缩短标题挤掉原有的子节点。
    """
    split = 0
    for n in nodes:
        split += split_packed_titles(n.children)
        if n.kind in ("group", "figure"):
            continue
        parts = split_packed_title(n.title)
        if parts is None:
            continue
        head, clauses = parts
        if len(n.children) + len(clauses) > MAX_CHILDREN:
            continue
        n.title = head
        n.children = [
            MapNode(title=c, kind="extension", sources=[s.model_copy() for s in n.sources]) for c in clauses
        ] + n.children
        split += 1
    return split


def auto_fix(nodes: list[MapNode], _top: bool = True) -> list[MapNode]:
    """代码级修剪与规范化（不成立的标签、挤了多条信息的标题、类型归一、超限截断、砍多余子节点），
    尽量保住可过闸的骨架。

    _top 只在最外层生效：节下面第一层的知识型节点一律是可抽查的 point，分类用 group，图用 figure。
    实测踩过：本地 3B 模型把顶层知识点标成 definition，整门课因此 0 个知识点——大纲看得见、却一个都抽查不了，
    不能交给模型自觉。顶层 figure 例外：流程图节点要挂着原图入库（image 只挂在 figure 上），强行改成 point 会丢图。

    标题只在 TITLE_HARD_CEILING 以上才截断：MAX_TITLE_LEN~TITLE_HARD_CEILING 之间又拆不开的标题
    原样留给闸门报错、让模型重写，代码截半句只会得到读不通的标题。
    """
    collapse_thin_groups(nodes)
    split_packed_titles(nodes)
    drop_repeated_children(nodes)
    normalize_kinds(nodes)
    if _top:
        for n in nodes:
            if n.kind not in ("point", "group", "figure"):
                n.kind = "point"
    del nodes[MAX_CHILDREN:]
    for n in nodes:
        n.title = n.title[:TITLE_HARD_CEILING].rstrip()
        n.content = n.content[:MAX_CONTENT_LEN].rstrip()
        if len(n.children) > MAX_CHILDREN:
            n.children = n.children[:MAX_CHILDREN]
        auto_fix(n.children, _top=False)
    return nodes


# 教学安排与页面元信息：不是知识，按标题的固定样式识别（实测模型会把演讲者备注、备课提示写成节点）。
# 第一组词后面不能再紧跟汉字——「学习定位：…」「课后练习安排」是元信息，「学习定位与目标」不算；
# 第二组必须整个标题就是它，或后面紧跟冒号——「课后练习」是元信息，「课后练习第 3 题的解法」不是。
_META_TITLE = re.compile(
    r"^(?:课件备注|教材备注|演讲者备注|学习定位|示例参数|复习抓手|备考提示|学习建议|复习建议|"
    r"课后练习安排|教学安排|作业安排)(?![\u4e00-\u9fff])"
    r"|^(?:课后练习|本章习题|课后习题)\s*(?:[:：]|$)"
    r"|（原文）\s*$|\(原文\)\s*$"
)


def is_meta_title(title: str) -> bool:
    """标题是不是教学安排或页面元信息（「课件备注：…」「…（原文）」「课后练习安排」）。"""
    return bool(_META_TITLE.search((title or "").strip()))


def prune_meta_nodes(nodes: list[MapNode]) -> int:
    """删掉教学安排与页面元信息节点，连同它们的子节点。返回删除的节点数（就地修改）。

    这些节点来自演讲者备注或模型的备课式口吻（「示例参数：…」「学习定位：…」），对学习没有价值，
    留在导图里只会显得杂乱。判断只看标题的固定样式，不涉及内容对错。
    """
    removed = 0
    kept: list[MapNode] = []

    def count(n: MapNode) -> int:
        return 1 + sum(count(c) for c in n.children)

    for n in nodes:
        if is_meta_title(n.title):
            removed += count(n)
            continue
        removed += prune_meta_nodes(n.children)
        kept.append(n)
    nodes[:] = kept
    return removed
