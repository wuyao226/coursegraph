"""VLM 逐页提取 + 医学敏感五层分流路由（P2→P3→P5，PLAN §4.2 / §4.4）。

每页按五层路由处理（按成本从低到高，敏感兜底不受三档开关影响）：
L1 真实上下文声明（system prompt 声明医学教育场景）
L2 本地预筛（关键词/肤色占比/NudeNet 可选）→ 疑似敏感不走云端
L3 本地 VLM（Ollama）：疑似敏感 / 云端拒绝 / 路由档要求本地时的兜底理解器
L4 纯文本降级：文本层+备注生成卡片，图注标「图片待人工补充」
L5 人工确认队列：内容被拒或敏感页无本地引擎时进队列，绝不静默丢弃

失败分类（实测教训：模型不支持图片时可能静默忽略图片返回空内容）：
- refusal（内容拒绝，HTTP 400/403 且命中安全措辞）→ 该页走 L4 + L5
- infra（配置/端点/限流/超时/空输出）→ 该页回退文本轨；连续失败且无成功先例 → 整条视觉轨降级
页级 JSON 缓存 + 逐页隔离失败——slide 37 失败只是第 37 号任务失败（PLAN §4.4，不用二分法）。
"""
import asyncio
import json
import re
from pathlib import Path

from sqlalchemy.orm import Session

from app.pipeline import sensitive
from app.schemas.pipeline import SlideCard, VisionSlideCard
from app.services import local_vlm
from app.services.llm import LLMError, LLMHTTPError, chat_vision, load_llm_config

VISION_SYSTEM = (
    "你是课件逐页理解助手（医学教育场景下，临床教学图片属正当教学内容）。"
    "看这张 slide 的渲染图，结合给出的文本层要点，输出结构化理解：\n"
    "- title：本页主旨标题；bullets：页面上文本层没有覆盖到的要点（若文本层已全则可少给）；\n"
    "- latex_formulas：页面上出现的公式（转 LaTeX，文本层拿不到的也要给）；\n"
    "- figures：页面中的图表；is_diagram=true 表示流程图/原理图/状态机（值得裁剪嵌入导图），"
    "照片/装饰/校徽一律 is_diagram=false；bbox 为归一化 [x1,y1,x2,y2]（0~1，左上到右下，"
    "应紧贴图形边缘）。只输出 JSON。"
)

SEM_LIMIT = 3
_DISABLE_AFTER = 2  # 无成功先例时，连续 infra 失败达到该次数即整轨降级
_RATE_DISABLE = 5   # 限流（429）累计达到该次数就整轨停下：继续逐页试只会刷日志、每页白等一次重试
_RATE_RE = re.compile(r"429|rate.?limit|速率|频率|配额", re.I)

# 基础设施/配置类错误特征（优先判定，避免把配置问题误当成内容拒绝而刷爆人工队列）
_INFRA_RE = re.compile(
    r"model.?not|does not exist|invalid.?model|unknown model|not support|unsupported|未配置|api.?key|"
    r"context.?length|max_tokens|too large|payload|base64|decode|not found|decommission|unavailable|"
    r"rate.?limit|quota|insufficient|balance|timeout|超时|连接",
    re.I,
)
# 内容拒绝特征（各家安全过滤的典型措辞）
_REFUSAL_RE = re.compile(
    r"敏感|不安全|违规|安全|risk|sensitiv|block|content_filter|moderation|inspection|refus|safety|illegal",
    re.I,
)


def classify_failure(err: Exception) -> str:
    """"refusal" = 内容被拒；"infra" = 配置/端点问题。拿不准按 infra（留日志），不静默吞内容问题。"""
    if isinstance(err, LLMHTTPError) and err.status in (400, 403):
        body = err.body or ""
        if _INFRA_RE.search(body):
            return "infra"
        if _REFUSAL_RE.search(body):
            return "refusal"
    return "infra"


def _cache_file(course_data_dir: str, page: int) -> Path:
    d = Path(course_data_dir) / "vision"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"page_{page:02d}.json"


