"""本地模型与医学隐私层真机验证（P6 · 验收 3、4）。

对着**正在运行的开发服务**跑（真实 HTTP + 真实进程内状态），验证四件事：

  A 纯本地档建库     云端地址故意写错，整章仍建得出来——纯本地档一次都不碰云端
  B 混合档断网       文本推理自动改走本地模型，降级进建库日志与提示条数据源（界面出现降级提示条）
  C 敏感页不出本机   含敏感词的三页医学课件：预筛分流后只送本地 VLM，云端收不到这几页
  D S6 确认队列      本地 VLM 不可用时敏感页转文本降级并入队；caption / text_fallback / ignore 能关单

顺序是 A → C → D → B：B 会把「云端不可达」的熔断打开，放在最后，界面上正好看到降级提示条。

用法：
  cd backend && .venv/Scripts/python scripts/verify_local.py --base http://127.0.0.1:8100
  可选 --only A C、--cleanup（默认保留验证课程，方便在界面里看）

脚本会临时改设置（云端地址 / 本地模型名 / 路由档位），结束时恢复原值；
中途崩溃时用开头打印出的原值在 S7 里手工恢复。
需要：Ollama 在跑、本地 VLM 与文本模型已拉取（默认用当前设置里的模型名）。
"""
import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CHAPTER = "第7章 性传播感染"
DECK_NAME, BOOK_NAME = "课件_性传播感染.pptx", "教材_性传播感染.pdf"
BAD_CLOUD = "http://127.0.0.1:9"          # 本机 9 号端口没有服务：云端「不可达」
BAD_VLM = "zhimai-no-such-model:1b"       # 没拉过的本地视觉模型
OUT = ROOT / "out" / "verify_local"

CLOUD_BASE = ""                           # 服务当前配置的云端地址（C/D 要用真人云端）
LOCAL_VLM = ""                            # 当前本地视觉模型名（验证完要还原）

# 教学用的医学素材（正文都是教科书里的常见表述，不含任何影像）
SLIDES = [
    ("第7章 性传播感染", ["本章按病原体分别介绍梅毒、淋病与生殖器疱疹的临床特点与实验室检查"]),
    ("7.1 性传播感染概述", ["主要通过性接触传播的一组传染病", "病原体包括细菌、病毒与螺旋体",
                        "预防以安全性行为、早期诊断与规范治疗为主"]),
    ("7.2 梅毒的临床表现", ["由梅毒螺旋体引起", "一期梅毒主要表现为硬下疳，通常无痛、边界清楚",
                        "诊断依靠暗视野显微镜与血清学试验，治疗首选青霉素"]),
    ("7.3 淋病的实验室检查", ["由淋病奈瑟菌引起，主要累及泌尿生殖道黏膜",
                          "分泌物涂片革兰染色可见革兰阴性双球菌", "核酸扩增试验敏感性高，可用于确诊"]),
    ("7.4 生殖器疱疹的鉴别", ["由单纯疱疹病毒引起", "生殖器部位成簇水疱，易复发",
                          "病毒核酸检测可辅助诊断，抗病毒治疗能缩短病程"]),
]
SENSITIVE_PAGES = (1, 3, 4, 5)            # P1 章标题页的概览句提到了三种病名，预筛同样命中
# 7.2 梅毒 / 7.3 淋病 / 7.4 生殖器疱疹（PPT 页码 3/4/5）
TEXTBOOK = [
    ("第7章 性传播感染", ["性传播感染指主要通过性接触传播的一组传染病。",
                     "本章按病原体分别介绍梅毒、淋病与生殖器疱疹的临床特点与实验室检查。"], None),
    ("7.1 性传播感染概述", ["性传播感染（STI）指主要通过性接触传播的一组传染病。",
                       "常见病原体包括细菌、病毒与螺旋体。",
                       "预防以安全性行为、早期诊断与规范治疗为主。"], "7.1 性传播感染概述"),
    ("7.2 梅毒的临床表现", ["梅毒由梅毒螺旋体引起，主要通过性接触传播。",
                        "一期梅毒主要表现为硬下疳，通常无痛、边界清楚，可自行消退。",
                        "诊断依靠暗视野显微镜检查与血清学试验，治疗首选青霉素。"], "7.2 梅毒的临床表现"),
    ("7.3 淋病的实验室检查", ["淋病由淋病奈瑟菌引起，主要累及泌尿生殖道黏膜。",
                          "男性常表现为尿道炎，女性症状多较轻微。",
                          "分泌物涂片革兰染色可见革兰阴性双球菌，核酸扩增试验敏感性高。"], "7.3 淋病的实验室检查"),
    ("7.4 生殖器疱疹的鉴别", ["生殖器疱疹由单纯疱疹病毒引起，主要通过性接触传播。",
                          "典型表现为生殖器部位成簇水疱，破溃后形成浅表溃疡，易复发。",
                          "病毒核酸检测可辅助诊断，抗病毒治疗能缩短病程。"], "7.4 生殖器疱疹的鉴别"),
]


