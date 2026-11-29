"""真实端到端联调：真实模型 + 本机渲染 + 录音/考点资料 + 抽查 + 导出 + golden 指标 + token 用量。

走真实应用（TestClient 进程内，与启动 uvicorn 等价）和开发库——跑完这门课会留在库里，
可以直接在界面里打开继续抽查。每次运行先删除同名的旧课程再重建（会花真实 token）。

用法：
  # 内置示例（6 页课件 + 220 页教材），产物在 backend/out/e2e/
  cd backend && HF_HUB_OFFLINE=1 .venv/Scripts/python scripts/e2e_real.py --audio samples/lecture_ch3.wav
  # 任意一门课：材料放进一个目录，产物在 backend/out/e2e/<课程名>/
  cd backend && .venv/Scripts/python scripts/e2e_real.py --course-dir path/to/course [--name 课程名] [--chapter 第3章]

课程目录约定（按文件名前缀区分角色；扩展名不区分大小写）：
  课件.pptx / 课件.ppt / 课件.pdf    必选，一章一个文件（或 courseware.* / slides.* / deck.*）
  教材.pdf                           必选（或 textbook.*）
  录音.*                             可选：音频，或已有的转写 txt/srt/vtt/json（或 audio.* / lecture.* / transcript.*）
  其余 pdf / docx / txt / md         可选：期末重点、往年真题（「重点/」「真题/」子目录里的也算）
  golden*.json / golden*.yaml        可选：人工核对过的标准答案，有就评测两项指标
"""
import argparse
import asyncio
import io
import json
import re
import sys
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import fitz

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SAMPLES = ROOT / "samples"
OUT = ROOT / "out" / "e2e"
COURSE_NAME = "计算机网络（真实联调）"
CHAPTER = "第3章 传输层"

COURSEWARE_EXTS = {".pptx", ".ppt", ".pdf"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".wma", ".mp4", ".mkv", ".amr",
              ".txt", ".srt", ".vtt", ".json"}
FOCUS_EXTS = {".pdf", ".docx", ".txt", ".md"}
GOLDEN_EXTS = {".json", ".yaml", ".yml"}
_PREFIXES = {
    "courseware": ("课件", "courseware", "slides", "deck"),
    "textbook": ("教材", "textbook"),
    "audio": ("录音", "audio", "lecture", "transcript"),
}

FOCUS_PDF = """《计算机网络》期末重点（第3章 传输层）
一、选择题：UDP 与 TCP 的特点对比（无连接/面向连接、尽最大努力交付/可靠传输、面向报文/面向字节流）。
二、填空题：UDP 校验和的计算范围，伪首部的作用与长度。
三、简答题（必考）：TCP 三次握手的过程，并结合流程图说明为什么不能采用两次握手。
四、简答题：TCP 四次挥手的过程，TIME_WAIT 状态等待 2MSL 的原因。
五、计算题：停止等待协议的信道利用率。
"""
EXAM_TXT = """2024-2025 学年《计算机网络》期末真题（节选）
一、选择题：下列关于 UDP 的说法正确的是（ ）。
二、简答题：画出 TCP 三次握手的过程图，并说明为什么不能使用两次握手。（12 分）
三、简答题：简述 TCP 连接释放的过程以及 TIME_WAIT 等待 2MSL 的目的。（8 分）
"""
LECTURE_TXT = """[00:00] 同学们好，今天我们讲第三章传输层。
[00:12] 传输层为应用进程之间提供端到端的逻辑通信，这一章主要有两个协议，UDP 和 TCP。
[00:26] 先看 UDP。UDP 是无连接的，发送数据之前不需要建立连接，它尽最大努力交付，不保证可靠，而且是面向报文的，保留应用层给的边界。
[00:52] UDP 没有拥塞控制，支持一对一、一对多、多对多的通信，首部只有八个字节，开销很小。这一块主要出选择题。
[01:12] 再看 UDP 的校验。发送方在数据前面加一个十二字节的伪首部，和首部、数据一起计算校验和。注意，伪首部只用于计算校验，并不真正交给网络层传输，这个细节要记住。
[01:40] 接下来是 TCP，这是本章的重点。TCP 是面向连接的、可靠的、面向字节流的传输层协议，提供全双工通信，只能是点对点，一对一。
[02:00] TCP 建立连接要经过三次握手。第一步，客户端发送一个 SYN 报文，序号是 x。第二步，服务端回复 SYN 加 ACK，确认号是 x 加一，同时带上自己的序号 y。第三步，客户端再回一个 ACK，确认号是 y 加一。这三步大家一定要记住。
[02:38] 那为什么不能两次握手？这个必考，画个星号。如果只握手两次，一个已经失效的连接请求报文突然传到了服务端，服务端以为是新的请求，发出确认就建立了连接，但客户端并没有发数据，服务端就一直等着，白白浪费了资源。所以要三次握手，让客户端最后确认一次。这道题经常出大题，大家要会画图并且说明原因。
[03:26] 最后简单说一下释放连接。TCP 释放连接要四次挥手，主动关闭的一方发完最后一个 ACK 之后，要等待两倍的 MSL，也就是两倍的报文最大生存时间，这个状态叫 TIME_WAIT，注意看图。
[03:50] 本章的重点就是三次握手和为什么不能两次握手，其它的以选择题为主。下课。
"""
BAD_ANSWER = "不知道，好像不用握手吧，发过去就行了。"


