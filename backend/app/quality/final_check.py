"""全量终检：知识树入库之后，对**已经入库的树**再做一遍确定性检查。

移植自用户医学导图工作流的「全量终检 + 图片挂载检查」。逐节闸门看的是合成结果；入库之后没有人再看过
落库的树——图片文件在不在、有没有空标题的节点悬在那里、深度和子节点数有没有超限。这里补上这一道。

处置原则：能安全修的只有一种（图节点没有图 → 降为知识点，与入库兜底同一个口径），其余只标记
待人工确认并写明原因，不替用户删节点。返回发现的问题清单（空 = 干净），调用方写进建库日志。

层数和「知识点过多」与合成闸门（pipeline/gate.py）同一把尺子：量的都是**某一节以下**的合成子树。
结构骨架里的节可以嵌套（节 → 主题 → 小节），每一层节都是它下面那棵子树的根，骨架层不算层数。
"""
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.entities import KnowledgeNode, MasteryState
from app.pipeline.gate import MAX_CHILDREN, MAX_DEPTH, bare_image_has_no_concept_parent

MAX_ISSUES = 40   # 问题再多也只记这么多条：日志是给人看的，不是 dump


def check_course(db: Session, course) -> list[str]:
    """对已入库的知识树做终检（会就地修改被标记/被修的节点，调用方负责 commit）。"""
    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course.id)
    ).scalars().all()
    kids: dict[str | None, list[KnowledgeNode]] = {}
    for n in sorted(nodes, key=lambda x: x.order_idx):
        kids.setdefault(n.parent_id, []).append(n)
    data_dir = Path(course.data_dir)
    issues: list[str] = []

    def mark(node: KnowledgeNode, msg: str) -> None:
        if len(issues) < MAX_ISSUES:
            issues.append(msg)
        errs = list(node.gate_errors or [])
        if msg not in errs:
            errs.append(msg)
        node.gate_errors = errs[:8]
        node.pending_review = True
        node.audited = False

    def walk(node: KnowledgeNode, layer: int, parent: KnowledgeNode | None) -> None:
        """parent 为 None 表示直接挂在节（或章）下面——和闸门里「节根」同一个意思。"""
        title = (node.title or "").strip()
        if node.kind == "section":
            check_section(node)   # 知识点下面不该再有节；真出现了也按节处理（层数从它重新起算）
            return
        if node.kind == "figure":
            src = (node.image or {}).get("src")
            if not src or not (data_dir / src).is_file():
                if title:
                    # 没有图的「图」在界面上只是一个点开什么都没有的 🖼：内容还在，按知识点留下
                    node.kind, node.image = "point", None
                    db.add(MasteryState(node_id=node.id))
                    if len(issues) < MAX_ISSUES:
                        issues.append(f"图节点「{title[:24]}」的图文件不存在（{src or '没有图'}），已按知识点入库")
                else:
                    mark(node, "图节点没有图文件：请对照来源页删除或补图")
            elif bare_image_has_no_concept_parent(
                node.kind, node.title, parent.kind if parent else None, parent.title if parent else ""
            ):
                mark(node, "纯图节点没有挂在带标题的概念之下（图是补充，不能没有文字上下文）")
        elif not title:
            mark(node, "节点没有标题")
        children = kids.get(node.id, [])
        if len(children) > MAX_CHILDREN:
            mark(node, f"子节点过多（{len(children)}>{MAX_CHILDREN}），请按方面分组")
        if layer > MAX_DEPTH:
            mark(node, f"层级过深（节以下第 {layer} 层 > {MAX_DEPTH}）")
        for c in children:
            walk(c, layer + 1, node)

    def check_section(sec: KnowledgeNode) -> None:
        own: list[KnowledgeNode] = []
        for c in kids.get(sec.id, []):
            if c.kind == "section":
                check_section(c)   # 更细的小节：另一棵子树的根
            else:
                own.append(c)
        if len(own) > MAX_CHILDREN:   # 只数知识点，不数挂在节下面的子结构节
            mark(sec, f"子节点过多（{len(own)}>{MAX_CHILDREN}），请按方面分组")
        for c in own:
            walk(c, 1, None)          # 节是这一层的根：纯图子节点直接挂在节下面，同样是没有文字上下文

    for root in kids.get(None, []):
        if root.kind == "section":   # 没有章这一层的旧课程：节直接就是根
            check_section(root)
            continue
        for c in kids.get(root.id, []):
            if c.kind == "section":
                check_section(c)
            else:
                walk(c, 1, None)
    return issues
