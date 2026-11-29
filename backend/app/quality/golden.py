"""golden set 评测（P1，PLAN §六）：两核心指标。

- 对齐召回率：golden「PPT 节 → 教材区间」被管线输出正确匹配的比例，目标 ≥ 90%
  命中条件：slide 页集合 Jaccard ≥ 0.5 且教材区间重叠率 ≥ 0.5
- 页码溯源准确率：golden 标注节点的教材页码与生成节点溯源页码一致（±1 页容忍），目标 ≥ 95%

golden 文件是 .json 或 .yaml（字段相同）。标注必须由人对照课件与教材核对过才算数——
scripts/draft_golden.py 导出的只是模型输出的草稿。
"""
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml


@dataclass
class GoldenSection:
    section_title: str
    slide_pages: list[int]
    textbook_start: int
    textbook_end: int


@dataclass
class GoldenCitation:
    node_title: str
    textbook_page: int


@dataclass
class EvalDetail:
    golden: str
    matched: str
    hit: bool
    note: str = ""


@dataclass
class EvalReport:
    metric: str
    value: float
    hits: int
    total: int
    passed: bool
    threshold: float
    details: list[EvalDetail] = field(default_factory=list)

    def summary_line(self) -> str:
        mark = "✓" if self.passed else "✗"
        return (
            f"{mark} {self.metric}: {self.value:.1%}（{self.hits}/{self.total}，阈值 {self.threshold:.0%}）"
        )


def _jaccard(a: set[int], b: set[int]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _interval_overlap(a: tuple[int, int], b: tuple[int, int]) -> float:
    """重叠率：交集长度 / 较短区间长度。"""
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)
    shorter = min(a[1] - a[0], b[1] - b[0]) + 1
    return inter / shorter if shorter else 0.0


def eval_alignment(
    golden: list[GoldenSection],
    actual: list[tuple[str, list[int], int, int]],
    threshold: float = 0.90,
) -> EvalReport:
    """actual: [(title, slide_pages, tb_start, tb_end)]。"""
    details: list[EvalDetail] = []
    hits = 0
    for g in golden:
        best, best_j = None, 0.0
        for a in actual:
            j = _jaccard(set(g.slide_pages), set(a[1]))
            if j > best_j:
                best, best_j = a, j
        if best is None:
            details.append(EvalDetail(g.section_title, "", False, "无输出节"))
            continue
        ov = _interval_overlap((g.textbook_start, g.textbook_end), (best[2], best[3]))
        hit = best_j >= 0.5 and ov >= 0.5
        hits += hit
        details.append(
            EvalDetail(
                f"{g.section_title}→P{g.textbook_start}-{g.textbook_end}",
                f"{best[0]}→P{best[2]}-{best[3]}",
                hit,
                f"Jaccard={best_j:.2f} 区间重叠={ov:.2f}",
            )
        )
    total = len(golden)
    value = hits / total if total else 0.0
    return EvalReport("对齐召回率", value, hits, total, value >= threshold, threshold, details)


_TITLE_NOISE = re.compile(r"[\s：:，,。.、（）()\-—·【】\[\]]+")


def _norm_title(s: str) -> str:
    return _TITLE_NOISE.sub("", s or "")


def _loose(s: str) -> str:
    """再去掉「的」：手写标注常把它省掉（「TCP 报文段首部」说的是节点「TCP 报文段的首部格式」）。
    只用于「相等 / 开头 / 包含」这几种结构性匹配；二元组覆盖率仍按原样算，「的」在里面是有区分度的。"""
    return s.replace("的", "")


@dataclass
class _Candidate:
    title: str
    pages: list[int]
    nt: str        # 归一化后的标题
    nctx: str      # 归一化后的位置（上级标题，由外到内）


def _candidates(nodes: list[tuple]) -> list[_Candidate]:
    """节点可以是 (标题, 页码)，也可以多带一项位置：它在树里的上下级标题。"""
    out = []
    for node in nodes:
        title, pages = node[0], node[1]
        ctx = node[2] if len(node) > 2 else ""
        out.append(_Candidate(title, pages, _norm_title(title), _norm_title(ctx)))
    return out