def say(msg: str) -> None:
    print(msg, flush=True)


# ---------- 材料生成 ----------

def make_materials(folder: Path) -> tuple[Path, Path]:
    """生成验证用课件与教材（中文文字层自检：曾被默认字体存成「?」，模型看到的全是乱码）。"""
    import fitz
    from pptx import Presentation
    from pptx.util import Emu

    from scripts.make_sample_course import _text, _wrap, _write_line, save_pdf

    folder.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)   # 16:9
    for title, bullets in SLIDES:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        _text(slide, 0.6, 0.35, 12.1, 0.9, title, 32, bold=True)
        _text(slide, 0.6, 1.6, 12.1, 4.8, bullets, 22)
    deck = folder / DECK_NAME
    prs.save(str(deck))

    doc, toc = fitz.open(), []
    for i, (heading, paragraphs, bookmark) in enumerate(TEXTBOOK, 1):
        page, y = doc.new_page(width=595, height=842), 96.0
        for line in [heading] + [ln for para in paragraphs for ln in _wrap(para)]:
            _write_line(page, 72, y, line, 17 if line == heading else 12)
            y += 30 if line == heading else 21
        if bookmark:
            toc.append([2, bookmark, i])
    doc.set_toc([[1, "第7章 性传播感染", 1]] + toc)
    book = folder / BOOK_NAME
    save_pdf(doc, book)

    check = fitz.open(str(book))
    text = "".join(p.get_text("text") for p in check)
    check.close()
    assert "梅毒螺旋体" in text and "?" * 5 not in text, "教材文字层中文提取失败"
    return deck, book


# ---------- 服务端小工具 ----------

class Server:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.c = httpx.Client(timeout=httpx.Timeout(60, connect=10))

    def get(self, path: str, **kw):
        r = self.c.get(self.base + path, **kw)
        r.raise_for_status()
        return r.json()

    def post(self, path: str, **kw):
        r = self.c.post(self.base + path, **kw)
        r.raise_for_status()
        return r.json()

    def put(self, path: str, body: dict):
        r = self.c.put(self.base + path, json=body)
        r.raise_for_status()
        return r.json()

    def settings(self) -> dict:
        return self.get("/api/settings")

    def put_settings(self, **changes) -> dict:
        """在当前设置上改几项再保存：PUT 会覆盖全部字段，不能只发改动项。"""
        cur = self.settings()
        body = {k: cur[k] for k in (
            "base_url", "model_strong", "model_flash", "model_vision", "routing_mode",
            "local_vlm_url", "local_vlm_model", "local_text_model", "deidentify", "decay_days",
        )}
        body.update(changes)
        return self.put("/api/settings", body)

    def build(self, name: str, deck: Path, book: Path, timeout_s: int = 1800) -> dict:
        """新建课程 → 上传课件与教材 → 等建库结束。返回 {course_id, job_id, job, events, seconds}。"""
        for old in self.get("/api/courses"):
            if old["name"] == name:
                self.delete_course(old["id"])
        cid = self.post("/api/courses", json={"name": name, "chapter": CHAPTER, "is_medical": True})["id"]
        t0 = time.time()
        with open(deck, "rb") as df, open(book, "rb") as bf:
            r = self.c.post(
                f"{self.base}/api/courses/{cid}/ingest",
                data={"chapter_name": CHAPTER},
                files=[("pptx_file", (deck.name, df)), ("pdf_file", (book.name, bf))],
                timeout=httpx.Timeout(120, connect=10),
            )
        r.raise_for_status()
        job_id = r.json()["job_id"]
        last = ""
        while True:
            job = self.get(f"/api/ingest/{job_id}")
            line = " | ".join(f"{s['label']}:{s['status']}" for s in job["stages"])
            if line != last:
                say(f"    [{time.time() - t0:4.0f}s] {line}")
                last = line
            if job["status"] != "running":
                break
            if time.time() - t0 > timeout_s:
                raise RuntimeError(f"建库超过 {timeout_s}s 仍未结束")
            time.sleep(3)
        return {"course_id": cid, "job_id": job_id, "job": job,
                "events": self.events(job_id), "seconds": int(time.time() - t0)}

    def events(self, job_id: str) -> list[dict]:
        """读一次 SSE（event/data 成对），返回 [{type, data}]。"""
        out, kind = [], ""
        with self.c.stream("GET", f"{self.base}/api/ingest/{job_id}/events?last_id=0") as resp:
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    kind = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    try:
                        out.append({"type": kind, "data": json.loads(line[5:].strip())})
                    except ValueError:
                        out.append({"type": kind, "data": {}})
        return out

    def delete_course(self, cid: str) -> None:
        self.c.delete(f"{self.base}/api/courses/{cid}").raise_for_status()

    def outline(self, cid: str) -> list[dict]:
        return self.get(f"/api/courses/{cid}/outline")["nodes"]