def _load_cache(course_data_dir: str, page: int) -> VisionSlideCard | None:
    f = _cache_file(course_data_dir, page)
    if not f.exists():
        return None
    try:
        return VisionSlideCard.model_validate(json.loads(f.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 缓存损坏重跑
        f.unlink(missing_ok=True)
        return None


def _prompt_for(page: int, tc: SlideCard | None) -> str:
    text_hint = ""
    if tc:
        bullets = "；".join(tc.bullets[:10])
        text_hint = f"（文本层已提取：{tc.title}｜{bullets}）"
    return (
        f"这是第 {page} 页{text_hint}。输出 JSON：{{page:{page}, title, bullets:[..], "
        "latex_formulas:[..], figures:[{desc, bbox:[x1,y1,x2,y2], is_diagram}]}。"
    )


def _deidentify_enabled(db: Session | None) -> bool:
    """本地脱敏开关（默认开，S7 可关）。"""
    if db is None:
        return True
    from app.models.entities import AppSettings

    row = db.get(AppSettings, 1)
    return row is None or row.deidentify is None or bool(row.deidentify)


def _err_text(e: Exception) -> str:
    """写入轨迹的错误摘要：HTTP 错误带上响应体（S6 队列要给人看真实原因）。"""
    if isinstance(e, LLMHTTPError) and e.body and e.body[:80] not in str(e):
        return f"{e} | {e.body[:120]}"
    return str(e)[:160]


async def extract_one_page(
    db: Session | None,
    page: int,
    png: Path,
    tc: SlideCard | None,
    course_id: str,
    course_data_dir: str,
    *,
    job_id: str = "",
    on_log=None,
    routing_mode: str = "cloud_first",
    local_available: bool = False,
    cloud_vision: bool = True,
) -> tuple[VisionSlideCard | None, list[dict], str]:
    """单页五层路由。返回 (卡片或 None, 路由轨迹, 结果 ok|text_fallback|queued)。"""
    trace: list[dict] = []

    def log(msg: str) -> None:
        if on_log:
            on_log(msg)

    # L2 本地预筛（分类器是路由器不是裁判）
    text = f"{tc.title} {' '.join(tc.bullets)} {tc.notes}" if tc else ""
    flagged, reason = sensitive.prescreen_slide(png, text)
    if flagged:
        trace.append({"layer": 2, "result": "flagged", "reason": reason})
        log(f"P{page} 预筛分流：{reason}（此页不出本机）")
        if _deidentify_enabled(db):  # 脱敏缩略图（仅本机，供 S6 复核）
            sensitive.deidentify_image(png, Path(course_data_dir) / "thumbs" / f"p{page:02d}_masked.png")

    attempts: list[str] = []
    if flagged:  # 敏感页只许本地
        if local_available:
            attempts.append("local")
    elif routing_mode == "local_only":
        if local_available:
            attempts.append("local")
    elif routing_mode == "hybrid":  # 图像本地优先，本地不可用才走云端
        if local_available:
            attempts.append("local")
        if cloud_vision:
            attempts.append("cloud")
    else:  # cloud_first
        if cloud_vision:
            attempts.append("cloud")
        if local_available:
            attempts.append("local")

    refused = False
    infra_err = ""
    for label in attempts:
        layer = 3 if label == "local" else 1
        try:
            if label == "local":
                vc = await local_vlm.chat_vision_local(db, VISION_SYSTEM, _prompt_for(page, tc), png, VisionSlideCard)
            else:
                vc = await chat_vision(
                    db, "slide_extract", VISION_SYSTEM, _prompt_for(page, tc), [png], VisionSlideCard,
                    max_tokens=2048,
                )
            if not (vc.title or vc.bullets or vc.figures or vc.latex_formulas):
                raise LLMError("视觉模型返回空内容（该模型可能不支持图片输入）")
            vc.page = page
            trace.append({"layer": layer, "result": label, "ok": True})
            _cache_file(course_data_dir, page).write_text(vc.model_dump_json(), encoding="utf-8")
            return vc, trace, "ok"
        except Exception as e:  # noqa: BLE001 云端拒绝/本地不可用/空输出 → 下一层
            kind = classify_failure(e)
            trace.append({"layer": layer, "result": label, "ok": False, "kind": kind, "error": _err_text(e)})
            if kind == "refusal":
                refused = True
            else:
                infra_err = _err_text(e)

    if tc:
        tc.notes = f"{tc.notes} [图片待人工补充]".strip()  # L4：知识不丢，只丢图
    trace.append({"layer": 4, "result": "text_fallback"})
    if refused or flagged:
        trace.append({"layer": 5, "result": "queued"})
        try:
            _enqueue_sensitive(db, course_id, job_id, page, tc, trace, course_data_dir)
        except Exception as e:  # noqa: BLE001 入队失败不阻断
            log(f"P{page} 入队失败（{str(e)[:80]}）——已保留文本降级卡片")
        log(f"P{page} 已转纯文本降级并进入人工确认队列")
        return None, trace, "queued"
    log(f"P{page} 视觉提取失败，本页回退文本轨：{infra_err[:100]}")
    return None, trace, "text_fallback"


def _enqueue_sensitive(
    db: Session | None, course_id: str, job_id: str, page: int,
    tc: SlideCard | None, trace: list[dict], course_data_dir: str,
) -> None:
    from app.models.entities import SensitiveSlide

    thumb = Path(course_data_dir) / "thumbs" / f"p{page:02d}_masked.png"
    db.add(SensitiveSlide(
        course_id=course_id,
        job_id=job_id,
        page=page,
        reason="；".join(
            f"L{t.get('layer')}:{t.get('result')}:{t.get('error', '')}"
            for t in trace if not t.get("ok", True)
        )[:500],
        route_trace=trace,
        extracted_text=(f"{tc.title}\n" + "\n".join(tc.bullets) + (f"\n[备注]{tc.notes}" if tc and tc.notes else ""))
        if tc else "",
        thumb_path=str(thumb) if thumb.exists() else "",
    ))
    db.commit()


async def run_vision_extract(
    db: Session | None,
    slide_pngs: list[Path],
    cards: list[SlideCard],
    course_data_dir: str,
    *,
    on_log=None,
    course_id: str = "",
    job_id: str = "",
    routing_mode: str | None = None,
    local_available: bool | None = None,
    cloud_vision: bool | None = None,
    should_cancel=None,
) -> tuple[dict[int, VisionSlideCard], str]:
    """逐页 VLM 提取（五层路由版）。返回 ({page: VisionCard}, 降级原因或空串)。

    should_cancel：用户取消时逐页检查，取消后不再发起新的视觉调用（正在飞的那一页收完即停）。
    否则 81 页的视觉轨会在点「取消」之后继续跑几分钟，日志里还在刷后面的页。
    """
    local_ok = bool((await local_vlm.probe(db))["available"]) if db is not None else False
    cloud_ok = bool(load_llm_config(db)["vision"]) if db is not None else False
    if local_available is not None:
        local_ok = local_available
    if cloud_vision is not None:
        cloud_ok = cloud_vision
    if not local_ok and not cloud_ok:
        return {}, "no_vision_model"
    mode = routing_mode or local_vlm.get_routing_mode(db)

    text_by_page = {c.page: c for c in cards}
    results: dict[int, VisionSlideCard] = {}
    state = {"ever_ok": False, "infra": 0, "disabled": "", "queued": 0, "rate": 0}
    sem = asyncio.Semaphore(SEM_LIMIT)
    lock = asyncio.Lock()

    async def one(png: Path) -> None:
        page = int(png.stem.split("_")[-1])
        async with sem:
            if state["disabled"]:
                return
            if should_cancel is not None and should_cancel():
                return   # 已取消：后面的页不再发起视觉调用
            if (vc := _load_cache(course_data_dir, page)) is not None:
                results[page] = vc
                return
            vc, trace, outcome = await extract_one_page(
                db, page, png, text_by_page.get(page), course_id, course_data_dir,
                job_id=job_id, on_log=on_log, routing_mode=mode,
                local_available=local_ok, cloud_vision=cloud_ok,
            )
            limited = any(_RATE_RE.search(str(t.get("error") or "")) for t in trace if t.get("error"))
            async with lock:
                if limited:
                    state["rate"] += 1
                if vc is not None:
                    results[page] = vc
                    state["ever_ok"] = True
                elif outcome == "queued":
                    state["queued"] += 1
                elif not state["ever_ok"] and not limited:
                    state["infra"] += 1
                    infra = [t for t in trace if not t.get("ok") and t.get("result") in ("cloud", "local")]
                    if state["infra"] >= _DISABLE_AFTER:
                        state["disabled"] = (infra[-1].get("error") if infra else "视觉模型不可用")
                if state["rate"] >= _RATE_DISABLE and not state["disabled"]:
                    state["disabled"] = (
                        "模型端点限流（429）：视觉轨提前停止，其余页走文本轨；"
                        "可在设置里换模型或降低并发后重试"
                    )
                    if on_log:
                        on_log(state["disabled"])
            if limited and state["rate"] < _RATE_DISABLE:
                await asyncio.sleep(1.2)   # 被限流时放慢一点，别把后面的页也撞上去

    await asyncio.gather(*(one(p) for p in slide_pngs))
    return results, state["disabled"]
