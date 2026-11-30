"""导图形态统计：量化「层次感」。

用法：
  cd backend && .venv/Scripts/python scripts/content_depth.py                     # 全部课程（读数据库）
  cd backend && .venv/Scripts/python scripts/content_depth.py <课程id>…
  cd backend && .venv/Scripts/python scripts/content_depth.py --xmind <文件.xmind> [--xmind …]

量的对象是「节以下」的全部节点（数据库里节下面的子树；.xmind 里第一层分支下面的子树），
与用户手做的参考导图对照（2026-11-28 实测《第五章 细胞的内膜系统与囊泡转运》，163 个节点）：
- 参考导图：节以下 157 个节点，最深 7 层，平均深度 3.4；68% 的节点在第 3 层或更深；
  39% 的节点有下级，平均每个 2.4 个下级，标题 ≤ 8 字的占 58%、超过 15 字的占 24%，带冒号的不到 2%；
- 改之前的程序输出（5 门课实测）：知识只有两层——知识点 → 子节点，几乎所有节点都在第 2 层，
  平均每个知识点 4~8 个并列的长句子节点，不再往下分。

只读，不调模型。改完合成 / 审计提示词后用它复测：层数上不去、节点都挤在前两层，就是层次没做出来。
"""
import argparse
import json
import sys
import zipfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 参考导图的形态（见文件头）。脚本会同时打印它，方便逐项对照。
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


def course_shape(db, course) -> dict:
    from sqlalchemy import select

    from app.models.entities import KnowledgeNode

    nodes = db.execute(select(KnowledgeNode).where(KnowledgeNode.course_id == course.id)).scalars().all()
    kids: dict[str | None, list] = {}
    for n in sorted(nodes, key=lambda x: x.order_idx):
        kids.setdefault(n.parent_id, []).append(n.id)
    by_id = {n.id: n for n in nodes}
    chapter_ids = {n.id for n in nodes if n.kind == "chapter"}
    # 只取「最外层节」（挂章的那一层）：结构骨架里的节 → 主题 → 小节是嵌套的，
    # 把内层节也当根会把同一棵子树重复统计，层数与节点数都会虚高
    sections = [n.id for n in nodes if n.kind == "section" and n.parent_id in chapter_ids]
    return shape(
        lambda nid: kids.get(nid, []),
        sections or kids.get(None, []),      # 没有节这一层的旧课程：退回章下面的子树
        kind_of=lambda nid: by_id[nid].kind,
        title_of=lambda nid: by_id[nid].title,
    )


def xmind_shape(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        sheets = json.loads(zf.read("content.json"))
    stats = []
    for sheet in sheets:
        counter = iter(range(1 << 30))
        ids: dict[int, dict] = {}

        def register(t: dict) -> int:
            i = next(counter)
            ids[i] = t
            return i

        def children_of(i: int) -> list[int]:
            return [register(c) for c in (ids[i].get("children") or {}).get("attached", [])]

        root = register(sheet["rootTopic"])
        branches = children_of(root)          # 第一层分支相当于「节」；量的是它们下面的子树
        stats.append(shape(children_of, branches, title_of=lambda i: ids[i].get("title")))
    return merge(stats)


def merge(stats: list[dict]) -> dict:
    """多张画布 / 多个文件：各指标的节点数加权合并（分布类字段原样列出）。"""
    stats = [s for s in stats if s.get("节以下节点数")]
    if len(stats) <= 1:
        return stats[0] if stats else {"节以下节点数": 0}
    total = sum(s["节以下节点数"] for s in stats)
    out: dict = {}
    for key in REFERENCE:
        if all(key in s for s in stats):
            out[key] = round(sum(s[key] * s["节以下节点数"] for s in stats) / total, 2)
    per_layer: Counter[int] = Counter()
    for s in stats:
        per_layer.update(s["每层节点数"])
    out["每层节点数"] = dict(sorted(per_layer.items()))
    return out


def print_report(name: str, s: dict, verbose: bool = True) -> None:
    def fmt(key: str, v) -> str:
        if key in ("最深层数", "平均深度", "平均下级数"):
            return str(v)
        return f"{v:.0%}" if isinstance(v, float) else str(v)

    print(f"── {name} ──")
    print(f"  {'指标':<12}{'本图':>8}   {'参考导图':>8}")
    for key in REFERENCE:
        if key not in s:
            continue
        mark = ""
        if key in ("最深层数", "平均深度", "第 3 层及更深", "有下级的节点占比") and s[key] < REFERENCE[key] * 0.75:
            mark = "  ← 明显低于参考"
        print(f"  {key:<12}{fmt(key, s[key]):>8}   {fmt(key, REFERENCE[key]):>8}{mark}")
    if verbose:
        for key in ("每层节点数", "下级数分布", "只有一个下级的节点", "标题带前缀词", "带冒号的标题", "节点类型"):
            if key in s:
                print(f"  {key}: {s[key]}")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description="导图形态统计（层次感）：读数据库或 .xmind 文件，不调模型")
    ap.add_argument("course_ids", nargs="*", help="课程 id；不给（且没有 --xmind）就统计全部课程")
    ap.add_argument("--xmind", action="append", default=[], help=".xmind 文件路径，可重复")
    ap.add_argument("--brief", action="store_true", help="只打印对照表，不打印分布")
    args = ap.parse_args()

    for p in args.xmind:
        print_report(Path(p).name, xmind_shape(Path(p)), verbose=not args.brief)
    if args.xmind and not args.course_ids:
        return 0

    from app.core.database import SessionLocal, init_db
    from app.models.entities import Course

    init_db()
    db = SessionLocal()
    try:
        courses = db.query(Course).order_by(Course.created_at).all()
        if args.course_ids:
            courses = [c for c in courses if c.id in args.course_ids]
            missing = set(args.course_ids) - {c.id for c in courses}
            if missing:
                print(f"没找到课程：{', '.join(sorted(missing))}")
                return 2
        for course in courses:
            print_report(course.name, course_shape(db, course), verbose=not args.brief)
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
