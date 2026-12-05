"""层次感闸门：把「导图太浅」从只靠提示词自觉，变成程序化检查。

原先的确定性闸门（pipeline/gate.py）只有上限——深度 ≤8、子节点 ≤12、标题 ≤40——没有任何「太浅就打回」
的检查，层次感全靠合成提示词；偏浅了没人发现，只有事后跑 scripts/content_depth.py 才看得出来。
这里把用户手做导图的参照数字（REFERENCE）变成判定：一节的子树明显低于参照就报出来，带着具体指标和
「哪几个知识点一步到底」交给回炉（做法移植自用户的医学导图工作流：程序化指标不过就带着指标打回）。

参照：2026-11-28 实测用户手做的《第五章 细胞的内膜系统与囊泡转运》（163 个节点，节以下 157 个）。
判定线 LOW = 参照 × 0.75，和 scripts/content_depth.py 一直在打印的「明显低于参考」是同一条线。

校准依据（如实说明，样本不大）：开发库里现行风格的课只有样板课《计算机网络 · 传输层》一门
（其余几门是 2026-11-28 改造前的旧管线建的，两层平铺，不代表现在的输出）。2026-12-04 按本模块的口径
逐节量样板课（节以下共 728 个节点、8 个节）：

    节            节点  最深  平均  ≥3层  ≥4层  有下级  一步到底   判定
    3.1 概述        95    4   2.92   79%   18%   32%     3      偏浅
    3.2 UDP        109    5   3.07   80%   25%   34%     2      偏浅
    3.3 TCP        122    5   3.21   84%   36%   39%     1      偏浅（另有 2 处子节点 ≥8）
    3.4 三次握手    164    6   3.81   91%   70%   33%     5      仅「一步到底」
    3.5 滑动窗口     65    4   2.89   77%   17%   29%     1      偏浅
    3.6 流量控制    101    5   2.99   78%   24%   32%     2      偏浅
    本章小结         49    4   2.63   61%   12%   37%     1      偏浅
    思考题          23    —     —      —     —     —      —     题类豁免

也就是说：整门课汇总看着还行（最深 6 层、≥3 层 80%），逐节看 7/8 都不到参照——各节最深只有 4~5 层，
且普遍有知识点把五六条动作、字段、取值平铺在一起。这是闸门应当报出来的真实差距，不是误报；
旧管线的课（药理 6/6、操作系统 3/4 被判）同样被准确识别。回炉能不能把它补上来，以真实建库的
content_depth --sections 为准；补不上就如实记「仍偏浅」，不要放宽这里的线。

真实建库的数据（2026-12-05，新提示词 + 层次回炉，deepseek-flash，同一份样板课件完整建库两轮；与上面 2026-12-04
量出的样板课对比）：课级平均深度 3.16 → 3.44 / 3.50，第 4 层及更深 34% → 50%，有下级的节点 34% → 42% / 39%，
平均下级数 2.8 → 2.3 / 2.5，最深仍是 6 层；逐节 8 个节全部到 5 层以上、2~3 个达标，回炉让 6 个节确实加深。
两轮之间各节的数字有出入（模型输出的随机性），但课级结论一致。成本：每轮约 11~12 分钟、92~94 次调用，
比不带回炉时长得多；加深后的输出更长，回炉被截断的情况由精简提示重试兜住（runner.py 的 deepen）。

「一步到底」的阈值：方案里写的是 ≥4 条并列细节，这里取 5。按真实数据试算，阈值取 4 时回炉后已经达标的节
会继续被判偏浅（再多花一次回炉）；要收紧到 4 之前先看一轮完整建库的逐节数字。
"""
import re
from collections import Counter
from types import SimpleNamespace

from app.schemas.pipeline import MapNode

# 参考导图的形态（见文件头）。scripts/content_depth.py 会同时打印它，方便逐项对照。
REFERENCE = {
    "节以下节点数": 157,
    "最深层数": 7,
    "平均深度": 3.36,
    "第 3 层及更深": 0.68,
    "第 4 层及更深": 0.44,
    "有下级的节点占比": 0.39,
    "平均下级数": 2.4,
    "标题 ≤ 8 字占比": 0.58,
    "标题 > 15 字占比": 0.24,
    "标题带冒号占比": 0.01,
}

# 旧风格残留：标题里的归类前缀词（新规则要求归类交给分类标签，标题只写内容本身）
PREFIX_TITLE = (
    "机制：", "定义：", "核心定义：", "拓展：", "缺陷拓展：", "对比拓展：", "补充：", "对照：", "教材补充：",
    "分步拆解：", "考点拓展：", "分类框架：", "作用特点：", "要点：",
)

