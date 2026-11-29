"""样板课打包与导入（P6 · 6.3，PLAN §九「预置样板课秒级加载」）。

一个样板课就是一个 zip：

    bundle.json   课程元信息、知识树、掌握度、抽查历史与对话、建库任务、审计日志、来源说明
    data/…        学习时真正用得到的课程数据：教材页缓存与目录树（「教材原文」抽屉、判分依据）、
                  嵌入图资源（figure 节点）、录音转写

不含幻灯片渲染图、逐页视觉缓存与上传原件——那些只在建库时用得上，是体积大头。

打包与导入都只是读写，不调模型：一门三十页课件的样板课导入不到一秒。
启动时自动导入 samples/bundles/*.zip 里「课程表中还没有」的包（按 bundle_key 认）；
样板课被删除后，下次启动会重新出现。
"""
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import BACKEND_DIR, DATA_DIR
from app.models.entities import (
    AuditChangeLog,
    Course,
    IngestJob,
    KnowledgeNode,
    MasteryHistory,
    MasteryState,
    QuizMessage,
    QuizSession,
    _uid,
)

FORMAT = "zhimai-course-bundle"
FORMAT_VERSION = 1
APP_VERSION = "0.1.0"   # 与 main.py 里的版本一致
BUNDLES_DIR = BACKEND_DIR / "samples" / "bundles"
# 课程数据目录里要进包的文件（相对课程数据目录）
_INCLUDE_GLOBS = ("textbook/pages/*.txt", "textbook/toc.json", "resources/*", "audio/transcript.json")


def make_bundle_key(name: str, chapter: str) -> str:
    """稳定的包标识：只用 ASCII 字母数字与连字符。

    中文课程名里往往只剩零星几个 ASCII 字符（「第3章」只剩一个 3），这样的短串没有区分度，
    退回内容哈希——同样输入得到同样键，换一门课就是另一个键。
    """
    import hashlib
    import re

    slug = re.sub(r"[^a-z0-9]+", "-", f"{name}-{chapter}".lower()).strip("-")
    if len(slug) >= 6:
        return slug[:60]
    return "course-" + hashlib.sha1(f"{name}|{chapter}".encode()).hexdigest()[:12]


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------- 打包 ----------

def pack_course(db: Session, course: Course, out_path: Path, bundle_key: str = "") -> dict:
    """把一门已建好的课程写成样板课 zip。返回摘要（节点数、文件数、字节数）。"""
    nodes = db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course.id).order_by(KnowledgeNode.order_idx)
    ).scalars().all()
    node_ids = [n.id for n in nodes]
    jobs = db.execute(select(IngestJob).where(IngestJob.course_id == course.id)).scalars().all()
    job_ids = [j.id for j in jobs]
    logs = db.execute(select(AuditChangeLog).where(AuditChangeLog.job_id.in_(job_ids))).scalars().all() if job_ids else []
    sessions = db.execute(select(QuizSession).where(QuizSession.node_id.in_(node_ids))).scalars().all() if node_ids else []
    messages = (
        db.execute(select(QuizMessage).where(QuizMessage.session_id.in_([s.id for s in sessions]))).scalars().all()
        if sessions else []
    )
    data_dir = Path(course.data_dir)
    files = sorted(
        p for pattern in _INCLUDE_GLOBS for p in data_dir.glob(pattern) if p.is_file()
    )
    meta = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "bundle_key": bundle_key or make_bundle_key(course.name, course.chapter),
        "packed_at": datetime.now(timezone.utc).isoformat(),
        "app_version": APP_VERSION,
        "course": {
            "name": course.name, "chapter": course.chapter, "is_medical": course.is_medical,
            "created_at": _iso(course.created_at),
        },
        "jobs": [{
            "id": j.id, "chapter_name": j.chapter_name, "status": j.status, "stages": j.stages or [],
            "total_pages": j.total_pages, "alignment": j.alignment or [],
            "created_at": _iso(j.created_at), "finished_at": _iso(j.finished_at),
        } for j in jobs],
        "nodes": [{
            "id": n.id, "parent_id": n.parent_id, "order_idx": n.order_idx, "title": n.title, "kind": n.kind,
            "content": n.content, "sources": n.sources or [], "priority": n.priority, "labels": n.labels or [],
            "exam_hints": n.exam_hints or [], "pending_review": n.pending_review, "audited": n.audited,
            "image": n.image, "gate_errors": n.gate_errors or [], "created_at": _iso(n.created_at),
        } for n in nodes],
        "mastery": [{
            "node_id": m.node_id, "state": m.state, "streak": m.streak,
            "last_quiz_at": _iso(m.last_quiz_at), "updated_at": _iso(m.updated_at),
        } for m in db.execute(select(MasteryState).where(MasteryState.node_id.in_(node_ids))).scalars()] if node_ids else [],
        "history": [{
            "node_id": h.node_id, "verdict": h.verdict, "score": h.score, "created_at": _iso(h.created_at),
        } for h in db.execute(select(MasteryHistory).where(MasteryHistory.course_id == course.id)).scalars()],
        "sessions": [{
            "id": s.id, "node_id": s.node_id, "status": s.status, "hint_level": s.hint_level,
            "created_at": _iso(s.created_at),
        } for s in sessions],
        "messages": [{
            "id": msg.id, "session_id": msg.session_id, "role": msg.role, "content": msg.content,
            "result": msg.result, "created_at": _iso(msg.created_at),
        } for msg in messages],
        "audit_logs": [{
            "job_id": lg.job_id, "node_title": lg.node_title, "action": lg.action,
            "before_title": lg.before_title, "before_content": lg.before_content,
            "after_title": lg.after_title, "after_content": lg.after_content,
            "reason": lg.reason, "evidence_pages": lg.evidence_pages, "created_at": _iso(lg.created_at),
        } for lg in logs],
        "files": [f"data/{p.relative_to(data_dir).as_posix()}" for p in files],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bundle.json", json.dumps(meta, ensure_ascii=False, indent=1))
        for p in files:
            zf.write(p, f"data/{p.relative_to(data_dir).as_posix()}")
    return {"path": str(out_path), "bundle_key": meta["bundle_key"], "nodes": len(nodes),
            "files": len(files), "bytes": out_path.stat().st_size}


