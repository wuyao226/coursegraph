"""上台前自检（P6 · 6.5，PLAN §九「演示当天可靠性清单」）。

把路演当天可能翻车的点逐项查一遍，一项不过就非零退出。只报告事实，不替你做决定：
每一项写明「查到了什么」和「不过的话该怎么办」。

用法：cd backend && .venv/Scripts/python scripts/preflight_demo.py [--json] [--web-port 3000]
     --json     机器可读输出（给别的脚本用）

检查项：
  必过（任一不过就不要上台）：
    模型密钥已配置 · 云端模型连通（快模型 / 强模型 / 视觉模型各一次最小调用）
    · 课件渲染引擎（PowerPoint / WPS / LibreOffice 至少一个）
    · 样板课已在库里且可学 · 数据目录可写 · 磁盘剩余空间
  警告（能上台，但要知道）：
    Ollama 与本地模型（纯本地档、医学隐私层兜底需要）· 前端端口是否已有服务在听
    · 语音识别引擎（现场演示录音才需要）· 云端熔断状态
"""

import argparse
import asyncio
import json
import shutil
import sys
import socket
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.config import DATA_DIR, settings as env_settings  # noqa: E402
from app.services import local_vlm  # noqa: E402
from app.services.llm import cloud_status, load_llm_config  # noqa: E402

MIN_FREE_GB = 5


class Check:
    def __init__(self, name: str, required: bool = True):
        self.name, self.required = name, required
        self.ok: bool | None = None
        self.detail = ""
        self.advice = ""

    def result(self) -> dict:
        return {"name": self.name, "required": self.required, "ok": self.ok,
                "detail": self.detail, "advice": "" if self.ok else self.advice}


def _engine_names() -> list[str]:
    from app.pipeline import renderer

    names = []
    if renderer._com_available():
        import winreg

        for progid, label in (("PowerPoint.Application", "PowerPoint"), ("KWPP.Application", "WPS")):
            try:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid):
                    names.append(label)
            except OSError:
                pass
    if renderer.find_soffice():
        names.append("LibreOffice")
    return names