LOW = 0.75                  # 「明显低于参考」线：指标 < 参照 × LOW 才报
MIN_NODES = 15              # 节以下不足这么多节点的小节不判：内容很少的小节本来就浅，回炉也变不出东西
WIDE_CHILDREN = 8           # 同一父节点 ≥8 个子节点：平铺，应按方面分组（参照导图平均 2.4 个下级）
FLAT_LEAF_CHILDREN = 5      # 知识点下挂着 ≥5 条并列细节、中间没有任何分组：「一步到底」（方案写的是 4，见文件头）

# 题类小节天然是平的（一道题一条，回炉也变不出层次）：按节标题豁免，不白花一次合成
QUESTION_TITLE = re.compile(r"思考题|习题|练习题|自测|测验|试题|课后作业")

# 判定线：{指标: 参照 × LOW}，省得每处重复算。取两位小数：指标本身也是两位小数，
# 不取会让 0.29 卡在 0.2925 这种舍入临界上被判不合格（样板课 3.5 节实测就是这样）
_FLOOR = {k: round(REFERENCE[k] * LOW, 2) for k in ("最深层数", "平均深度", "第 3 层及更深", "有下级的节点占比")}


def shape(children_of, roots, kind_of=None, title_of=lambda n: n) -> dict:
    """children_of(id) → 子节点 id 列表；roots → 各节的根。量的是节**以下**的全部节点（不含节本身），
    层号从 1 起（节的直接子节点是第 1 层）。返回形态指标（比例都是 0~1 的小数）。"""
    per_layer: Counter[int] = Counter()
    widths: Counter[int] = Counter()
    lens: Counter[str] = Counter()
    prefixed = 0
    kinds: Counter[str] = Counter()
    single_child = 0
    colon = 0
    stack = [(kid, 1) for rid in roots for kid in children_of(rid)]
    while stack:
        nid, layer = stack.pop()
        per_layer[layer] += 1
        title = (title_of(nid) or "").strip()
        n = len(title)
        if n == 0:
            lens["图节点（无标题）"] += 1
        elif n <= 8:
            lens["≤8 字"] += 1
        elif n <= 15:
            lens["9~15 字"] += 1
        else:
            lens[">15 字"] += 1
        if any(title.startswith(p) for p in PREFIX_TITLE):
            prefixed += 1
        if "：" in title or ":" in title:
            colon += 1
        if kind_of:
            kinds[kind_of(nid)] += 1
        kids = children_of(nid)
        if kids:
            widths[len(kids)] += 1
            if len(kids) == 1:
                single_child += 1
        stack.extend((k, layer + 1) for k in kids)

    total = sum(per_layer.values())
    parents = sum(widths.values())
    if not total:
        return {"节以下节点数": 0}
    deep3 = sum(c for layer, c in per_layer.items() if layer >= 3) / total
    deep4 = sum(c for layer, c in per_layer.items() if layer >= 4) / total
    titled = sum(v for k, v in lens.items() if k != "图节点（无标题）")
    return {
        "节以下节点数": total,
        "最深层数": max(per_layer),
        "平均深度": round(sum(layer * c for layer, c in per_layer.items()) / total, 2),
        "第 3 层及更深": round(deep3, 2),
        "第 4 层及更深": round(deep4, 2),
        "有下级的节点占比": round(parents / total, 2),
        "平均下级数": round(sum(k * v for k, v in widths.items()) / parents, 1) if parents else 0.0,
        "标题 ≤ 8 字占比": round(lens["≤8 字"] / titled, 2) if titled else 0.0,
        "标题 > 15 字占比": round(lens[">15 字"] / titled, 2) if titled else 0.0,
        "每层节点数": dict(sorted(per_layer.items())),
        "下级数分布": dict(sorted(widths.items())),
        "只有一个下级的节点": single_child,
        "标题带前缀词": prefixed,
        "带冒号的标题": colon,
        "标题带冒号占比": round(colon / total, 2),
        "节点类型": dict(sorted(kinds.items())),
    }


def section_shape(nodes: list[MapNode]) -> dict:
    """一节的合成子树（节以下，层号从 1 起）的形态指标。

    shape() 量的是 roots **以下**的节点，所以要先给这棵子树套一个虚拟的节根——直接把 nodes 当 roots
    会漏掉节下面第一层的全部知识点，层数也整体差一层。
    """
    root = SimpleNamespace(children=nodes, kind="section", title="")
    return shape(lambda n: n.children, [root], kind_of=lambda n: n.kind, title_of=lambda n: n.title)


def _label(n: MapNode) -> str:
    return (n.title or "").strip() or "图"