@dataclass
class CourseInput:
    """一门课的全部输入材料。"""
    name: str
    chapter: str
    courseware: Path
    textbook: Path
    audio: Path | None = None
    focus: list[Path] = field(default_factory=list)
    golden: Path | None = None
    out_dir: Path = OUT


def say(msg: str) -> None:
    print(msg, flush=True)


def _slug(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")[:40] or "course"


def _pick(files: list[Path], kind: str, exts: set[str], exclude=()) -> Path | None:
    """先按文件名前缀找，找不到返回 None（调用方再决定要不要退回「只剩一个」的推断）。"""
    hits = [f for f in files if f.suffix.lower() in exts and f.stem.lower().startswith(_PREFIXES[kind])
            and f not in exclude]
    return sorted(hits)[0] if hits else None


def resolve_course_dir(folder: Path, name: str = "", chapter: str = "") -> CourseInput:
    """把一个材料目录解析成 CourseInput；材料缺失或角色分不清时给出改名指引。"""
    if not folder.is_dir():
        raise SystemExit(f"课程目录不存在：{folder}")
    top = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))

    courseware = _pick(top, "courseware", COURSEWARE_EXTS)
    office = [f for f in top if f.suffix.lower() in {".pptx", ".ppt"}]
    if courseware is None and len(office) == 1:  # 只有一个 Office 课件：不必改名
        courseware = office[0]
    if courseware is None:
        raise SystemExit(
            "没找到课件：请把课件命名为「课件.pptx」（也支持 .ppt / .pdf，或 courseware.*、slides.*、deck.*），一章一个文件"
        )
    textbook = _pick(top, "textbook", {".pdf"}, exclude={courseware})
    rest_pdf = [f for f in top if f.suffix.lower() == ".pdf" and f != courseware]
    if textbook is None and len(rest_pdf) == 1:  # 只剩一个 PDF：那只能是教材
        textbook = rest_pdf[0]
    if textbook is None:
        raise SystemExit("没找到教材：请把教材 PDF 命名为「教材.pdf」（或 textbook.pdf）")
    audio = _pick(top, "audio", AUDIO_EXTS, exclude={courseware, textbook})
    golden = next((f for f in top if f.stem.lower().startswith("golden") and f.suffix.lower() in GOLDEN_EXTS), None)
    taken = {courseware, textbook, audio, golden}
    focus = [f for f in top if f.suffix.lower() in FOCUS_EXTS and f not in taken]
    for sub in ("重点", "真题", "focus"):
        if (folder / sub).is_dir():
            focus += sorted(p for p in (folder / sub).rglob("*") if p.is_file() and p.suffix.lower() in FOCUS_EXTS)

    name = name or folder.resolve().name
    if not chapter:
        # 章节名没指定：拿课件文件名顶上，但去掉「课件」这类角色前缀（「课件_传输层」→「传输层」）。
        # 章节名会成为导图的根节点，像「第3章 传输层」这样的规范名称还是建议用 --chapter 明确给出。
        chapter = re.sub(r"^(?:课件|courseware|slides|deck)[_\-·\s]*", "", courseware.stem, flags=re.I).strip() \
            or courseware.stem
        say(f"提示：没有指定 --chapter，章节名暂用「{chapter}」（来自课件文件名）；导图的根节点就是它，"
            "建议显式指定，如 --chapter \"第3章 传输层\"")
    return CourseInput(name=name, chapter=chapter, courseware=courseware, textbook=textbook, audio=audio,
                       focus=focus, golden=golden, out_dir=OUT / _slug(name))


