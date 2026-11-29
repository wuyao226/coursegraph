"""golden set 评测 CLI（P1 / P6，PLAN §六）。

用法：
  python scripts/eval_golden.py --mock                          # 内置假想输出验证评测器与报告（不调模型）
  python scripts/eval_golden.py --course <course_id> [--chapter 第3章] --golden 标注.yaml
                                                               # 评测一门已建好的课程（开发库），不重新建库
  python scripts/eval_golden.py                                 # 在临时库里把内置示例完整建一遍再评测（调真实模型）

指标：对齐召回率 ≥ 90%、页码溯源准确率 ≥ 95%。
标注必须是人工核对过的：scripts/draft_golden.py 导出的只是模型输出的草稿。
"""
import argparse
import asyncio
import sys
from pathlib import Path

SAMPLES = Path(__file__).parent.parent / "samples"
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.quality.golden import (  # noqa: E402
    EvalReport,
    eval_alignment,
    eval_citations,
    load_golden_file,
    read_golden_raw,
    render_report,
)


def mock_run() -> tuple[list, list]:
    """假想的管线输出（含一处对齐偏差与一处页码超差），验证评测器判分正确。"""
    actual_alignment = [
        ("3.1 UDP", [2, 3], 200, 201),        # 命中
        ("3.2 TCP连接管理", [4, 5, 6], 214, 218),  # 教材区间过宽但重叠率≥0.5 → 命中
    ]
    nodes = [
        ("UDP特点", [200, 201]),     # 命中
        ("UDP校验", [201]),          # 命中
        ("TCP三次握手", [215, 216]),  # 命中（±1 容忍）
        ("TCP四次挥手", [205]),       # 偏差>1 → miss（验证评测器能抓出）
    ]
    return actual_alignment, nodes


async def real_run() -> tuple[list, list]:
    """在临时库里把内置示例完整建一遍库（真实模型），再取出评测输入；不碰开发库。"""
    from tempfile import mkdtemp

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import app.models.entities  # noqa: F401
    from app.core.database import Base
    from app.models.entities import Course, IngestJob
    from app.pipeline import runner
    from app.quality.golden import course_outputs
    from scripts.make_samples import make_pdf, make_pptx

    tmp = Path(mkdtemp())
    make_pptx(str(tmp / "ch3.pptx"))
    make_pdf(str(tmp / "tb.pdf"))
    engine = create_engine(f"sqlite:///{(tmp / 'eval.db').as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    runner.SessionLocal = S

    db = S()
    course = Course(id="eval", name="计算机网络", chapter="", data_dir=str(tmp / "data"))
    db.add(course)
    db.flush()
    job = IngestJob(id="evaljob", course_id="eval", chapter_name="第3章 传输层",
                    pptx_path=str(tmp / "ch3.pptx"), pdf_path=str(tmp / "tb.pdf"))
    db.add(job)
    db.commit()
    await runner._run(job.id)
    db.expire_all()
    if job.status != "done":
        print(f"管线未成功：{job.error}")
        sys.exit(1)
    out = course_outputs(db, "eval")
    db.close()
    return out["alignment"], out["nodes"]


def main() -> int:
    parser = argparse.ArgumentParser(description="golden set 两指标评测")
    parser.add_argument("--mock", action="store_true", help="用假想输出验证评测器，不调模型")
    parser.add_argument("--course", default="", help="评测一门已建好的课程（开发库），不重新建库")
    parser.add_argument("--chapter", default="", help="配合 --course：多章课程只看这一章的对齐")
    parser.add_argument("--golden", default=str(SAMPLES / "golden_ch3.json"), help="标注文件（.json / .yaml）")
    args = parser.parse_args()

    golden_path = Path(args.golden)
    sections, citations = load_golden_file(golden_path)
    chapter = args.chapter or read_golden_raw(golden_path).get("chapter") or None
    if args.mock:
        actual_alignment, nodes = mock_run()
    elif args.course:
        from app.core.database import SessionLocal, init_db
        from app.models.entities import Course
        from app.quality.golden import course_outputs

        init_db()
        db = SessionLocal()
        try:
            if db.get(Course, args.course) is None:
                print(f"没找到课程 {args.course!r}")
                return 2
            out = course_outputs(db, args.course, chapter)
        finally:
            db.close()
        if not out["alignment"]:
            print(f"课程 {args.course} 没有章节「{chapter}」的已完成的建库任务，无法评测对齐")
            return 2
        actual_alignment, nodes = out["alignment"], out["nodes"]
    else:
        actual_alignment, nodes = asyncio.run(real_run())

    reports: list[EvalReport] = [
        eval_alignment(sections, actual_alignment),
        eval_citations(citations, nodes),
    ]
    print(render_report(reports))
    return 0 if all(r.passed for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
