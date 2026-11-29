"""清理测试遗留课程：删除名单内的课程及其全部关联数据与磁盘目录（--dry-run 只列出不删除）。

早期版本的上传接口测试会直接往开发库写入 t / t2 / t3 等课程且不清理，此脚本用于一次性清掉它们。
默认只删「精确匹配名单」的课程名，绝不碰其他课程。

用法：cd backend && .venv/Scripts/python scripts/clean_test_data.py [--dry-run]
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

JUNK_NAMES = {"t", "t2", "t3", "学情测试", "冒烟测试", "视觉冒烟"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--names", default="", help="追加要删除的课程名（逗号分隔）")
    ap.add_argument("--orphans", action="store_true", help="同时删除课程记录已不存在的数据目录")
    args = ap.parse_args()
    names = JUNK_NAMES | {n.strip() for n in args.names.split(",") if n.strip()}

    import warnings

    warnings.filterwarnings("ignore")
    from sqlalchemy import func, select

    from app.core.config import DATA_DIR
    from app.core.database import SessionLocal, init_db
    from app.models.entities import Course
    from app.services.cleanup import delete_course

    init_db()
    db = SessionLocal()
    try:
        junk = [c for c in db.execute(select(Course)).scalars().all() if c.name in names]
        print(f"待删除测试课程：{len(junk)}")
        if args.dry_run:
            for c in junk:
                print(f"  - {c.name}（{c.id}）")
            return 0
        for c in junk:
            delete_course(db, c, DATA_DIR)
        db.commit()

        if args.orphans:  # 课程记录已不存在、但磁盘目录还在的孤儿数据目录
            import shutil

            alive = {c.data_dir for c in db.execute(select(Course)).scalars().all() if c.data_dir}
            for d in sorted(DATA_DIR.iterdir()) if DATA_DIR.is_dir() else []:
                looks_like_course = d.is_dir() and str(d) not in alive and (
                    (d / "uploads").exists() or (d / "textbook").exists()
                )
                if looks_like_course:
                    print(f"  孤儿数据目录：{d.name}" + ("" if args.dry_run else "（已删除）"))
                    if not args.dry_run:
                        shutil.rmtree(d, ignore_errors=True)

        left = db.execute(select(Course.name, func.count(Course.id)).group_by(Course.name)).all()
        print("剩余课程：", [(n, k) for n, k in left] or "（空）")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