def default_course(audio_arg: str) -> CourseInput:
    """内置示例：6 页课件 + 220 页教材 + e2e 夹具（期末重点 PDF、真题 txt、讲稿转写）。"""
    OUT.mkdir(parents=True, exist_ok=True)
    focus_pdf, exam_txt, lecture_txt = OUT / "期末重点.pdf", OUT / "往年真题.txt", OUT / "lecture.txt"
    if not focus_pdf.exists():
        doc = fitz.open()
        doc.new_page().insert_textbox(fitz.Rect(56, 72, 540, 780), FOCUS_PDF, fontsize=12, fontname="china-s")
        doc.save(str(focus_pdf))
        doc.close()
    exam_txt.write_text(EXAM_TXT, encoding="utf-8")
    lecture_txt.write_text(LECTURE_TXT, encoding="utf-8")
    audio = Path(audio_arg) if audio_arg else lecture_txt
    if not audio.is_absolute():
        audio = ROOT / audio
    return CourseInput(name=COURSE_NAME, chapter=CHAPTER, courseware=SAMPLES / "ch3_transport.pptx",
                       textbook=SAMPLES / "textbook_cn.pdf", audio=audio, focus=[focus_pdf, exam_txt])


def poll_job(c, job_id: str, t0: float) -> dict:
    last = ""
    while True:
        job = c.get(f"/api/ingest/{job_id}").json()
        line = " | ".join(f"{s['label']}:{s['status']}" for s in job["stages"])
        if line != last:
            say(f"[{time.time() - t0:4.0f}s] {line}")
            last = line
        if job["status"] != "running":
            return job
        time.sleep(3)


def dump_events(job_id: str, t0: float) -> list:
    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.models.entities import IngestEvent, IngestJob

    db = SessionLocal()
    try:
        job = db.get(IngestJob, job_id)
        start = job.created_at
        events = db.execute(
            select(IngestEvent).where(IngestEvent.job_id == job_id).order_by(IngestEvent.id)
        ).scalars().all()
        out = []
        for ev in events:
            rel = (ev.created_at - start).total_seconds() if ev.created_at and start else 0
            d = ev.data or {}
            if ev.type == "alignment":
                say(f"   [{rel:4.0f}s] {d.get('status'):8} {d.get('section')} {d.get('ppt', '')}↔{d.get('textbook', '')} {d.get('detail', '')}")
            elif ev.type == "log":
                say(f"   [{rel:4.0f}s] log  {d.get('message', '')}")
            out.append({"t": round(rel, 1), "type": ev.type, "data": d})
        return out
    finally:
        db.close()