def _flat_leaf_children(children: list[MapNode], owner: MapNode | None = None) -> bool:
    """这些子节点全是并列的叶子细节、中间没有任何分组（图节点不算细节，不参与判断）。
    owner 是知识点时才算「一步到底」——分类标签下面直接挂内容正是要的形态；owner 为空指节根。"""
    facts = [c for c in children if c.kind != "figure"]
    return (
        len(facts) >= FLAT_LEAF_CHILDREN
        and all(not c.children for c in facts)
        and (owner is None or owner.kind == "point")
    )


def measure(nodes: list[MapNode]) -> tuple[dict, list[str], list[str]]:
    """返回 (形态指标, 子节点过多的节点, 一步到底的知识点)。后两项是「上位/本节点」形式的路径，
    回炉信息里指名道姓，模型才知道改哪里。"""
    wide: list[str] = []
    flat: list[str] = []
    # 节根自己也是一个「父节点」：节下面直接平铺一堆知识点、不分方面，同样是层次没做出来
    if len(nodes) >= WIDE_CHILDREN:
        wide.append(f"（节根）{len(nodes)} 个")
    if _flat_leaf_children(nodes):
        flat.append(f"（节根）{len(nodes)} 条")
    stack: list[tuple[MapNode, str]] = [(n, "") for n in reversed(nodes)]
    while stack:
        n, parent = stack.pop()
        here = f"{parent}/{_label(n)}" if parent else _label(n)
        if n.children:
            if len(n.children) >= WIDE_CHILDREN:
                wide.append(f"{here}（{len(n.children)} 个）")
            if _flat_leaf_children(n.children, n):
                flat.append(f"{here}（{len(n.children)} 条）")
        for c in reversed(n.children):
            stack.append((c, here))
    return section_shape(nodes), wide, flat


def _list(items: list[str], limit: int) -> str:
    return "、".join(items[:limit]) + ("…" if len(items) > limit else "")


def hierarchy_issues(nodes: list[MapNode], title: str = "", limit: int = 5) -> list[str]:
    """一节的子树哪里层次不够（空列表 = 达标或不适用）。文字是写给合成模型看的，说清怎么改。

    title 是节标题：题类小节（思考题 / 习题 / 自测…）不判。
    """
    if title and QUESTION_TITLE.search(title):
        return []
    s, wide, flat = measure(nodes)
    if s.get("节以下节点数", 0) < MIN_NODES:
        return []
    issues: list[str] = []
    if s["最深层数"] < _FLOOR["最深层数"]:
        issues.append(
            f"层次太浅：最深只分到第 {s['最深层数']} 层（手做导图参照 {REFERENCE['最深层数']} 层）。"
            "只挂着并列细节的知识点要继续往下分：先想它有哪些方面（定义 / 特点 / 原因 / 机制 / 条件 / 步骤 / 例子），"
            "方面做分类标签，内容挂在标签之下。"
        )
    if s["第 3 层及更深"] < _FLOOR["第 3 层及更深"]:
        issues.append(
            f"节点挤在前两层：第 3 层及更深只占 {s['第 3 层及更深']:.0%}（参照 {REFERENCE['第 3 层及更深']:.0%}）。"
            "知识点一步到底变成了叶子，请把每条事实的取值、条件、例子再往下一层。"
        )
    if s["有下级的节点占比"] < _FLOOR["有下级的节点占比"]:
        issues.append(
            f"有下级的节点只占 {s['有下级的节点占比']:.0%}（参照 {REFERENCE['有下级的节点占比']:.0%}）："
            "大部分节点是互不相干的并列项，上下级关系没做出来。"
        )
    if wide:
        issues.append(f"以下节点子节点过多，请按方面分组、各插一层分类标签：{_list(wide, limit)}")
    if flat:
        issues.append(f"以下知识点下面挂着 {FLAT_LEAF_CHILDREN} 条以上并列细节、中间没有分组，请按方面分组：{_list(flat, limit)}")
    return issues


def hierarchy_penalty(nodes: list[MapNode]) -> float:
    """层次有多不达标（越小越好，0 = 达标或不适用）。回炉后用它比较新旧两版：新版必须更好才采用。
    比起「数有几条问题」，这个量能分辨「还是不达标但确实加深了」和「换个样子一样浅」。"""
    s, wide, flat = measure(nodes)
    if s.get("节以下节点数", 0) < MIN_NODES:
        return 0.0
    pen = 0.0
    for key, floor in _FLOOR.items():
        pen += max(0.0, 1.0 - s[key] / floor)
    pen += 0.05 * (len(wide) + len(flat))
    return round(pen, 4)