def match_tiers(golden_title: str, nodes: list[tuple]) -> list[list[tuple[str, list[int]]]]:
    """与标注标题匹配的候选，按匹配强度从强到弱分层：[第 1 层的候选, 第 2 层的候选, …]，每层按树里的顺序。

    1. 标题完全相同；
    2. 归一化后相等，或以标注开头（「流量控制」→「流量控制：接收窗口…」）。排在包含前面：短标注既被
       「传输层的两大职责：可靠传输与流量控制、拥塞控制」包含，也被「流量控制：接收窗口…」包含，
       后者才是它指的节点——不能谁在树里靠前就算谁；
    3. 标注被候选标题包含（候选更具体）；
    4. 候选标题比标注短、但占了标注六成以上（「握手」对「TCP 三次握手」）——只认带教材溯源的：
       这一层是为了核对页码，没有页码的候选说明不了任何事；
    5. 兜底：二元组覆盖率 ≥ 0.6，先看节点在树里的位置（含上级标题），再看它自己的标题，强的在前。
       层次导图里知识点可以是具体的陈述句，标注写的却是概括性的名字（「UDP 的特点」），要靠位置才认得出。

    打平时取与标注开头一致更长的那个：「TCP 的特点」对「TCP 的五大基本特征」和
    「两大传输协议：UDP 与 TCP 的对比」覆盖率都是 3/5，前者才是它说的那个节点。
    """
    ng = _norm_title(golden_title)
    ngl = _loose(ng)
    cs = _candidates(nodes)
    named = [c for c in cs if c.nt]
    loose = [(c, _loose(c.nt)) for c in named]

    def key(c: _Candidate):
        return (_golden_coverage(ng, c.nctx + c.nt), _golden_coverage(ng, c.nt), _common_prefix(ng, c.nt))

    fuzzy = sorted((c for c in named if ng and _golden_coverage(ng, c.nctx + c.nt) >= 0.6), key=key, reverse=True)
    return [
        [(c.title, c.pages) for c in cs if c.title == golden_title],
        [(c.title, c.pages) for c, l in loose
         if ngl and (l == ngl or l.startswith(ngl))],
        [(c.title, c.pages) for c, l in loose if ngl and ngl in l],
        [(c.title, c.pages) for c, l in loose
         if ngl and l in ngl and len(l) / len(ngl) >= 0.6 and c.pages],
        [(c.title, c.pages) for c in fuzzy],
    ]


def match_title(golden_title: str, nodes: list[tuple]):
    """标注标题 → 最匹配的一个生成节点 (标题, 教材页)；没有返回 None。取匹配强度最高那一层的第一个。"""
    return next(((tier[0] for tier in match_tiers(golden_title, nodes) if tier)), None)


def _golden_coverage(golden: str, cand: str) -> float:
    """标注标题的字符二元组有多大比例出现在候选里（标注是短标签，生成的节点往往更具体）。"""
    gg = {golden[i : i + 2] for i in range(len(golden) - 1)}
    cg = {cand[i : i + 2] for i in range(len(cand) - 1)}
    return len(gg & cg) / len(gg) if gg else 0.0


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for ca, cb in zip(a, b):
        if ca != cb:
            break
        n += 1
    return n


def eval_citations(
    golden: list[GoldenCitation],
    nodes: list[tuple],
    tolerance: int = 1,
    threshold: float = 0.95,
) -> EvalReport:
    """页码溯源准确率：golden 标注的知识点，树里有同名（或匹配）的节点引用了正确的教材页（±tolerance 页）。

    同名的节点可能有多个：层次导图里知识点是「三次握手」「流量控制」这样的短名字，本章小结、思考题里
    也会各有一个。只要其中有一个节点的页码对得上就算命中——评测要回答的是「这个知识点在树里有没有
    被正确溯源」，不是「哪个同名节点排在前面」（实测第二轮因此被误判 5 条）。各层依次找，前一层没有
    页码对得上的才看下一层。
    """
    details: list[EvalDetail] = []
    hits = 0
    for g in golden:
        tiers = match_tiers(g.node_title, nodes)
        first = next((tier[0] for tier in tiers if tier), None)
        found = next(
            (cand for tier in tiers for cand in tier if any(abs(p - g.textbook_page) <= tolerance for p in cand[1])),
            None,
        )
        if found is not None:
            hits += 1
            details.append(EvalDetail(f"{g.node_title}→P{g.textbook_page}", f"{found[0]}→P{found[1]}", True, ""))
        else:
            details.append(EvalDetail(
                f"{g.node_title}→P{g.textbook_page}",
                f"{first[0]}→P{first[1]}" if first else "",
                False,
                "页码偏差超过容忍页数" if first else "未找到对应节点",
            ))
    total = len(golden)
    value = hits / total if total else 0.0
    return EvalReport("页码溯源准确率", value, hits, total, value >= threshold, threshold, details)