def dump_outline(c, cid: str) -> tuple[list, dict]:
    outline = c.get(f"/api/courses/{cid}/outline").json()
    mark = {"mastered": "🟢", "reviewing": "🟡", "weak": "🔴", "unseen": "⚪"}
    lines, points = [], []

    def walk(n, depth):
        flag = ("⚠ " if n["pending_review"] else "") + ("🏷 " if n["priority"] == 1 else "")
        labels = f" [{','.join(n['labels'])}]" if n.get("labels") else ""
        bullet = (mark.get(n["mastery"] or "unseen", "·") + " ") if n["kind"] == "point" else "· "
        lines.append("  " * depth + bullet + flag + n["title"][:64] + labels)
        if n["kind"] == "point":
            points.append(n)
        for ch in n["children"]:
            walk(ch, depth + 1)

    for n in outline["nodes"]:
        walk(n, 0)
    return points, {"lines": lines, "raw": outline}


def find_point(points, *keywords):
    for kw in keywords:
        for p in points:
            if kw in p["title"]:
                return p
    return None


def smart_answer(c, cid: str, node_id: str, question: str) -> str:
    """「认真复习过的学生」替身：读节点内容与所引教材页，直接回答助教的这个问题。

    canned 答案答不到助教追问的角度（实测两次都只得 4/6）——判分不放水是对的，
    所以验证「变绿」必须让作答真正回应问题。
    """
    from pydantic import BaseModel

    from app.services.llm import chat_json

    class _Answer(BaseModel):
        answer: str

    detail = c.get(f"/api/nodes/{node_id}").json()
    pages = sorted({p for s in detail["sources"] if s["type"] == "textbook"
                    for p in range(s["start_page"], (s.get("end_page") or s["start_page"]) + 1)})
    tb = ""
    if pages:
        tb = "\n".join(pg["text"] for pg in c.get(
            f"/api/courses/{cid}/textbook/pages?pages={pages[0]}-{pages[-1]}").json()["pages"])
    kids = "\n".join(f"- {k['title']}" + (f"：{k['content']}" if k["content"] else "")
                     for k in detail["children"] if "课堂强调" not in k["title"])
    return asyncio.run(chat_json(
        None, "feynman_tutor",
        "你是一名认真复习过教材、正在接受口头抽查的大学生。回答要准确、具体、直击问题。",
        f"## 知识点\n{detail['title']}\n{kids}\n\n## 教材原文\n{tb or '（无）'}\n\n## 助教的问题\n{question}\n\n"
        "请以学生的口吻直接回答这个问题（120~250 字），紧扣问题问的角度，只使用上面材料里的知识。",
        _Answer, max_tokens=1500,
    )).answer.strip()


def quiz(c, node_id: str, answer, label: str, cid: str = "") -> dict:
    t0 = time.time()
    s = c.post(f"/api/nodes/{node_id}/quiz/start").json()
    if callable(answer):
        answer = answer(s["question"])
        h = c.post(f"/api/quiz/{s['session_id']}/hint").json()
        say(f"     💡 提示 L{h.get('level')}：{h.get('hint', '')[:70]}")
    r = c.post(f"/api/quiz/{s['session_id']}/answer", json={"text": answer}).json()
    j = r["judge"]
    say(f"  [{label}] ({time.time() - t0:.0f}s) Q: {s['question'][:96]}")
    say(f"     A: {answer[:110]}{'…' if len(answer) > 110 else ''}")
    say(f"     判定 {j['verdict']} {r['total']}/6（要点{j['points']} 术语{j['terms']} 逻辑{j['logic']}）"
        f" → {r['mastery_state']} streak={r['streak']}｜{r['green_hint']}")
    if j["hits"]:
        say(f"     ✓ {'；'.join(j['hits'][:2])[:80]}")
    if j["misses"]:
        say(f"     ✗ {'；'.join(j['misses'][:2])[:80]}")
    return r


