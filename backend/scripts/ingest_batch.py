"""按文件夹批量建章：一门课的多章课件一次建完（P6 · 多章累积的批量入口）。

为什么要串行：一章建库里有 PowerPoint 渲染、VLM 逐页看图、强模型对齐与审计，都是重活；
并发跑几章只会互相抢资源、还可能一起超时。脚本按文件名顺序一章一章来，一章失败默认停下。

用法：
  cd backend && .venv/Scripts/python scripts/ingest_batch.py \
      --course <课程id> --dir <课件目录> --textbook <教材.pdf>
      可选：--pattern "*.pptx" "*.ppt"（默认都要）、--base http://127.0.0.1:8000、
            --keep-going（一章失败继续后面的）、--dry-run（只列出计划，不上传）
      不给 --textbook 时按「仅课件」单源模式逐章建库（溯源只用 PPT）

约定：
  - 每个课件文件 = 一章；章名默认取文件名（去掉「课件/courseware/slides/deck」前缀与扩展名），
    例如「第二十九章 影响血液及造血器官的药物.pptx」→「第二十九章 影响血液及造血器官的药物」。
  - 同一门课里重复建**同名章**只替换该章（标题里的「第N章/节/讲/单元」决定是不是同一章），
    其它章与学情保留；所以补建、重跑都不会把已有章节冲掉。
  - 教材只用一份（整本），每章上传时自动带上，不用手动重复选。
  - 例：
      .venv/Scripts/python scripts/ingest_batch.py --course 6f47be6b31e4 \
          --dir D:/课件/药理学 --textbook D:/课件/药理学教材.pdf --dry-run
      .venv/Scripts/python scripts/ingest_batch.py --course 6f47be6b31e4 \
          --dir D:/课件/药理学 --textbook D:/课件/药理学教材.pdf
"""
import argparse
import json
import re
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.pipeline.runner import _chapter_key  # noqa: E402

COURSEWARE_SUFFIXES = (".pptx", ".ppt", ".pdf")
DEFAULT_PATTERNS = ("*.pptx", "*.ppt")
_PREFIX = re.compile(r"^(?:课件|courseware|slides|deck)[_\-—·\s]*", re.I)


def _natural(name: str):
    """自然排序：第2章排在 第10章 前面（按数字段而不是字符串比）。"""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def plan(dir_path: Path, patterns: list[str]) -> list[tuple[Path, str]]:
    files: list[Path] = []
    for pattern in patterns:
        files += [p for p in dir_path.glob(pattern) if p.is_file() and not p.name.startswith(".")]
    seen: dict[Path, None] = {}
    for f in sorted(files, key=lambda p: _natural(p.name)):
        seen.setdefault(f.resolve(), None)
    out: list[tuple[Path, str]] = []
    for f in seen:
        chapter = _PREFIX.sub("", f.stem).strip() or f.stem
        out.append((f, chapter))
    return out


def _job_stage_line(job: dict) -> str:
    return " | ".join(f"{s['label']}:{s['status']}" for s in job["stages"])


def build_one(c: httpx.Client, base: str, cid: str, deck: Path, chapter: str, textbook: Path | None) -> dict:
    t0 = time.time()
    files = []
    with ExitStack() as stack:
        df = stack.enter_context(open(deck, "rb"))
        files.append(("pptx_file", (deck.name, df)))
        if textbook is not None:   # 不给教材 = 仅课件模式（单源）
            tf = stack.enter_context(open(textbook, "rb"))
            files.append(("pdf_file", (textbook.name, tf)))
        r = c.post(f"{base}/api/courses/{cid}/ingest", data={"chapter_name": chapter},
                   files=files, timeout=httpx.Timeout(300, connect=10))
    r.raise_for_status()
    job_id = r.json()["job_id"]
    last = ""
    while True:
        job = c.get(f"{base}/api/ingest/{job_id}").json()
        line = _job_stage_line(job)
        if line != last:
            print(f"    [{time.time() - t0:4.0f}s] {line}", flush=True)
            last = line
        if job["status"] != "running":
            break
        time.sleep(3)
    return {"job": job, "seconds": int(time.time() - t0)}


