"""把一次建库的结果导出成 golden set 标注草稿（P6 · 6.4）。

对齐结果和节点的溯源页码都是模型产出的，只能当草稿：请逐条对照课件与教材核对、修正，
再拿去评测（scripts/eval_golden.py）。没核对过的草稿直接当标准答案，等于拿模型的输出给模型打分。

用法：
  cd backend && .venv/Scripts/python scripts/draft_golden.py --list                      # 列出课程 id
  cd backend && .venv/Scripts/python scripts/draft_golden.py --course <course_id>        # 导出草稿
  cd backend && .venv/Scripts/python scripts/draft_golden.py --course <course_id> --chapter 第3章 -o 别处.yaml

产物（默认 backend/out/golden_draft_<课程名>_<章节>.yaml），字段与 samples/golden_*.json 相同：
  alignment：每个 PPT 节 → 教材页码区间（草稿取建库任务的粗对齐快照）
  citations：每个知识点 → 一个教材页（草稿取该节点引用的第一页；节点引用了多页时在 note 里提醒）
核对要点见文件里的 _说明。
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.database import SessionLocal, init_db  # noqa: E402
from app.models.entities import Course, IngestJob, KnowledgeNode  # noqa: E402
from app.pipeline.runner import _chapter_key  # noqa: E402
from app.quality.golden import dump_golden  # noqa: E402

GUIDE = (
    "这是模型输出的草稿，不是标准答案。核对方法：alignment 逐条对照课件页与教材页，"
    "确认该节的每个 slide 都属于这个节、教材区间确实在讲这一节（删掉模型多切出来的节、补上漏掉的）；"
    "citations 逐条确认知识点确实出自这一页（以「写得出这一页内容」的页为准）。"
    "不确定的条目宁可删掉——留着错的标注会把正确的输出判成错的。带 note 的条目尤其要留意。"
)


def _safe(name: str) -> str:
    return "".join(c if c not in '\\/:*?"<>|' else "_" for c in name).strip() or "course"


def build_draft(db, course: Course, chapter: str | None) -> dict:
    jobs = [j for j in sorted(course.jobs, key=lambda j: j.created_at) if j.status == "done"]
    if chapter:
        jobs = [j for j in jobs if _chapter_key(j.chapter_name) == _chapter_key(chapter)]
    if not jobs:
        raise SystemExit(f"课程「{course.name}」没有已完成的建库任务（章节：{chapter or '任意'}）")
    alignment = [{
        "section_title": a["title"], "slide_pages": list(a["slide_pages"]),
        "textbook_start": a["textbook_start"], "textbook_end": a["textbook_end"],
        "note": f"草稿：模型给出的粗对齐（置信度 {a.get('confidence', '—')}），请核对",
    } for j in jobs for a in (j.alignment or [])]
    citations = []
    for node in sorted(course.nodes, key=lambda n: (n.parent_id or "", n.order_idx)):
        if node.kind != "point":
            continue
        pages = sorted({(s.get("start_page"), s.get("end_page") or s.get("start_page"))
                        for s in (node.sources or []) if s.get("type") == "textbook"})
        if not pages:
            citations.append({"node_title": node.title, "textbook_page": None,
                              "note": "草稿：该知识点没有教材溯源，确认后要么补上页码，要么删除本条"})
            continue
        flat = sorted({p for a, b in pages for p in range(a, b + 1)})
        note = "草稿：取节点引用的第一页，请确认" if len(flat) == 1 else \
            f"草稿：节点引用了 P{flat[0]}-{flat[-1]}，请确认应标注其中哪一页"
        if node.pending_review:
            note += "；该知识点有待人工确认的闸门错误"
        citations.append({"node_title": node.title, "textbook_page": flat[0], "note": note})
    return {
        "course": course.name, "chapter": jobs[0].chapter_name,
        "courseware": "(见课程上传记录)", "textbook": "(见课程上传记录)",
        "_说明": GUIDE,
        "alignment": alignment, "citations": citations,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="导出 golden set 标注草稿（需人工核对）")
    ap.add_argument("--course", default="", help="课程 id（--list 可查）")
    ap.add_argument("--chapter", default="", help="多章课程：只导出这一章的建库结果")
    ap.add_argument("-o", "--out", default="", help="输出路径（默认 backend/out/golden_draft_<课程>_<章节>.yaml）")
    ap.add_argument("--list", action="store_true", help="列出全部课程与 id")
    args = ap.parse_args()

    init_db()
    db = SessionLocal()
    try:
        if args.list:
            for c in db.query(Course).order_by(Course.created_at):
                done = [j.chapter_name for j in c.jobs if j.status == "done"]
                print(f"{c.id}  {c.name} ｜ 已建库章节：{'、'.join(done) or '（无）'}")
            return 0
        course = next((c for c in db.query(Course) if c.id == args.course), None)
        if course is None:
            print(f"没找到课程 {args.course!r}；用 --list 查看")
            return 1
        draft = build_draft(db, course, args.chapter)
    finally:
        db.close()

    out = Path(args.out) if args.out else (
        ROOT / "out" / f"golden_draft_{_safe(draft['course'])}_{_safe(draft['chapter'])}.yaml")
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(dump_golden(draft), encoding="utf-8")
    flagged = sum(1 for c in draft["citations"] if c["textbook_page"] is None)
    print(f"已导出草稿：{out}")
    print(f"  对齐 {len(draft['alignment'])} 条 ｜ 溯源 {len(draft['citations'])} 条"
          + (f"（其中 {flagged} 条没有教材页，需你补页码或删除）" if flagged else ""))
    print("  这是模型输出的草稿，请逐条对照课件与教材核对后再用于评测。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