def golden_eval(job: dict, candidates: list, golden_path: Path) -> list:
    """两项指标。溯源指标用 path_nodes 给出的候选（知识点与分类标签，带树位置）：层次导图里标注名
    （「UDP 的特点」）对应的往往是某个分支，不是某一句具体陈述。"""
    from app.quality.golden import (
        GoldenCitation, GoldenSection, eval_alignment, eval_citations, load_golden_file, render_report,
        reports_to_dict,
    )

    sections, citations = load_golden_file(golden_path)
    actual = [(a["title"], a["slide_pages"], a["textbook_start"], a["textbook_end"]) for a in job["alignment"]]
    reports = [
        eval_alignment(sections, actual),
        eval_citations(citations, candidates),
    ]
    say("── golden set 指标 ──\n" + render_report(reports))
    return reports_to_dict(reports)


def run_course(c, course: CourseInput, do_quiz: bool) -> int:
    from app.services import llm

    t0 = time.time()
    course.out_dir.mkdir(parents=True, exist_ok=True)
    cfg = c.get("/api/settings").json()["effective"]
    routing = c.get("/api/settings/routing-status").json()["routing_mode"]
    say("模型：强={} 快={} 视觉={}｜路由档位 {}".format(
        cfg["model_strong"], cfg["model_flash"], cfg["model_vision"] or "(无)", routing))
    say(f"材料：课件 {course.courseware.name}｜教材 {course.textbook.name}｜录音 "
        f"{course.audio.name if course.audio else '（无）'}｜考点资料 {[f.name for f in course.focus]}"
        f"｜golden {course.golden.name if course.golden else '（无）'}")
    for old in c.get("/api/courses").json():  # 同名课程先删掉，保证这次结果是干净的
        if old["name"] == course.name:
            c.delete(f"/api/courses/{old['id']}")

    cid = c.post("/api/courses", json={"name": course.name, "chapter": course.chapter}).json()["id"]
    llm.reset_usage()
    handles = [open(course.courseware, "rb"), open(course.textbook, "rb")]
    if course.audio:
        handles.append(open(course.audio, "rb"))
    handles += [open(f, "rb") for f in course.focus]
    try:
        r = c.post(f"/api/courses/{cid}/ingest", data={"chapter_name": course.chapter}, files=[
            ("pptx_file", (course.courseware.name, handles[0])),
            ("pdf_file", (course.textbook.name, handles[1])),
            *([("audio_file", (course.audio.name, handles[2]))] if course.audio else []),
            *[("focus_files", (f.name, h)) for f, h in zip(course.focus, handles[3 if course.audio else 2:])],
        ])
    finally:
        for h in handles:
            h.close()
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    say(f"建库任务 {job_id}（课程 id={cid}）")

    job = poll_job(c, job_id, t0)
    build_seconds = int(time.time() - t0)
    events = dump_events(job_id, t0)
    (course.out_dir / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=1), encoding="utf-8")
    if job["status"] != "done":
        say(f"✗ 建库失败：{job['error']}")
        return 1
    for s in job["stages"]:
        say(f"   {s['label']}：{s['detail']}")
    usage_build = llm.usage_snapshot()
    say(f"用量：建库 {usage_build['calls']} 次调用，输入 {usage_build['prompt_tokens']} tokens，"
        f"输出 {usage_build['completion_tokens']} tokens（其中思考 {usage_build['reasoning_tokens']}）")

    # SSE：把全部事件读完并确认流正常收尾
    sse_types: list[str] = []
    with c.stream("GET", f"/api/ingest/{job_id}/events?last_id=0") as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if line.startswith("event:"):
                sse_types.append(line.split(":", 1)[1].strip())
    say(f"SSE 事件 {len(sse_types)} 条（{dict((t, sse_types.count(t)) for t in sorted(set(sse_types)))}）")

    points, outline = dump_outline(c, cid)
    say("── 大纲 ──")
    for ln in outline["lines"]:
        say("  " + ln)
    (course.out_dir / "outline.json").write_text(json.dumps(outline["raw"], ensure_ascii=False, indent=1),
                                                 encoding="utf-8")

    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.models.entities import AuditChangeLog, IngestJob, KnowledgeNode
    from app.quality import golden

    db = SessionLocal()
    try:
        nodes = db.execute(select(KnowledgeNode).where(KnowledgeNode.course_id == cid)).scalars().all()
        by_id = {n.id: n for n in nodes}
        job["alignment"] = (db.get(IngestJob, job_id).alignment or [])
        golden_candidates = golden.path_nodes(db, cid) if course.golden else []
    finally:
        db.close()
    say("── 知识点溯源 ──")
    for p in points:
        n = by_id[p["id"]]
        p["tb_pages"] = sorted({pg for s in (n.sources or []) if s.get("type") == "textbook"
                                for pg in range(s["start_page"], (s.get("end_page") or s["start_page"]) + 1)})
        say(f"  {p['title'][:40]}  ← {' | '.join(_src_label(s) for s in (n.sources or [])) or '无溯源'}"
            + (f"  ⚠ {len(n.gate_errors)} 项闸门错误" if n.gate_errors else "")
            + (f"  考点提示 {n.exam_hints}" if n.exam_hints else ""))
    logs = c.get(f"/api/courses/{cid}/audit-logs").json()
    say(f"── 审计变更日志 {len(logs)} 条 ──")
    for lg in logs[:6]:
        say(f"  [{lg['action']}] {lg['before_title'][:26] or '(新增)'} → {lg['after_title'][:40]}｜{lg['reason'][:50]}")

    for name, url in (("course.xmind", f"/api/courses/{cid}/export/xmind"),
                      ("course.md", f"/api/courses/{cid}/export/markdown")):
        (course.out_dir / name).write_bytes(c.get(url).content)
    with zipfile.ZipFile(io.BytesIO((course.out_dir / "course.xmind").read_bytes())) as zf:
        names = zf.namelist()
    say(f"导出：course.xmind {len(names)} 个条目（图片 {sum(1 for n in names if n.startswith('resources/'))} 张）")

    summary = {
        "course": course.name, "chapter": course.chapter, "course_id": cid, "job_id": job_id,
        "model": cfg, "routing_mode": routing,
        "files": {"courseware": course.courseware.name, "textbook": course.textbook.name,
                  "audio": course.audio.name if course.audio else None,
                  "focus": [f.name for f in course.focus]},
        "build_seconds": build_seconds, "usage_build": usage_build,
        "stages": job["stages"], "alignment": job["alignment"],
        "points": len(points), "pending_points": sum(1 for p in points if p["pending_review"]),
        "audit_logs": len(logs),
    }

    # 费曼抽查：连对两次变绿；乱答变红
    quiz_results = []
    if do_quiz:
        say("── 费曼抽查 ──")
        good = find_point(points, "握手", "TCP") or next((p for p in points if p["tb_pages"]), None)
        if good:
            say(f"  认真作答的知识点：{good['title'][:40]}")
            for i in range(1, 4):  # 连续两次「准确完整」才变绿；首答失手也如实记录
                last = quiz(c, good["id"], lambda q: smart_answer(c, cid, good["id"], q), f"第{i}次·认真作答")
                quiz_results.append({"style": "认真作答", **last})
                if last["mastery_state"] == "mastered":
                    say("     ✓ 该知识点已变绿（连续两次准确完整）")
                    break
        bad = find_point(points, "校验", "UDP", "挥手") if course.name == COURSE_NAME else next(
            (p for p in points if p is not good and p["tb_pages"]), None)
        if bad:
            quiz_results.append({"style": "乱答", **quiz(c, bad["id"], BAD_ANSWER, "乱答")})
        points_after, _ = dump_outline(c, cid)
        state_seq = [(p["title"][:24], p["mastery"]) for p in points_after if p["mastery"] != "unseen"]
    else:
        state_seq = []

    ins = c.get(f"/api/courses/{cid}/insights").json()
    say(f"学情：掌握度 {ins['mastery_percent']}% {ins['counts']} 连续 {ins['streak_days']} 天 本周抽查 {ins['week_quizzes']}｜"
        + " ".join(f"{s['title']}={s['percent']}%" for s in ins["sections"]))
    if state_seq:
        say("抽查后状态：" + "  ".join(f"{t} → {s}" for t, s in state_seq))
    cram = c.get(f"/api/courses/{cid}/cram").json()
    say(f"急救清单：{cram['total']} 个非绿（红 {cram['weak']} 黄 {cram['reviewing']}）")
    for it in cram["items"][:5]:
        say(f"  [{it['state']}] {it['title'][:40]}｜错因 {it['last_misses'][:1]}｜{it['sources_rendered'][:40]}")
    if cram["items"]:
        for name, url in (("cram.xmind", f"/api/courses/{cid}/cram/export/xmind"),
                          ("cram.pdf", f"/api/courses/{cid}/cram/export/pdf")):
            (course.out_dir / name).write_bytes(c.get(url).content)
        doc = fitz.open(str(course.out_dir / "cram.pdf"))
        doc[0].get_pixmap(matrix=fitz.Matrix(1.6, 1.6)).save(str(course.out_dir / "cram_p1.png"))
        say(f"急救导出：cram.xmind / cram.pdf（{len(doc)} 页）→ 已渲染首页 {course.out_dir / 'cram_p1.png'}")
        doc.close()

    if course.golden:
        summary["golden"] = golden_eval(job, golden_candidates, course.golden)

    total_seconds = int(time.time() - t0)
    usage_total = llm.usage_snapshot()
    summary.update({
        "total_seconds": total_seconds, "usage_total": usage_total, "quiz": quiz_results,
        "insights": {k: ins[k] for k in ("mastery_percent", "counts", "total_points")},
        "fallbacks_during_run": usage_total["via_local"],
    })
    (course.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    say(f"总用时：建库 {build_seconds} 秒，全部 {total_seconds} 秒；模型调用 {usage_total['calls']} 次"
        + (f"（其中 {usage_total['via_local']} 次走了本地模型）" if usage_total["via_local"] else "")
        + f"，输入 {usage_total['prompt_tokens']} / 输出 {usage_total['completion_tokens']} tokens")
    say(f"课程保留在开发库：{course.name}（id={cid}）；汇总写入 {course.out_dir / 'summary.json'}")
    return 0


def _src_label(s: dict) -> str:
    t = s.get("type")
    if t == "ppt":
        return f"PPT P{s.get('ppt_page')}"
    if t == "textbook":
        a, b = s.get("start_page"), s.get("end_page")
        return f"教材{s.get('chapter') or ''} P{a}" + (f"-{b}" if b and b != a else "")
    if t == "audio":
        return f"录音 {s.get('time')}"
    return str(s.get("label") or t)


def main() -> int:
    ap = argparse.ArgumentParser(description="真实模型端到端联调")
    ap.add_argument("--course-dir", default="", help="一门课的材料目录（约定见文件头）；不给则用内置示例")
    ap.add_argument("--name", default="", help="课程名；默认取目录名")
    ap.add_argument("--chapter", default="", help="章节名；默认取课件文件名")
    ap.add_argument("--audio", default="", help="（内置示例）音频文件路径，走本地 ASR；不给则用转写 txt")
    ap.add_argument("--no-quiz", action="store_true", help="只建库，不做费曼抽查（打包样板课时用）")
    args = ap.parse_args()

    if args.course_dir:
        folder = Path(args.course_dir)
        course = resolve_course_dir(folder if folder.is_absolute() else ROOT / folder, args.name, args.chapter)
    else:
        course = default_course(args.audio)

    import warnings

    warnings.filterwarnings("ignore")
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        return run_course(c, course, do_quiz=not args.no_quiz)


if __name__ == "__main__":
    sys.exit(main())