def logs_of(events: list[dict]) -> list[str]:
    return [e["data"].get("message", "") for e in events if e["type"] == "log"]


def walk_outline(nodes: list[dict]):
    for n in nodes:
        yield n
        yield from walk_outline(n["children"])


def count_points(nodes: list[dict]) -> int:
    return sum((1 if n["kind"] == "point" else 0) + count_points(n["children"]) for n in nodes)


def data_dir_of(cid: str) -> Path:
    return ROOT / "data" / cid


def check(name: str, ok: bool, detail: str = "") -> bool:
    say(("  ✓ " if ok else "  ✗ ") + name + (f"：{detail}" if detail else ""))
    return bool(ok)


# ---------- 四项验证 ----------

def scenario_a(srv: Server, deck: Path, book: Path) -> bool:
    """纯本地档：云端地址是死的，整章仍能建出来 → 一次云端调用都没有。"""
    say("\n── A 纯本地档建库（云端地址故意写错）──")
    srv.put_settings(routing_mode="local_only", base_url=BAD_CLOUD)
    info = srv.build("本地验证 · A 纯本地档（医学）", deck, book)
    say(f"    建库 {info['seconds']}s，课程 id={info['course_id']}")
    ok = True
    ok &= check("建库完成", info["job"]["status"] == "done", info["job"].get("error", ""))
    pts = count_points(srv.outline(info["course_id"]))
    ok &= check("知识树建出来了", pts > 0, f"{pts} 个知识点")
    logs = logs_of(info["events"])
    ok &= check("没有「云端不可达」降级记录", not any("云端模型不可达" in m for m in logs),
                "；".join(m for m in logs if "云端" in m) or "无")
    status = srv.get("/api/settings/routing-status")
    ok &= check("云端失败计数为 0", status["cloud"]["consecutive_failures"] == 0, json.dumps(status["cloud"]))
    for page in SENSITIVE_PAGES:
        hit = [m for m in logs if f"P{page} 预筛分流" in m]
        ok &= check(f"P{page} 敏感页按敏感路径处理", bool(hit), hit[0][:80] if hit else "无预筛日志")
        card = data_dir_of(info["course_id"]) / "vision" / f"page_{page:02d}.json"
        ok &= check(f"P{page} 本地 VLM 产出了视觉卡片", card.exists())
    aligned = [e["data"]["section"] for e in info["events"]
               if e["type"] == "alignment" and e["data"].get("status") == "aligned"]
    say(f"    对齐 {len(aligned)} 节：{aligned}")
    return ok


def scenario_c(srv: Server, deck: Path, book: Path) -> bool:
    """混合档 + 云端可用：敏感页只送本地 VLM，云端收不到这几页；本地解得动就不进队列。"""
    say("\n── C 敏感页不出本机（云端可用、本地 VLM 正常）──")
    srv.put_settings(routing_mode="hybrid", base_url=CLOUD_BASE, local_vlm_model=LOCAL_VLM)
    info = srv.build("本地验证 · C 敏感页不出本机（医学）", deck, book)
    say(f"    建库 {info['seconds']}s，课程 id={info['course_id']}")
    ok = True
    ok &= check("建库完成", info["job"]["status"] == "done", info["job"].get("error", ""))
    logs = logs_of(info["events"])
    for page in SENSITIVE_PAGES:
        hit = [m for m in logs if f"P{page} 预筛分流" in m and "不出本机" in m]
        ok &= check(f"P{page} 预筛命中并声明不出本机", bool(hit), hit[0][:90] if hit else "无")
        card = data_dir_of(info["course_id"]) / "vision" / f"page_{page:02d}.json"
        ok &= check(f"P{page} 由本地 VLM 处理（有视觉卡片）", card.exists(), "缺卡片" if not card.exists() else "")
        if card.exists():
            vc = json.loads(card.read_text(encoding="utf-8"))
            ok &= check(f"P{page} 卡片有内容", bool(vc.get("title") or vc.get("bullets")),
                        f"{(vc.get('title') or '')[:30]}／{len(vc.get('bullets') or [])} 条要点")
    queue = srv.get(f"/api/courses/{info['course_id']}/review")
    ok &= check("本地解得动 → 不进人工队列", queue == [], f"{len(queue)} 条")
    fallback = srv.get("/api/settings/routing-status")["fallback"]["recent"]
    ok &= check("云端可用时文本没有降级", fallback == 0, f"近期回退 {fallback} 次")
    return ok


