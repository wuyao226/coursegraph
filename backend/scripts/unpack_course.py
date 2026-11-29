"""把样板课 zip 导入开发库（P6 · 6.3）。

用法：cd backend && .venv/Scripts/python scripts/unpack_course.py samples/bundles/xxx.zip
服务启动时会自动导入 samples/bundles/ 下还没导入的包；这个脚本用于手动恢复，或导入放在别处的包。
同一份包可以导入多次（每次是一门新课程，主键重新生成）。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.database import SessionLocal, init_db  # noqa: E402
from app.services.bundles import import_bundle  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    zip_path = Path(sys.argv[1])
    if not zip_path.is_absolute():
        zip_path = ROOT / zip_path
    init_db()
    db = SessionLocal()
    try:
        course = import_bundle(db, zip_path)
        print(f"已导入：{course.name} ｜ {course.chapter or '（无章节）'} ｜ id={course.id}")
        print(f"  打开：http://localhost:3000/course/{course.id}/study")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