def chapter_points(c: httpx.Client, base: str, cid: str, chapter: str) -> int:
    """这门课里该章（按「第N章」归一化）下有多少知识点——用来核对「累积而不是覆盖」。"""
    outline = c.get(f"{base}/api/courses/{cid}/outline").json()["nodes"]
    key = _chapter_key(chapter)
    for root in outline:
        if root["kind"] == "chapter" and _chapter_key(root["title"]) == key:
            def count(nodes):
                return sum((1 if n["kind"] == "point" else 0) + count(n["children"]) for n in nodes)
            return count(root["children"])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="按文件夹批量建章（一门课的多个课件）")
    ap.add_argument("--course", required=True, help="课程 id（S1 卡片或 scripts/pack_course.py --list 可查）")
    ap.add_argument("--dir", required=True, help="课件目录（每章一个文件）")
    ap.add_argument("--textbook", default="", help="教材 PDF（整本，每章共用）；不给则按仅课件模式逐章建库")
    ap.add_argument("--pattern", nargs="*", default=list(DEFAULT_PATTERNS), help="课件文件名通配（默认 *.pptx *.ppt）")
    ap.add_argument("--base", default="http://127.0.0.1:8000", help="后端地址（可能是 8000/8100…）")
    ap.add_argument("--keep-going", action="store_true", help="一章失败继续建后面的章（默认停下）")
    ap.add_argument("--dry-run", action="store_true", help="只列出计划，不上传、不建库")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    dir_path = Path(args.dir)
    textbook = Path(args.textbook) if args.textbook else None
    if not dir_path.is_dir():
        print(f"课件目录不存在：{dir_path}")
        return 2
    if textbook is not None and not textbook.is_file():
        print(f"教材不存在：{textbook}")
        return 2

    c = httpx.Client(timeout=httpx.Timeout(60, connect=10))
    try:
        course = c.get(f"{base}/api/courses/{args.course}").json()
    except Exception as e:  # noqa: BLE001
        print(f"连不上后端 {base} 或课程不存在：{e}")
        return 2
    print(f"课程：{course['name']}（{course['chapter'] or '未建库'}）｜已有 {course['stats']['total_points']} 个知识点")
    print(f"教材：{textbook if textbook else '无（仅课件模式）'}")

    items = plan(dir_path, args.pattern)
    if not items:
        print(f"目录里没有匹配 {args.pattern} 的课件：{dir_path}")
        return 2
    print(f"计划建 {len(items)} 章（按文件名顺序串行）：")
    for i, (f, chapter) in enumerate(items, 1):
        print(f"  {i}. {f.name}  → 章名「{chapter}」")
    if args.dry_run:
        print("（--dry-run：只列计划）")
        return 0

    results: list[dict] = []
    for i, (deck, chapter) in enumerate(items, 1):
        print(f"\n── [{i}/{len(items)}] {deck.name} → 「{chapter}」──")
        try:
            out = build_one(c, base, args.course, deck, chapter, textbook)
        except Exception as e:  # noqa: BLE001
            print(f"    ✗ 请求失败：{type(e).__name__}: {str(e)[:200]}")
            results.append({"chapter": chapter, "ok": False, "detail": f"{type(e).__name__}: {str(e)[:120]}", "seconds": 0})
            if not args.keep_going:
                print("→ 已停止（加 --keep-going 可继续后面的章）")
                break
            continue
        job = out["job"]
        points = chapter_points(c, base, args.course, chapter) if job["status"] == "done" else 0
        ok = job["status"] == "done"
        print(f"    {'✓' if ok else '✗'} {job['status']}｜本章 {points} 个知识点｜{out['seconds']} 秒"
              + ("" if ok else f"｜{job.get('error', '')[:160]}"))
        for s in job["stages"]:
            print(f"       {s['label']}：{s['detail']}")
        results.append({"chapter": chapter, "ok": ok, "points": points,
                        "detail": job.get("error", "") or "；".join(s["detail"] for s in job["stages"] if s["detail"]),
                        "seconds": out["seconds"]})
        if not ok and not args.keep_going:
            print("→ 已停止（加 --keep-going 可继续后面的章）")
            break

    print("\n== 汇总 ==")
    for r in results:
        print(f"  {'✓' if r['ok'] else '✗'} {r['chapter'][:40]}｜{r['seconds']}s"
              + (f"｜{r['points']} 个知识点" if r.get("points") else "") + ("" if r["ok"] else f"｜{r['detail']}"))
    total = c.get(f"{base}/api/courses/{args.course}").json()["stats"]
    print(f"课程现在共 {total['total_points']} 个知识点：{json.dumps(total['counts'], ensure_ascii=False)}")
    ok = all(r["ok"] for r in results)
    print("全部完成" if ok else "有未完成的章（见上）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())