def scenario_d(srv: Server, deck: Path, book: Path) -> bool:
    """本地 VLM 不可用：敏感页转文本降级并入队；三种处置都能关单（ignore 留给界面演练）。"""
    say("\n── D S6 确认队列（本地 VLM 不可用）──")
    srv.put_settings(routing_mode="hybrid", base_url=CLOUD_BASE, local_vlm_model=BAD_VLM)
    try:
        info = srv.build("本地验证 · D 人工队列（医学）", deck, book)
    finally:
        srv.put_settings(local_vlm_model=LOCAL_VLM)
    say(f"    建库 {info['seconds']}s，课程 id={info['course_id']}")
    ok = True
    logs = logs_of(info["events"])
    ok &= check("建库完成（敏感页降到文本轨，不阻断）", info["job"]["status"] == "done", info["job"].get("error", ""))
    queue = srv.get(f"/api/courses/{info['course_id']}/review")
    pages = sorted(q["page"] for q in queue)
    ok &= check("敏感内容都进了确认队列", pages == sorted(SENSITIVE_PAGES), f"{pages}")
    for q in queue:
        ok &= check(f"P{q['page']} 队列条目齐全",
                    q["status"] == "pending" and q["has_thumb"] and bool(q["reason"]),
                    f"{q['status']}｜缩略图{'有' if q['has_thumb'] else '无'}｜{q['reason'][:50]}")
    queued_logs = [m for m in logs if "进入人工确认队列" in m]
    ok &= check("建库日志提示了入队", len(queued_logs) >= len(SENSITIVE_PAGES), "；".join(queued_logs)[:120])
    badge = srv.get("/api/review/pending-count")["count"]
    ok &= check("顶栏 🔔 计数", badge >= len(SENSITIVE_PAGES), f"{badge} 条")
    if len(queue) < 3:
        return ok
    # 三种处置各验一次（caption 写回节点、text_fallback 清待确认、ignore 只关单），留一条给界面演练
    caption_page = queue[0]["page"]
    r = srv.post(f"/api/review/{queue[0]['id']}/resolve",
                 json={"action": "caption", "caption": "图为该病的典型皮损示意（教学用）"})
    ok &= check("处置 caption 成功", r.get("ok") is True, json.dumps(r, ensure_ascii=False))
    capped = [n for n in walk_outline(srv.outline(info["course_id"]))
              if n["kind"] in ("figure", "point") and any(
                  s.get("type") == "ppt" and s.get("ppt_page") == caption_page
                  for s in srv.get(f"/api/nodes/{n['id']}")["sources"])]
    ok &= check(f"图注写进了 P{caption_page} 的节点",
                any("图为该病的典型皮损示意" in srv.get(f"/api/nodes/{n['id']}").get("content", "") for n in capped),
                f"该页相关节点 {len(capped)} 个")
    r = srv.post(f"/api/review/{queue[1]['id']}/resolve", json={"action": "text_fallback"})
    ok &= check("处置 text_fallback 成功", r.get("ok") is True, json.dumps(r, ensure_ascii=False))
    r = srv.post(f"/api/review/{queue[2]['id']}/resolve", json={"action": "ignore"})
    ok &= check("处置 ignore 成功", r.get("ok") is True, json.dumps(r, ensure_ascii=False))
    left = [q for q in srv.get(f"/api/courses/{info['course_id']}/review") if q["status"] == "pending"]
    ok &= check("只剩一条 pending，留给界面演练", len(left) == 1,
                f"left={[q['page'] for q in left]}")
    if left:
        say(f"    （界面上处置这条：P{left[0]['page']}，队列 id={left[0]['id']}）")
    return ok