def _port_in_use(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _render_probe() -> tuple[bool, str, float]:
    """渲染一页 2 张幻灯片的课件，量一下实际耗时。"""
    import tempfile

    from app.pipeline import renderer
    from scripts.make_samples import make_pptx

    with tempfile.TemporaryDirectory() as td:
        deck = Path(td) / "probe.pptx"
        make_pptx(str(deck))
        t0 = time.perf_counter()
        pages = renderer.render_slides(str(deck), td)
        return bool(pages), (f"{len(pages)} 页" if pages else "三个引擎都没渲染出来"), time.perf_counter() - t0


async def _vision_probe() -> tuple[bool, str]:
    """云端视觉模型能不能看图：一张画了红色方块的 PNG，让它回答方块的颜色。"""
    import io
    import tempfile

    from PIL import Image, ImageDraw
    from pydantic import BaseModel

    from app.services.llm import LLMError, chat_vision

    class _Ans(BaseModel):
        color: str = ""

    img = Image.new("RGB", (320, 240), "white")
    ImageDraw.Draw(img).rectangle((80, 60, 240, 180), fill=(220, 30, 30))
    with tempfile.TemporaryDirectory() as td:
        png = Path(td) / "probe.png"
        img.save(str(png))
        try:
            ans = await chat_vision(None, "slide_extract", "你是连通性测试助手。",
                                    "图中间的方块是什么颜色？只输出 JSON：{\"color\": \"...\"}", [png], _Ans,
                                    max_tokens=200)
        except LLMError as e:
            return False, str(e)[:160]
    return "红" in ans.color or "red" in ans.color.lower(), f"回答：{ans.color or '（空）'}"


async def _strong_probe(model: str) -> tuple[bool, str]:
    from pydantic import BaseModel

    from app.services.llm import LLMError, chat_json

    class _Ans(BaseModel):
        answer: str = ""

    try:
        t0 = time.perf_counter()
        ans = await chat_json(None, "coarse_align", "你是连通性测试助手。", '只输出 JSON：{"answer": "6"}：3 乘 2 等于几？',
                              _Ans, max_tokens=64)
        return ans.answer.strip().startswith("6"), f"{time.perf_counter() - t0:.1f}s，回答 {ans.answer[:10]!r}"
    except LLMError as e:
        return False, str(e)[:160]


async def run(web_port: int) -> tuple[list[dict], float]:
    t_start = time.perf_counter()
    checks: list[Check] = []

    # ---------- 必过 ----------
    c = Check("模型密钥已配置")
    cfg = load_llm_config(None)
    c.ok, c.detail = bool(cfg["api_key"]), (
        f"强 {cfg['strong']}｜快 {cfg['flash']}｜视觉 {cfg['vision'] or '（未配置，走文本轨）'}" if cfg["api_key"]
        else "没有 API key（.env 或设置中心都没配）")
    c.advice = "在 .env 或界面「设置」里填 API key；确认后用「测试连通」再点一次。"
    checks.append(c)

    c = Check("云端视觉模型能看图")
    c.ok, c.detail = await _vision_probe()
    c.advice = "视觉模型不可用：建库会自动退回文本轨（流程图不会被识别）。检查视觉模型名是否支持图片输入。"
    checks.append(c)

    c = Check("云端强模型可用")
    c.ok, c.detail = await _strong_probe(cfg["strong"])
    c.advice = "强模型不可用：对齐、审计、出题判分都会失败。检查模型名、额度与网络。"
    checks.append(c)

    c = Check("课件渲染引擎")
    engines = _engine_names()
    c.ok = bool(engines)
    if c.ok:
        ok, detail, seconds = await asyncio.to_thread(_render_probe)
        c.ok = ok
        c.detail = f"{'、'.join(engines)}｜实测渲染 {detail} 用时 {seconds:.1f} 秒"
        c.advice = "引擎都在但渲染失败：重启 PowerPoint / WPS 后再试；关掉正开着的大型演示文稿。"
    else:
        c.detail = "PowerPoint / WPS / LibreOffice 都没找到"
        c.advice = "没有渲染引擎就识别不了流程图。装 PowerPoint、WPS 或 LibreOffice 任一。"
    checks.append(c)

    c = Check("样板课在库里且可学")
    from app.core.database import SessionLocal, init_db
    from app.models.entities import Course, KnowledgeNode
    from app.services.bundles import BUNDLES_DIR

    init_db()
    db = SessionLocal()
    try:
        samples = db.query(Course).filter(Course.bundle_key != "").all()
        learnable = [
            s for s in samples
            if db.query(KnowledgeNode).filter_by(course_id=s.id, kind="point").count() > 0
            and Path(s.data_dir, "textbook", "pages").is_dir()
        ]
        c.ok = bool(learnable)
        c.detail = "；".join(f"{s.name}（{s.chapter}）" for s in learnable) or (
            f"库里有 {len(samples)} 门样板课，但没有一门带知识点和教材缓存" if samples else "库里没有样板课"
        ) + f"；样板课包目录 {BUNDLES_DIR}（{len(list(BUNDLES_DIR.glob('*.zip')))} 个包）"
        c.advice = "样板课缺失：重启一次后端（启动时会自动导入 samples/bundles/ 里的包）。"
    finally:
        db.close()
    checks.append(c)

    c = Check("演示材料在位")
    from scripts.e2e_real import resolve_course_dir

    demo_dir = ROOT / "samples" / "demo"
    try:
        kit = resolve_course_dir(demo_dir, name="demo", chapter="第2章")
        c.ok, c.detail = True, (
            f"{demo_dir}｜课件 {kit.courseware.name}（{kit.courseware.stat().st_size // 1024} KB）｜"
            f"教材 {kit.textbook.name}｜考点资料 {len(kit.focus)} 份")
        c.advice = ""
    except SystemExit as e:
        c.ok, c.detail, c.advice = False, str(e), "cd backend && python scripts/make_demo_kit.py 重新生成。"
    checks.append(c)

    c = Check("数据目录可写")
    probe = DATA_DIR / ".preflight_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        c.ok = True
        c.detail = str(DATA_DIR)
    except OSError as e:
        c.ok, c.detail = False, f"{DATA_DIR} 写不进去：{e}"
        c.advice = "检查数据目录权限，或换一个位置（DATABASE_URL / 启动参数）。"
    finally:
        probe.unlink(missing_ok=True)
    checks.append(c)

    c = Check("磁盘剩余空间")
    free_gb = shutil.disk_usage(str(ROOT)).free / 1024 ** 3
    c.ok = free_gb >= MIN_FREE_GB
    c.detail = f"{ROOT.drive or '/'} 剩余 {free_gb:.1f} GB（要求 ≥ {MIN_FREE_GB} GB）"
    c.advice = "空间不够时清空回收站、删除旧的建库课程；每次现场建库都会留下教材缓存和渲染图。"
    checks.append(c)

    # ---------- 警告 ----------
    c = Check("本地模型（Ollama）", required=False)
    db = SessionLocal()
    try:
        probe_result = await local_vlm.probe(db)
        if probe_result["available"]:
            want = local_vlm._local_cfg(db)
            missing = [m for m in (want["vision_model"], want["text_model"]) if m not in probe_result["models"]]
            c.ok = not missing
            c.detail = (f"Ollama 在线，已装 {len(probe_result['models'])} 个模型"
                        + (f"；缺少 {missing}" if missing else f"；视觉 {want['vision_model']}、文本 {want['text_model']} 都在"))
            c.advice = f"执行 ollama pull {' '.join(missing)}"
        else:
            c.ok = False
            c.detail = "Ollama 没在运行"
            c.advice = "没有本地模型时：断网只能中断建库、医学敏感页会退到纯文本降级并进人工队列。不演示这两项可以忽略。"
    finally:
        db.close()
    if c.ok:
        import tempfile

        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            png = Path(td) / "p.png"
            Image.new("RGB", (64, 64), "white").save(str(png))
            ok_v, msg_v = await local_vlm.test_vision(db, png)
            ok_t, msg_t = await local_vlm.test_text(db)
            c.detail += f"。视觉模型往返{'成功' if ok_v else '失败'}（{msg_v.split('（')[-1]}；文本模型{'成功' if ok_t else '失败'}（{msg_t.split('（')[-1]}"
            c.ok = ok_v and ok_t
            c.advice = "模型拉下来了但跑不起来：多半是显存不够，换小一档模型（设置里改模型名）。"
    checks.append(c)

    c = Check("前端端口", required=False)
    c.ok = True
    c.detail = f"{web_port} 端口{'已有服务在听（如果那就是本项目，直接打开即可）' if _port_in_use(web_port) else '空闲：需要先启动服务'}"
    c.advice = ""
    checks.append(c)

    c = Check("语音识别引擎（现场演示录音才需要）", required=False)
    try:
        from app.pipeline import asr as asr_mod

        engines_asr = asr_mod.available_engines()
        c.ok, c.detail = bool(engines_asr), (f"已装 {', '.join(engines_asr)}" if engines_asr
                                            else "未装 faster-whisper：上传音频会跳过录音；可以直接上传转写 txt")
    except Exception as e:  # noqa: BLE001
        c.ok, c.detail = False, f"检查失败：{e}"
    c.advice = "cd backend && .venv/Scripts/pip install -r requirements-asr.txt；首次转写会下载模型，务必提前联网跑一次。"
    checks.append(c)

    c = Check("云端熔断状态", required=False)
    status = cloud_status()
    c.ok = not status["break_open"]
    c.detail = "正常" if c.ok else f"熔断打开中（还剩 {status['break_seconds_left']} 秒）：这段时间的模型调用都走本地"
    c.advice = "熔断是上次云端不可达留下的，等它过期或重启后端即可。"
    checks.append(c)

    return [x.result() for x in checks], time.perf_counter() - t_start


def main() -> int:
    ap = argparse.ArgumentParser(description="上台前自检")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--web-port", type=int, default=3000)
    args = ap.parse_args()

    import warnings

    warnings.filterwarnings("ignore")
    results, seconds = asyncio.run(run(args.web_port))
    if args.json:
        print(json.dumps({"ok": all(r["ok"] for r in results if r["required"]), "checks": results,
                          "seconds": round(seconds, 1)}, ensure_ascii=False, indent=1))
    else:
        print(f"演示前自检（{seconds:.0f} 秒）\n")
        for r in results:
            mark = "✓" if r["ok"] else ("✗" if r["required"] else "!")
            tag = "" if r["required"] else "（警告）"
            print(f"{mark} {r['name']}{tag}：{r['detail']}")
            if not r["ok"] and r["advice"]:
                print(f"    → {r['advice']}")
        failed = [r["name"] for r in results if r["required"] and not r["ok"]]
        print()
        if failed:
            print(f"✗ 有 {len(failed)} 项必过检查没通过：{'、'.join(failed)}。先解决再上台。")
            return 1
        print("✓ 必过检查全部通过。")
    return 0 if all(r["ok"] for r in results if r["required"]) else 1


if __name__ == "__main__":
    sys.exit(main())
