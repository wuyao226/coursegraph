"""SQLAlchemy 引擎与会话。"""
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings

engine = create_engine(
    settings.database_url,
    connect_args={"check_same_thread": False},  # SQLite + 多线程（FastAPI）
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    import app.models.entities  # noqa: F401 确保模型注册

    Base.metadata.create_all(engine)
    _migrate()


def _migrate() -> None:
    """轻量迁移：SQLite create_all 不改旧表，这里补列（幂等）。"""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "knowledge_nodes" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("knowledge_nodes")}
        for col, ddl in (
            ("audited", "BOOLEAN DEFAULT 0"),
            ("image", "JSON"),
            ("exam_hints", "JSON"),
        ):
            if col not in cols:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE knowledge_nodes ADD COLUMN {col} {ddl}"))
    if "ingest_jobs" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("ingest_jobs")}
        for col, ddl in (
            ("audio_path", "VARCHAR(500) DEFAULT ''"),
            ("focus_paths", "JSON"),
            ("alignment", "JSON"),
        ):
            if col not in cols:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE ingest_jobs ADD COLUMN {col} {ddl}"))
    if "app_settings" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("app_settings")}
        for col, ddl in (
            ("model_vision", "VARCHAR(100) DEFAULT ''"),
            ("routing_mode", "VARCHAR(20) DEFAULT ''"),
            ("local_vlm_url", "VARCHAR(300) DEFAULT ''"),
            ("local_vlm_model", "VARCHAR(100) DEFAULT ''"),
            ("local_text_model", "VARCHAR(100) DEFAULT ''"),
            ("deidentify", "BOOLEAN"),
            ("decay_days", "INTEGER DEFAULT 0"),
        ):
            if col not in cols:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE app_settings ADD COLUMN {col} {ddl}"))
    if "courses" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("courses")}
        if "bundle_key" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE courses ADD COLUMN bundle_key VARCHAR(100) DEFAULT ''"))