def render_report(reports: list[EvalReport]) -> str:
    lines = [r.summary_line() for r in reports]
    for r in reports:
        for d in r.details:
            if not d.hit:
                lines.append(f"  ✗ {d.golden} ≠ {d.matched}（{d.note}）")
    return "\n".join(lines)


def read_golden_raw(path: Path) -> dict:
    """读 golden 文件原始内容（.json 或 .yaml / .yml）。结构不对时报出文件名。"""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    try:
        data = yaml.safe_load(text) if path.suffix.lower() in (".yaml", ".yml") else json.loads(text)
    except yaml.YAMLError as e:
        raise ValueError(f"{path.name} 不是合法的 YAML：{e}") from e
    except ValueError as e:
        raise ValueError(f"{path.name} 不是合法的 JSON：{e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("alignment"), list) or not isinstance(data.get("citations"), list):
        raise ValueError(f"{path.name} 应是含 alignment 与 citations 两个列表的对象")
    return data


def load_golden_file(path: Path) -> tuple[list[GoldenSection], list[GoldenCitation]]:
    """golden 文件 → (对齐标注, 溯源标注)。条目缺字段、页码不是整数都会报出文件名与条目。"""
    path = Path(path)
    data = read_golden_raw(path)
    try:
        sections = [GoldenSection(str(s["section_title"]), [int(p) for p in s["slide_pages"]],
                                  int(s["textbook_start"]), int(s["textbook_end"])) for s in data["alignment"]]
        citations = [GoldenCitation(str(c["node_title"]), int(c["textbook_page"])) for c in data["citations"]]
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"{path.name} 的条目缺字段或页码不是整数：{e!r}") from e
    return sections, citations


def dump_golden(data: dict) -> str:
    """把 golden 字典写成 YAML 文本（中文原样输出、保持字段顺序、不加文档分隔线），供人工修改。"""
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)


def reports_to_dict(reports: list[EvalReport]) -> list[dict]:
    """评测结果 → 可写入 JSON 的结构（实测汇总用）。"""
    return [{**asdict(r), "passed": bool(r.passed), "value": round(r.value, 4)} for r in reports]


def path_nodes(db, course_id: str, kinds: tuple[str, ...] = ("group", "point")) -> list[tuple[str, list[int], str]]:
    """评测用的候选节点：指定类型的节点及其在树里的位置，→ [(标题, 教材页, 上级标题由外到内)]。

    层次导图里知识点可以是任意深度，标注名（「UDP 的特点」）往往对应某个分支而不是某一句陈述，
    所以分类标签也算候选，并带上位置供 match_title 兜底。
    """
    from sqlalchemy import select

    from app.models.entities import KnowledgeNode

    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)
    ).scalars().all()
    by_id = {n.id: n for n in nodes}

    def context(n: KnowledgeNode) -> str:
        trail, cur = [], n.parent_id
        while cur in by_id:  # 章节标题（「3.2 用户数据报协议 UDP」）也带着主题词，一并算进位置
            trail.append(by_id[cur].title)
            cur = by_id[cur].parent_id
        return " ".join(reversed(trail))

    out = []
    for n in nodes:
        if n.kind not in kinds:
            continue
        pages = sorted({
            page for src in (n.sources or []) if src.get("type") == "textbook"
            for page in range(src["start_page"], (src.get("end_page") or src["start_page"]) + 1)
        })
        out.append((n.title, pages, context(n)))
    return out


def course_outputs(db, course_id: str, chapter: str | None = None) -> dict:
    """一门已建好的课程的评测输入（不重新建库）。

    alignment 取建库任务的粗对齐快照（模型实际给出的节 → 教材区间）；
    nodes 是各知识点/分类标签及其全部教材溯源页（带树位置）。多章课程按 golden 里的章节名只取那一章的建库任务。
    """
    from sqlalchemy import select

    from app.models.entities import IngestJob
    from app.pipeline.runner import _chapter_key

    jobs = db.execute(
        select(IngestJob).where(IngestJob.course_id == course_id, IngestJob.status == "done")
        .order_by(IngestJob.created_at)
    ).scalars().all()
    if chapter:
        jobs = [j for j in jobs if _chapter_key(j.chapter_name) == _chapter_key(chapter)]
    alignment = [
        (a["title"], [int(p) for p in a["slide_pages"]], int(a["textbook_start"]), int(a["textbook_end"]))
        for j in jobs for a in (j.alignment or [])
    ]
    return {"alignment": alignment, "nodes": path_nodes(db, course_id), "chapters": [j.chapter_name for j in jobs]}