# ---------- 导入 ----------

class BundleError(RuntimeError):
    """样板课包无法导入；str(e) 是中文说明。"""


def read_bundle_meta(zip_path: Path) -> dict:
    """只读 bundle.json（启动时用来判断「这个包是否已经导入」）。"""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            meta = json.loads(zf.read("bundle.json"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as e:
        raise BundleError(f"不是有效的样板课包（缺 bundle.json 或 zip 已损坏）：{zip_path.name}") from e
    if meta.get("format") != FORMAT or meta.get("version") != FORMAT_VERSION:
        raise BundleError(f"样板课包格式不认识（{meta.get('format')} v{meta.get('version')}）：{zip_path.name}")
    if not meta.get("bundle_key") or not meta.get("nodes"):
        raise BundleError(f"样板课包缺少 bundle_key 或节点：{zip_path.name}")
    return meta


def import_bundle(db: Session, zip_path: Path, data_root: Path | None = None) -> Course:
    """把样板课包导入成一门新课程。所有主键重新生成（同一份包导入多次互不冲突），引用关系保持一致。"""
    meta = read_bundle_meta(zip_path)
    data_root = Path(data_root) if data_root else DATA_DIR
    course = Course(
        id=_uid(), name=meta["course"]["name"], chapter=meta["course"].get("chapter") or "",
        is_medical=bool(meta["course"].get("is_medical")), bundle_key=meta["bundle_key"],
        created_at=_dt(meta["course"].get("created_at")) or datetime.now(timezone.utc),
    )
    course.data_dir = str(data_root / course.id)
    node_id = {n["id"]: _uid() for n in meta["nodes"]}
    job_id = {j["id"]: _uid() for j in meta["jobs"]}
    session_id = {s["id"]: _uid() for s in meta["sessions"]}
    db.add(course)
    db.flush()

    for j in meta["jobs"]:
        db.add(IngestJob(
            id=job_id[j["id"]], course_id=course.id, chapter_name=j["chapter_name"], status=j["status"],
            stages=j["stages"], total_pages=j["total_pages"], alignment=j["alignment"],
            created_at=_dt(j["created_at"]) or datetime.now(timezone.utc), finished_at=_dt(j["finished_at"]),
        ))
    # 父节点先入库（SQLite 默认不强制外键，但保持顺序可以让树自始至终是一致的）
    pending = list(meta["nodes"])
    placed: set[str] = set()
    while pending:
        progressed = False
        for n in list(pending):
            if n["parent_id"] is None or n["parent_id"] in placed:
                db.add(KnowledgeNode(
                    id=node_id[n["id"]], course_id=course.id,
                    parent_id=node_id[n["parent_id"]] if n["parent_id"] else None,
                    order_idx=n["order_idx"], title=n["title"], kind=n["kind"], content=n["content"],
                    sources=n["sources"], priority=n["priority"], labels=n["labels"], exam_hints=n["exam_hints"],
                    pending_review=n["pending_review"], audited=n["audited"], image=n["image"],
                    gate_errors=n["gate_errors"], created_at=_dt(n["created_at"]) or datetime.now(timezone.utc),
                ))
                placed.add(n["id"])
                pending.remove(n)
                progressed = True
        if not progressed:  # 孤儿节点（父节点不在包里）：挂到章下，不让整门课导不进来
            for n in pending:
                n["parent_id"] = None
    for m in meta["mastery"]:
        if m["node_id"] in node_id:
            db.add(MasteryState(
                node_id=node_id[m["node_id"]], state=m["state"], streak=m["streak"],
                last_quiz_at=_dt(m["last_quiz_at"]), updated_at=_dt(m["updated_at"]) or datetime.now(timezone.utc),
            ))
    for h in meta["history"]:
        if h["node_id"] in node_id:
            db.add(MasteryHistory(
                course_id=course.id, node_id=node_id[h["node_id"]], verdict=h["verdict"], score=h["score"],
                created_at=_dt(h["created_at"]) or datetime.now(timezone.utc),
            ))
    for s in meta["sessions"]:
        if s["node_id"] in node_id:
            db.add(QuizSession(
                id=session_id[s["id"]], node_id=node_id[s["node_id"]], status=s["status"],
                hint_level=s["hint_level"], created_at=_dt(s["created_at"]) or datetime.now(timezone.utc),
            ))
    for msg in meta["messages"]:
        if msg["session_id"] in session_id:
            db.add(QuizMessage(
                session_id=session_id[msg["session_id"]], role=msg["role"], content=msg["content"],
                result=msg["result"], created_at=_dt(msg["created_at"]) or datetime.now(timezone.utc),
            ))
    for lg in meta["audit_logs"]:
        db.add(AuditChangeLog(
            job_id=job_id.get(lg["job_id"], ""), node_title=lg["node_title"], action=lg["action"],
            before_title=lg["before_title"], before_content=lg["before_content"],
            after_title=lg["after_title"], after_content=lg["after_content"], reason=lg["reason"],
            evidence_pages=lg["evidence_pages"], created_at=_dt(lg["created_at"]) or datetime.now(timezone.utc),
        ))
    db.flush()

    target = Path(course.data_dir)
    (target / "uploads").mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            if not name.startswith("data/") or name.endswith("/"):
                continue
            rel = name[len("data/"):]
            dest = (target / rel).resolve()
            if not dest.is_relative_to(target.resolve()):  # 包里的路径不许逃出课程目录
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(name))
    db.commit()
    return course


def import_sample_bundles(db: Session | None = None, bundles_dir: Path | None = None,
                          data_root: Path | None = None) -> list[str]:
    """启动钩子：导入尚未导入的样板课包，返回新导入的课程名。

    单个包损坏只跳过它（记到 stderr），不能让整个服务起不来；单测进程不自动导入（ZHIMAI_NO_BUNDLE_IMPORT）。
    """
    import os
    import sys

    if os.environ.get("ZHIMAI_NO_BUNDLE_IMPORT") == "1":
        return []
    from app.core.database import SessionLocal

    own_session = db is None
    db = db or SessionLocal()
    root = Path(bundles_dir) if bundles_dir else BUNDLES_DIR
    imported: list[str] = []
    try:
        existing = set(
            db.execute(select(Course.bundle_key).where(Course.bundle_key != "")).scalars()
        )
        for zip_path in sorted(root.glob("*.zip")):
            try:
                meta = read_bundle_meta(zip_path)
                if meta["bundle_key"] in existing:
                    continue
                import_bundle(db, zip_path, data_root)
                existing.add(meta["bundle_key"])
                imported.append(meta["course"]["name"])
            except Exception as e:  # noqa: BLE001 启动不能被一个坏包拖死
                print(f"[samples] 样板课包跳过：{zip_path.name}（{type(e).__name__}: {str(e)[:120]}）",
                      file=sys.stderr)
    finally:
        if own_session:
            db.close()
    return imported
