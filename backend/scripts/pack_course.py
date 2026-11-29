"""把一门已建好的课程打包成样板课（P6 · 6.3，PLAN §九「预置样板课秒级加载」）。

用法：
  cd backend && .venv/Scripts/python scripts/pack_course.py --list                 # 列出课程与 id
  cd backend && .venv/Scripts/python scripts/pack_course.py <course_id>            # 打包到 samples/bundles/
  cd backend && .venv/Scripts/python scripts/pack_course.py <course_id> -o 别处.zip --key my-key

产物是一个 zip（bundle.json + data/）。放进 backend/samples/bundles/ 后，服务启动时会自动
导入成「样板课」；样板的课件与教材必须是自己制作或有授权的（PLAN §十.6）。
只调模型一次都不用：打包只是把库里现成的知识树和教材缓存写进 zip。
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.database import SessionLocal, init_db  # noqa: E402
from app.models.entities import Course, KnowledgeNode  # noqa: E402
from app.services.bundles import BUNDLES_DIR, make_bundle_key, pack_course  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="把一门已建好的课程打包成样板课 zip")
    ap.add_argument("course_id", nargs="?", help="课程 id（--list 可查）")
    ap.add_argument("--list", action="store_true", help="列出全部课程与 id")
    ap.add_argument("-o", "--out", default="", help="输出路径（默认 samples/bundles/<key>.zip）")
    ap.add_argument("--key", default="", help="样板课标识；默认由课程名与章节生成")
    args = ap.parse_args()

    init_db()
    db = SessionLocal()
    try:
        courses = db.query(Course).order_by(Course.created_at).all()
        if args.list:
            for c in courses:
                points = db.query(KnowledgeNode).filter_by(course_id=c.id, kind="point").count()
                print(f"{c.id}  {c.name} ｜ {c.chapter or '（未建库）'} ｜ {points} 个知识点"
                      + ("  ｜ 样板课" if c.bundle_key else ""))
            return 0
        course = next((c for c in courses if c.id == args.course_id), None)
        if course is None:
            print(f"没找到课程 {args.course_id!r}；用 --list 查看")
            return 1
        key = args.key or make_bundle_key(course.name, course.chapter)
        out = Path(args.out) if args.out else BUNDLES_DIR / f"{key}.zip"
        if not out.is_absolute():
            out = ROOT / out
        info = pack_course(db, course, out, bundle_key=key)
    finally:
        db.close()
    print(f"已打包：{info['path']}")
    print(f"  标识 {info['bundle_key']} ｜ {info['nodes']} 个节点 ｜ {info['files']} 个文件 ｜ "
          f"{info['bytes'] / 1024:.0f} KB")
    if out.parent == BUNDLES_DIR:
        print("  放在 samples/bundles/ 下：下次启动服务时自动导入为样板课")
    return 0


if __name__ == "__main__":
    sys.exit(main())
