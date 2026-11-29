"""单源建库真实验收：只上传课件、或只上传教材，走真实模型跑完整管线。

用途：验证「只有 PPT 或者课本也可以运行」不是 mock 出来的——真模型、真渲染（有 PowerPoint 时）、
真 SSE 阶段、真闸门与审计，最后检查溯源是否只含存在的那种证据。

用法（在 backend/ 下，用项目 venv）：
  .venv/Scripts/python scripts/e2e_single.py --courseware samples/ch3_transport.pptx \
      --name "仅课件实测" --chapter "第3章 传输层"
  .venv/Scripts/python scripts/e2e_single.py --textbook samples/courseware/教材_传输层.pdf \
      --name "仅教材实测" --chapter "第3章 传输层"

产物：backend/out/single/<名字>/（独立数据库、课程文件、.xmind、events.json）。
不会碰开发库；模型调用会花真实 token。
"""
import argparse
import json
import os
import re
import sys
import time
import zipfile
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _slug(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")[:40] or "single"


def _fail(message: str) -> None:
    print(f"\n❌ {message}", flush=True)
    raise SystemExit(1)


def main() -> int:
    ap = argparse.ArgumentParser(description="单源建库真实验收（只课件 / 只教材）")
    ap.add_argument("--courseware", default="", help="课件路径（.pptx/.ppt/.pdf）；与 --textbook 二选一")
    ap.add_argument("--textbook", default="", help="教材 PDF 路径；与 --courseware 二选一")
    ap.add_argument("--name", required=True, help="课程名")
    ap.add_argument("--chapter", required=True, help="章节名（导图根节点）")
    ap.add_argument("--out", default="", help="输出目录；默认 backend/out/single/<课程名>")
    ap.add_argument("--timeout", type=int, default=1800, help="最长等待秒数")
    args = ap.parse_args()

    if bool(args.courseware) == bool(args.textbook):
        _fail("必须且只能给 --courseware 或 --textbook 其中一个（这就是本次要验收的单源模式）")
    mode = "slides" if args.courseware else "textbook"
    source = Path(args.courseware or args.textbook).resolve()
    if not source.is_file():
        _fail(f"文件不存在：{source}")

    out = Path(args.out).resolve() if args.out else ROOT / "out" / "single" / _slug(args.name)
    out.mkdir(parents=True, exist_ok=True)

    # 独立库与用户目录：必须在导入 app 之前设置（config 在导入时就定 DATA_DIR / DATABASE_URL）
    os.environ["ZHIMAI_NO_BUNDLE_IMPORT"] = "1"
    os.environ["ZHIMAI_HOME"] = str(out)
    os.environ["DATABASE_URL"] = f"sqlite:///{(out / 'data' / 'zhimai.db').as_posix()}"
    os.environ.setdefault("PYTHONUTF8", "1")

    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.main import app
    from app.models.entities import IngestEvent, IngestJob, KnowledgeNode

    print(f"[single] 模式={mode} 文件={source.name} 输出={out}", flush=True)
    t0 = time.time()
    with TestClient(app) as c:
        course = c.post("/api/courses", json={"name": args.name}).json()
        field = "pptx_file" if mode == "slides" else "pdf_file"
        with ExitStack() as stack:
            fh = stack.enter_context(open(source, "rb"))
            r = c.post(
                f"/api/courses/{course['id']}/ingest",
                data={"chapter_name": args.chapter},
                files=[(field, (source.name, fh))],
            )
        if r.status_code != 200:
            _fail(f"上传失败 {r.status_code}：{r.text}")
        job_id = r.json()["job_id"]
        print(f"[single] 任务 {job_id} 已提交，等待真实模型…", flush=True)

        last = ""
        while True:
            job = c.get(f"/api/ingest/{job_id}").json()
            line = " | ".join(f"{s['label']}:{s['status']}" for s in job["stages"])
            if line != last:
                print(f"[{time.time() - t0:5.0f}s] {line}", flush=True)
                last = line
            if job["status"] != "running":
                break
            if time.time() - t0 > args.timeout:
                c.post(f"/api/ingest/{job_id}/cancel")
                _fail(f"超过 {args.timeout}s 仍未完成，已请求取消")
            time.sleep(3)

        final = job
        xmind = c.get(f"/api/courses/{course['id']}/export/xmind?include_pending=true")
        if xmind.status_code == 200:
            xp = out / f"{_slug(args.name)}.xmind"
            xp.write_bytes(xmind.content)
            with zipfile.ZipFile(xp) as z:
                print(f"[single] XMind 导出 {len(z.namelist())} 个文件 → {xp}", flush=True)

    # 结束后的检查（直接读库，不依赖接口）
    db = SessionLocal()
    try:
        job = db.get(IngestJob, job_id)
        stages = [s["status"] for s in job.stages]
        nodes = db.execute(select(KnowledgeNode)).scalars().all()
        sections = [n for n in nodes if n.kind == "section"]
        points = [n for n in nodes if n.kind == "point"]
        knowledge = [n for n in nodes if n.kind not in ("chapter", "section")]  # 章/节是结构节点，本来就没有溯源
        types = {s["type"] for n in knowledge for s in (n.sources or [])}
        no_source = [n.title for n in knowledge if not n.sources]
        pending = [n for n in nodes if n.pending_review]
        events = db.execute(
            select(IngestEvent).where(IngestEvent.job_id == job_id).order_by(IngestEvent.id)
        ).scalars().all()
        payload = [
            {"type": e.type, "data": e.data} for e in events
        ]
        (out / "events.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

        print("\n=== 结果 ===")
        print(f"状态: {job.status}  用时: {time.time() - t0:.0f}s  节点: {len(nodes)}"
              f"（节 {len(sections)} / 知识点 {len(points)}）")
        print(f"溯源类型: {sorted(types)}  待人工: {len(pending)}  无溯源节点: {len(no_source)}")
        print(f"章节: {[n.title for n in sections]}")
        for label in ("logs", "alignments"):
            items = [e.data for e in events if (e.type == ("log" if label == "logs" else "alignment"))]
            if items:
                print(f"{label}:")
                for it in items[-10:]:
                    print("  -", it.get("message") or f"{it.get('section')} {it.get('status')} {it.get('detail','')}")

        if job.status != "done":
            _fail(f"建库未成功：{job.status} / {job.error}")
        if stages != ["done"] * 6:
            _fail(f"阶段没有全部完成：{stages}")
        if not points:
            _fail("没有生成任何知识点")
        if no_source:
            _fail(f"有节点缺溯源：{no_source[:5]}")
        expected = {"ppt"} if mode == "slides" else {"textbook"}
        if types != expected:
            _fail(f"溯源类型不纯：期望 {expected}，实际 {types}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