def scenario_b(srv: Server, deck: Path, book: Path) -> bool:
    """混合档 + 云端不可达：文本推理回退本地，降级记录出现在日志与提示条数据源里。"""
    say("\n── B 混合档断网（云端不可达 → 本地模型）──")
    srv.put_settings(routing_mode="hybrid", base_url=BAD_CLOUD)
    info = srv.build("本地验证 · B 断网兜底（医学）", deck, book)
    say(f"    建库 {info['seconds']}s，课程 id={info['course_id']}")
    ok = True
    ok &= check("建库完成（降级后照样出结果）", info["job"]["status"] == "done", info["job"].get("error", ""))
    pts = count_points(srv.outline(info["course_id"]))
    ok &= check("知识树建出来了", pts > 0, f"{pts} 个知识点")
    logs = logs_of(info["events"])
    fallback_logs = [m for m in logs if "云端模型不可达" in m]
    ok &= check("建库日志里有降级记录", bool(fallback_logs), fallback_logs[0][:100] if fallback_logs else "无")
    status = srv.get("/api/settings/routing-status")
    ok &= check("提示条数据源：近期发生过回退（界面会显示提示条）",
                status["routing_mode"] == "hybrid" and status["fallback"]["recent"] > 0,
                f"recent={status['fallback']['recent']}｜{json.dumps(status['fallback']['last'], ensure_ascii=False)[:100]}")
    ok &= check("云端熔断已打开", status["cloud"]["break_open"], json.dumps(status["cloud"]))
    return ok


def main() -> int:
    global CLOUD_BASE, LOCAL_VLM
    ap = argparse.ArgumentParser(description="本地模型与医学隐私层真机验证")
    ap.add_argument("--base", default="http://127.0.0.1:8100", help="开发服务地址（可能是 8000/8100…）")
    ap.add_argument("--only", nargs="*", default=["A", "C", "D", "B"], help="只跑某几项")
    ap.add_argument("--cleanup", action="store_true", help="结束后删掉验证课程（默认保留，方便在界面里看）")
    args = ap.parse_args()

    srv = Server(args.base)
    say(f"服务 {args.base}：{srv.get('/api/health')}")
    original = srv.settings()
    CLOUD_BASE = original["effective"]["base_url"]
    LOCAL_VLM = original["effective"]["local_vlm_model"]
    say(f"当前设置：路由 {original['routing_mode']}｜云端 {CLOUD_BASE}｜"
        f"本地 VLM {LOCAL_VLM}｜本地文本 {original['effective']['local_text_model']}")
    say("（脚本结束会恢复这些；原值 = " + json.dumps(
        {k: original[k] for k in ("base_url", "routing_mode", "local_vlm_model", "local_text_model")},
        ensure_ascii=False) + "）")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = OUT / stamp
    deck, book = make_materials(folder / "materials")
    say(f"材料：{deck.name}（{len(SLIDES)} 页）｜{book.name}（{len(TEXTBOOK)} 页）→ {folder}")

    order = (("A", scenario_a), ("C", scenario_c), ("D", scenario_d), ("B", scenario_b))
    results: dict[str, bool] = {}
    try:
        for key, fn in order:
            if key not in args.only:
                continue
            t0 = time.time()
            try:
                results[key] = bool(fn(srv, deck, book))
            except Exception as e:  # noqa: BLE001 单项失败不拖垮其余验证
                say(f"  ✗ {key} 验证异常：{type(e).__name__}: {str(e)[:200]}")
                results[key] = False
            say(f"    {key} 用时 {int(time.time() - t0)}s → {'通过' if results[key] else '未通过'}")
    finally:
        srv.put_settings(
            base_url=original["base_url"], routing_mode=original["routing_mode"],
            local_vlm_model=original["local_vlm_model"], local_text_model=original["local_text_model"],
        )
        now = srv.settings()
        say(f"\n设置已恢复：路由 {now['routing_mode']}｜云端 {now['effective']['base_url']}｜"
            f"本地 VLM {now['effective']['local_vlm_model']}｜本地文本 {now['effective']['local_text_model']}")
        if args.cleanup:
            for course in srv.get("/api/courses"):
                if course["name"].startswith("本地验证 · "):
                    srv.delete_course(course["id"])
                    say(f"已删除验证课程：{course['name']}")
        else:
            for c in srv.get("/api/courses"):
                if c["name"].startswith("本地验证 · "):
                    say(f"保留验证课程：{c['name']}（id={c['id']}）")

    say("\n== 汇总 ==")
    for key in ("A", "C", "D", "B"):
        if key in results:
            say(f"  {key}: {'通过' if results[key] else '未通过'}")
    say(f"证据与材料：{folder}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())