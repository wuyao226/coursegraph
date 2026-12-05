"""建库编排（PLAN §4.2 六阶段）：AsyncIO 后台任务 + SSE 事件持久化。

阶段：① 入库渲染（文本轨/教材缓存/录音转写/嵌入图）② 逐页提取（渲染轨 + VLM 五层路由）
③ 目录对齐 ④ 局部精读 ⑤ 质量闸门（确定性 → 回炉 → 语义审计直改）⑥ 入库 + 可选增强（录音挂载/考点加权）
事件由 SSE 端点轮询 IngestEvent 表推给前端（断线按事件 id 续传）。

鲁棒性原则（实测总结）：
- 导图靠层次：分类标签分组、知识点是一条完整的陈述、细节逐层往下挂（synthesizer.py）；不成立的标签
  （少于两个子节点）由代码收拢并记日志，不为这个回炉；
- 层次不够深有程序化闸门（quality/hierarchy.py）：一节明显比用户手做的导图浅，就带着指标回炉一轮，
  新版要「过硬闸门且确实更深」才采用；仍偏浅的如实记日志、照常放行，不放宽判定线；
- 图是补充不是替代：裁图先让视觉模型回看（figure_review.py），不过关的不进图资产清单；引用不到图的
  图节点入库时降为知识点或跳过；入库之后全量终检（quality/final_check.py）再看一遍落库的树；
- 待人工确认是**节点级**的——只标真正过不了闸门的节点，不因一处出错把整节拖下水；
- 粗对齐的区间要过教材目录闸门：与节编号的目录范围完全不重叠时先回炉一次、仍不行按目录校正，
  并在实时对齐里如实显示（aligner.py）；
- 单节失败（模型连续输出不合格）留显式的洞并继续其余节，全部失败才让任务报错；
- 可选增强（录音/考点资料）任何失败都只记日志，不阻断建库；
- 重复建同一章只替换该章子树，其余章与学情保留（多章累积）；
- 混合档下云端不可达时文本推理自动改走本地模型（services/llm.py），这里只负责把每次降级
  写进建库日志，让 S2 的实时进度里看得到「为什么变慢了 / 结果来自本地模型」。
"""
import asyncio
import re
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.agents.audit import parse_chapter_label
from app.core.config import CACHE_DIR, settings as env_settings
from app.core.database import SessionLocal
from app.models.entities import (
    Course,
    IngestEvent,
    IngestJob,
    KnowledgeNode,
    MasteryHistory,
    MasteryState,
    QuizMessage,
    QuizSession,
)
from app.pipeline import gate, outline_tree, pdf_track, pptx_track, renderer, textbook
from app.pipeline.aligner import align_sections, sections_from_plans, sections_from_toc
from app.schemas.pipeline import MapNode, SectionMap
from app.pipeline.synthesizer import synthesize_section
from app.quality.hierarchy import hierarchy_issues, hierarchy_penalty
from app.services.llm import LLMError, fallback_cursor, fallbacks_after

STAGES: list[dict] = [
    {"key": "ingest", "label": "入库渲染", "status": "pending", "detail": "", "percent": 0},
    {"key": "extract", "label": "逐页提取", "status": "pending", "detail": "", "percent": 0},
    {"key": "align", "label": "目录对齐", "status": "pending", "detail": "", "percent": 0},
    {"key": "synthesize", "label": "局部精读", "status": "pending", "detail": "", "percent": 0},
    {"key": "gate", "label": "质量闸门", "status": "pending", "detail": "", "percent": 0},
    {"key": "export", "label": "XMind打包", "status": "pending", "detail": "", "percent": 0},
]

SEM_LIMIT = 3  # 按节合成并发上限


class PipelineCtx:
    def __init__(self, db: Session, job: IngestJob):
        self.db = db
        self.job = job

    def stage(self, key: str, status: str, detail: str = "", percent: int | None = None) -> None:
        stages = []
        for s in self.job.stages:
            t = dict(s)
            if t["key"] == key:
                t["status"] = status
                t["detail"] = detail or t.get("detail", "")
                if percent is not None:
                    t["percent"] = percent
            stages.append(t)
        self.job.stages = stages  # 整体重新赋值触发 JSON 字段脏检测
        label = next(s["label"] for s in STAGES if s["key"] == key)
        self.emit("stage", {"key": key, "label": label, "status": status, "detail": detail or "",
                            "percent": percent if percent is not None else 0})
        self.db.commit()

    def emit(self, type_: str, data: dict) -> None:
        self.db.add(IngestEvent(job_id=self.job.id, type=type_, data=data))
        self.db.commit()

    def cancelled(self) -> bool:
        self.db.refresh(self.job)
        return self.job.status == "cancelled"


def _log_fallbacks(ctx: PipelineCtx, since: int) -> None:
    """把这段时间内发生的「云端不可达 → 改走本地文本模型」写进建库日志（S2 实时可见）。"""
    for e in fallbacks_after(since):
        ctx.emit("log", {
            "message": f"⚠ 云端模型不可达，已改用本地文本模型（{e['role']}）：{e['reason'][:100]}",
        })


def _log_pruned(ctx: PipelineCtx, section_title: str, count: int) -> None:
    """代码修剪掉了教学安排/元信息节点时记一条日志：删过什么要让人看见。"""
    if count:
        ctx.emit("log", {"message": f"{section_title}：已去掉 {count} 个教学安排或元信息节点"})


def _log_collapsed(ctx: PipelineCtx, section_title: str, count: int) -> None:
    """代码收拢了不成立的分类标签（没有子节点 / 只有一个子节点）时记一条日志。"""
    if count:
        ctx.emit("log", {"message": f"{section_title}：已收拢 {count} 个不成立的分类标签（少于两个子节点）"})


def _log_split(ctx: PipelineCtx, section_title: str, count: int) -> None:
    """代码拆开了挤了多条信息的标题时记一条日志：结构被代码改过，要让人看见。"""
    if count:
        ctx.emit("log", {"message": f"{section_title}：已拆开 {count} 个挤了多条信息的标题（「名称：内容」在句读处拆成上下级）"})


def _tidy(ctx: PipelineCtx, section_title: str, nodes: list) -> None:
    """入库前的代码级整理：收拢不成立的标签 → 拆开挤了多条信息的标题 → 去掉重复上级名字的节点 →
    归一节点类型 → 截断超限 → 去掉元信息节点。

    都是确定性的整理，不改动文字：拆标题只在句读处拆，结果和回炉重写相比可预期，也不会留下待确认的洞。
    """
    _log_collapsed(ctx, section_title, gate.collapse_thin_groups(nodes))
    _log_split(ctx, section_title, gate.split_packed_titles(nodes))
    repeated = gate.drop_repeated_children(nodes)
    if repeated:
        ctx.emit("log", {"message": f"{section_title}：已去掉 {repeated} 个只是重复上级名字的节点"})
    gate.auto_fix(nodes)
    _log_pruned(ctx, section_title, gate.prune_meta_nodes(nodes))


@dataclass
class SectionResult:
    """一节的最终产物：子树、图资产引用、节点级待确认错误（按节点标题）、整节失败原因。"""
    section_title: str
    sm: SectionMap
    asset_by_ref: dict = field(default_factory=dict)
    node_errors: dict[int, list[str]] = field(default_factory=dict)   # {id(节点): [错误…]}，按节点而不是按标题
    section_error: str = ""
    plan_idx: int = -1     # 对应哪个初步节（首个）；入库挂结构骨架时看的是 plan_ids
    plan_ids: list[int] = field(default_factory=list)   # 课件页落在的全部初步节：对齐模型会把相邻的节并成一节、或把一节拆开
    order: int = -1        # 在 PPT 里的顺序（并发合成完成后按它还原）

    def covered_plans(self) -> list[int]:
        """这一节覆盖的初步节下标（旧调用方只给了 plan_idx 时按单个算）。"""
        if self.plan_ids:
            return list(self.plan_ids)
        return [self.plan_idx] if self.plan_idx >= 0 else []


def start_pipeline(job_id: str) -> asyncio.Task:
    return asyncio.create_task(_run(job_id))


async def _transcribe_audio(ctx: PipelineCtx, job: IngestJob, course: Course):
    """课堂录音 → Transcript（P4 可选增强；失败平滑跳过并保留旧缓存）。

    按文件内容哈希缓存转写结果：重建同一章、换课程复用同一份录音时不再重复转写。
    """
    import hashlib

    from app.pipeline.transcript import load_transcript, save_transcript, transcript_path

    try:
        try:
            from app.pipeline import asr as asr_mod
        except ImportError as e:
            raise RuntimeError(f"本地 ASR 引擎不可用（{e}）：可安装 faster-whisper，或上传已有转写 txt/srt/vtt") from e
        src = Path(job.audio_path)
        cache = CACHE_DIR / "asr" / (hashlib.sha1(src.read_bytes()).hexdigest()[:20] + ".json")
        tr = load_transcript(cache) if cache.exists() else None
        if tr is None:
            ctx.emit("log", {"message": f"录音处理：{src.name}（本地转写，不出本机）"})
            tr = await asyncio.to_thread(asr_mod.transcribe, job.audio_path, "zh")
            save_transcript(tr, cache)
        else:
            ctx.emit("log", {"message": f"录音：命中转写缓存（{src.name}）"})
        save_transcript(tr, transcript_path(course.data_dir))
        ctx.emit("log", {"message": (
            f"转写完成：{len(tr.segments)} 段 · {int(tr.duration // 60)} 分 {int(tr.duration % 60)} 秒（{tr.backend}）"
        )})
        return tr
    except Exception as e:  # noqa: BLE001
        ctx.emit("log", {"message": f"录音跳过：{str(e)[:200]}"})
        return load_transcript(transcript_path(course.data_dir))


async def _run(job_id: str) -> None:
    db = SessionLocal()
    try:
        job = db.get(IngestJob, job_id)
        course = db.get(Course, job.course_id)
        job.status = "running"
        job.stages = [dict(s) for s in STAGES]
        ctx = PipelineCtx(db, job)
        db.commit()
        chapter_label = parse_chapter_label(job.chapter_name)

        # ---------- ① 入库渲染 ----------
        ctx.stage("ingest", "running", "抽取课件文本轨与教材页缓存…", 10)
        # 单源模式：只传课件（has_textbook=False）或只传教材（has_slides=False）也允许建库，
        # 缺的那一路在这里明确跳过，后面的合成分支只引用存在的那种证据。
        has_slides = bool(job.pptx_path)
        has_textbook = bool(job.pdf_path)
        cards = []
        if has_slides:
            is_pdf = str(job.pptx_path).lower().endswith(".pdf")  # job.pptx_path 的语义是「课件路径」
            if is_pdf:  # PDF 课件（P6）：PyMuPDF 取文本，不需要 Office
                cards = await asyncio.to_thread(pdf_track.extract_pdf_slides, job.pptx_path)
            else:
                cards = await asyncio.to_thread(pptx_track.extract_slides, job.pptx_path)
        total, text_pages = 0, 0
        if has_textbook:
            total, text_pages = await asyncio.to_thread(
                textbook.ingest_textbook, course.data_dir, job.pdf_path
            )
            if total == 0:
                raise RuntimeError("教材 PDF 无有效页面")
        else:
            ctx.emit("log", {"message": "仅课件模式：没有上传教材，导图只依据课件内容（溯源只用 PPT 页码）"})
        transcript = await _transcribe_audio(ctx, job, course) if job.audio_path else None

        if has_textbook:
            hard_pages = await asyncio.to_thread(textbook.detect_hard_pages, course.data_dir, total)
            ocr_tried = False
            if hard_pages:
                if textbook.mineru_available():
                    ctx.emit("log", {"message": f"检测到 {len(hard_pages)} 个硬页，MinerU 重解析…"})
                    ok_n = await asyncio.to_thread(
                        textbook.run_mineru_hard_pages, course.data_dir, job.pdf_path, hard_pages[:20],
                        lambda m: ctx.emit("log", {"message": m}),
                    )
                    ctx.emit("log", {"message": f"MinerU 完成 {ok_n}/{len(hard_pages)} 页"})
                else:
                    # 本机没装 MinerU（torch + 模型，装不进桌面版 exe）：走云端视觉模型逐页转录
                    ocr_tried = True
                    ctx.emit("log", {"message": f"{len(hard_pages)} 个硬页（扫描/公式密集）：未装 MinerU，改用云端视觉模型转录…"})
                    ok_n = await textbook.ocr_hard_pages(
                        db, course.data_dir, job.pdf_path, hard_pages,
                        on_log=lambda m: ctx.emit("log", {"message": m}),
                    )
                    ctx.emit("log", {"message": f"云端转录完成 {ok_n}/{len(hard_pages)} 页"})
            if not any(textbook.page_has_text(course.data_dir, p) for p in range(1, total + 1)):
                # 扫描版教材（整本没有文字层）：没有教材原文就没有对齐与溯源，「PPT 骨架 + 教材血肉」整个落空。
                # 与其建出一门没有教材证据的课，不如在这里说清楚为什么（实测：37MB 的药理学教材就是扫描版）。
                hint = (
                    "云端视觉转录没成功：检查设置中心里的视觉模型与额度，或换电子文字版教材，"
                    "或安装 MinerU 后重试（README「扫描版教材」）"
                    if ocr_tried else
                    "请换电子文字版教材；或配置云端视觉模型 / 安装 MinerU 后重试（README「扫描版教材」）"
                )
                raise RuntimeError(
                    f"教材 PDF 没有文字层（{total} 页都是扫描图/纯图片）：读不到教材原文，无法对齐与溯源。{hint}"
                )
        # 嵌入图直提（PLAN 难题1 主力：原图直提，不依赖任何 Office；.pptx 用 python-pptx，.pdf 用 PyMuPDF）
        figure_assets = []
        if has_slides:
            figure_assets = await asyncio.to_thread(
                pdf_track.extract_pdf_images if is_pdf else renderer.extract_embedded_images,
                job.pptx_path, course.data_dir,
            )
        job.total_pages = len(cards) if has_slides else total
        if has_slides and has_textbook:
            detail = f"PPT {len(cards)} 页 · 教材 {total} 页（文字页 {text_pages}）· 嵌入图 {len(figure_assets)} 张"
        elif has_slides:
            detail = f"仅课件：PPT {len(cards)} 页 · 嵌入图 {len(figure_assets)} 张"
        else:
            detail = f"仅教材：{total} 页（文字页 {text_pages}）"
        if transcript:
            detail += f" · 录音 {len(transcript.segments)} 段"
        ctx.stage("ingest", "done", detail, 100)

        # ---------- ② 逐页提取（渲染轨 → VLM 五层路由；无视觉模型则文本轨） ----------
        ctx.stage("extract", "running", "PPT 文本轨 SlideCard…" if has_slides else "教材文本轨…", 30)
        plans: list = []
        if has_slides:
            plans = pptx_track.build_section_plans(job.pptx_path, cards)
            from app.services import local_vlm
            from app.services.llm import load_llm_config

            cloud_ok = bool(load_llm_config(db)["vision"])
            local_ok = bool((await local_vlm.probe(db))["available"])
            slide_pngs = None
            slide_png_by_page: dict[int, Path] = {}  # 页码 → 渲染图（供语义审计「看原始 slide 图」）
            if cloud_ok or local_ok:  # 没有任何视觉模型就不必花时间渲染
                ctx.stage("extract", "running", "PPT 渲染为逐页图片…", 40)
                slide_pngs = await asyncio.to_thread(renderer.render_slides, job.pptx_path, course.data_dir)
            if slide_pngs:
                from app.pipeline.extract_vision import run_vision_extract

                ctx.stage("extract", "running", "VLM 视觉轨逐页理解…", 55)
                vision_cards, disabled = await run_vision_extract(
                    db, slide_pngs, cards, course.data_dir,
                    on_log=lambda m: ctx.emit("log", {"message": m}),
                    course_id=course.id, job_id=job.id,
                    should_cancel=lambda: ctx.cancelled(),
                )
                if ctx.cancelled():
                    ctx.emit("log", {"message": "已按请求取消：停止视觉轨，后续不再继续"})
                    return
                if disabled:
                    ctx.emit("log", {"message": f"视觉模型不可用，已降级为文本轨：{disabled[:140]}"})
                png_by_page = {int(p.stem.split("_")[-1]): p for p in slide_pngs}
                slide_png_by_page = png_by_page
                from app.pipeline import sensitive
                from app.pipeline.figure_review import verified_crop

                routing = dict(  # 裁图核验与逐页提取同一个路由口径
                    db=db, routing_mode=local_vlm.get_routing_mode(db),
                    local_available=local_ok, cloud_vision=cloud_ok,
                    on_log=lambda m: ctx.emit("log", {"message": m}),
                )
                crop_stat = {"kept": 0, "dropped": 0, "unverified": 0}
                for page, vc in sorted(vision_cards.items()):
                    tc = next(c for c in cards if c.page == page)
                    tc.bullets = (tc.bullets + [b for b in vc.bullets if b not in tc.bullets])[:40]
                    for f in vc.latex_formulas[:6]:  # 公式转 LaTeX 进要点（红线1 内容直出）
                        if f not in tc.bullets:
                            tc.bullets.append(f if f.startswith("$") else f"${f}$")
                    crop_i = 0  # VLM 归一化 bbox → Pillow 裁剪（PLAN 难题1 兜底方案；嵌入图直提为主力）
                    page_sensitive = False
                    for fig in vc.figures:
                        if not fig.is_diagram or len(fig.bbox) != 4 or fig.kind == "decoration":
                            continue
                        if not crop_i:  # 这一页第一张要裁的图：先问预筛，敏感页的裁图只许本地模型看
                            page_sensitive, _ = sensitive.prescreen_slide(
                                png_by_page[page], f"{tc.title} {' '.join(tc.bullets)} {tc.notes}")
                        crop_i += 1
                        out_png = Path(course.data_dir) / "resources" / f"ppt_p{page:02d}_crop{crop_i}.png"
                        if env_settings.figure_review:
                            # 裁完让视觉模型回看一眼（完整 / 干净 / 清晰），不过关的重裁一次，仍不过关的不进导图
                            fa = await verified_crop(
                                png_by_page[page], fig.bbox, out_png, page,
                                desc=fig.desc, kind=fig.kind, sensitive=page_sensitive, **routing,
                            )
                            if fa is None:
                                crop_stat["dropped"] += 1
                            elif fa.verified:
                                crop_stat["kept"] += 1
                            else:
                                crop_stat["unverified"] += 1
                        else:
                            fa = renderer.crop_figure(png_by_page[page], tuple(fig.bbox), out_png, page=page)
                            if fa:
                                fa.desc, fa.kind = fig.desc, fig.kind
                        if fa:
                            figure_assets.append(fa)
                crop_note = (
                    f" · 裁图核验 {crop_stat['kept']} 张通过、{crop_stat['dropped']} 张丢弃"
                    + (f"、{crop_stat['unverified']} 张没核验上" if crop_stat["unverified"] else "")
                    if env_settings.figure_review and sum(crop_stat.values()) else ""
                )
                if crop_stat["dropped"] >= 3 and not crop_stat["kept"]:
                    # 真机实测过：提示词稍一改动，本地 3B 模型就把每一张图都判成要重裁。全军覆没多半是核验模型的问题
                    ctx.emit("log", {"message": (
                        f"⚠ 本次 {crop_stat['dropped']} 张裁图没有一张通过核验：多半是核验用的视觉模型不适合这个任务，"
                        "不是图都不能用。可在设置里换视觉模型，或关掉裁图核验（FIGURE_REVIEW=false）后重建"
                    )})
                ctx.stage("extract", "done",
                          f"{len(cards)} 页（视觉轨 {len(vision_cards)} 页）→ {len(plans)} 个初步节 · 图资产 {len(figure_assets)} 张"
                          + crop_note, 100)
            else:
                ctx.emit("log", {"message": (
                    "未配置可用的视觉模型（云端 VLM / 本地 Ollama）" if not (cloud_ok or local_ok)
                    else "PPT 渲染不可用（未检测到 PowerPoint / WPS / LibreOffice）"
                ) + "，使用文本轨 + 嵌入图直提"})
                ctx.stage("extract", "done", f"{len(cards)} 页（文本轨）→ {len(plans)} 个初步节 · 图资产 {len(figure_assets)} 张", 100)
        else:
            ctx.emit("log", {"message": "仅教材模式：没有课件页，跳过 slide 渲染与逐页视觉理解"})
            ctx.stage("extract", "done", f"仅教材：{total} 页文本已缓存（无课件页）", 100)

        # ---------- ③ 目录对齐（单源模式跳过对齐，直接得到节划分） ----------
        ctx.stage("align", "running", "建立教材目录树…" if has_textbook else "确定节划分…", 20)
        fallbacks = fallback_cursor()
        toc = None
        if has_textbook:
            toc = textbook.toc_from_bookmarks(job.pdf_path)
            if toc is None:
                ctx.emit("log", {"message": "教材无书签，使用模型提取目录…"})
                toc = await textbook.toc_from_llm(db, course.data_dir, total)
            textbook.save_toc(course.data_dir, toc)

        if has_slides and has_textbook:
            ctx.stage("align", "running", "粗对齐：PPT 节 × 教材目录…", 60)
            sections = await align_sections(
                db, job.chapter_name, plans, cards, toc, total, on_log=lambda m: ctx.emit("log", {"message": m}),
            )
            for sec in sections:  # 裁掉区间两端没有文字层的页（实测：目录树区间常带入空白页）
                if sec.has_textbook:
                    sec.textbook_start, sec.textbook_end = textbook.trim_blank_edges(
                        course.data_dir, sec.textbook_start, sec.textbook_end
                    )
            align_detail = f"{len(sections)} 节已对齐"
        elif has_slides:
            # 只有课件：不做模型对齐（没有教材可对），直接用 PPT 的节划分
            ctx.emit("log", {"message": f"仅课件模式：跳过教材对齐，按课件节划分直接合成（{len(plans)} 个初步节）"})
            sections = sections_from_plans(plans, cards, chapter_label)
            align_detail = f"仅课件：{len(sections)} 节（无教材可对齐）"
        else:
            # 只有教材：按教材目录分节（章有子节用子节，没有就用章本身）
            sections = sections_from_toc(toc or [], total, chapter_label)
            ctx.emit("log", {"message": f"仅教材模式：按教材目录分 {len(sections)} 节（没有课件页可对齐）"})
            for sec in sections:
                if sec.has_textbook:
                    sec.textbook_start, sec.textbook_end = textbook.trim_blank_edges(
                        course.data_dir, sec.textbook_start, sec.textbook_end
                    )
            spans = [s.textbook_end - s.textbook_start + 1 for s in sections if s.has_textbook]
            if spans and max(spans) > 15:
                ctx.emit("log", {"message": (
                    f"⚠ 仅教材模式：有 {sum(1 for x in spans if x > 15)} 节覆盖超过 15 页"
                    f"（最长 {max(spans)} 页）。按节合成只读取前 45000 字，过长的节后半部分不会被读到；"
                    "建议按章/节拆分教材 PDF 再建库，或上传对应课件"
                )})
            align_detail = f"仅教材：按目录分 {len(sections)} 节"
        # ---------- 结构骨架（章 → 节 → 主题）：课件目录页 + 一次模型归类 ----------
        outline = None
        if has_slides and plans:
            agenda = pptx_track.detect_agenda(cards)
            outline = await outline_tree.build_outline(
                db, job.chapter_name, plans, agenda, toc,
                on_log=lambda m: ctx.emit("log", {"message": m}),
            )
            if outline:
                ctx.emit("log", {"message": f"结构骨架：{len(outline)} 个节 —— "
                                            + " / ".join(n.title for n in outline[:10])})
        # 并发合成完成后要按页码还原顺序；同时记下每节覆盖了哪些初步节（结构骨架按它挂）
        _order_by_id = {id(s): i for i, s in enumerate(sections)}
        _plans_by_id = {id(s): (outline_tree.plan_spans(plans, s.slide_pages) if plans else [])
                        for s in sections}

        job.alignment = [
            {"title": s.title, "slide_pages": s.slide_pages,
             "textbook_start": s.textbook_start, "textbook_end": s.textbook_end,
             "confidence": s.confidence, "note": s.note}
            for s in sections
        ]
        for s in sections:
            ev = {
                "section": s.title,
                "ppt": f"P{s.slide_pages[0]}-P{s.slide_pages[-1]}" if s.slide_pages else "",
                "textbook": f"P{s.textbook_start}" + (f"-P{s.textbook_end}" if s.textbook_end != s.textbook_start else "")
                            if s.has_textbook else "",
            }
            if s.note:  # 对齐闸门校正过的节：不混在「已对齐」里，原因照实显示
                ev.update(status="repair", detail=f"对齐闸门校正：{s.note}")
            elif not (has_slides and has_textbook):
                ev.update(status="single", detail="仅课件（未上传教材）" if has_slides else "仅教材（未上传课件）")
            else:
                ev["status"] = "aligned"
            ctx.emit("alignment", ev)
        ctx.stage("align", "done", align_detail, 100)
        _log_fallbacks(ctx, fallbacks)
        if ctx.cancelled():
            return

        # ---------- ④ 局部精读 + ⑤ 质量闸门与语义审计 ----------
        # 逐节：合成 → 确定性闸门（证据边界/引文属实）→ 回炉1轮 → 语义审计直改（重过闸门）→ 变更日志
        ctx.stage("synthesize", "running", "0/%d 节" % len(sections), 0)
        ctx.stage("gate", "running", "确定性校验…", 0)
        results: list[SectionResult] = []
        audit_logs_all: list[dict] = []
        section_errors: list[str] = []
        sem = asyncio.Semaphore(SEM_LIMIT)
        done_count = 0
        lock = asyncio.Lock()
        hier = {"deepened": 0, "shallow": 0}   # 层次闸门：回炉后确实加深的节数 / 结束时仍偏浅的节数

        async def one_section(section) -> None:
            nonlocal done_count
            async with sem:
                if ctx.cancelled():
                    return
                from app.agents.audit import apply_findings, audit_section

                sec_pages = set(section.slide_pages)
                sec_cards = [c for c in cards if c.page in sec_pages]
                sec_assets = [a for a in figure_assets if a.page in sec_pages]
                asset_by_ref = {f"FIG{i}": a for i, a in enumerate(sec_assets, 1)}
                # 单源模式：没有教材的节，教材证据一律为空，闸门也只接受 PPT 来源（反之亦然）
                has_sec_tb = section.has_textbook
                tb_total = total if has_sec_tb else 0
                textbook_text = textbook.load_cached_pages(course.data_dir, section.textbook_pages) if has_sec_tb else ""
                tb_pages_map = {p: textbook.load_cached_pages(course.data_dir, [p])
                                for p in section.textbook_pages} if has_sec_tb else {}
                tb_range = (section.textbook_start, section.textbook_end) if has_sec_tb else None
                # 「PPT 骨架 + 教材血肉」：本节教材区间内有文字时，顶层知识点必须带教材来源
                need_tb = has_sec_tb and any(
                    textbook.page_has_text(course.data_dir, p) for p in section.textbook_pages
                )
                ppt_text_map = {c.page: _slide_text(c) for c in sec_cards}  # 引文可出自课件页
                label = (
                    textbook.chapter_label_for_page(section.textbook_start, toc) if has_sec_tb else ""
                ) or chapter_label
                node_errors: dict[int, list[str]] = {}
                fallbacks = fallback_cursor()

                try:
                    try:
                        sm = await synthesize_section(
                            db, job.chapter_name, section, sec_cards, course.data_dir,
                            sec_assets=sec_assets, chapter_label=label,
                        )
                    except LLMError as e:
                        # 输出过长被截断时，同一节连续三轮都会断在同一处（实测第五节整节丢失）：
                        # 换一份「少写节点、content 更短」的精简提示重来一次。
                        if "解析失败" not in str(e):
                            raise
                        ctx.emit("alignment", {"section": section.title, "textbook": "", "status": "repair",
                                               "detail": "模型输出过长未闭合，改用精简输出重试…"})
                        sm = await synthesize_section(
                            db, job.chapter_name, section, sec_cards, course.data_dir,
                            sec_assets=sec_assets, chapter_label=label, compact=True,
                        )
                    _tidy(ctx, section.title, sm.nodes)
                    gate.normalize_chapter_labels(sm.nodes, label)
                    needs_audit: list[str] = []
                    errors = gate.validate_section_map(
                        sm.nodes, sec_pages, tb_total, textbook_text, needs_audit,
                        tb_pages_map, tb_range, ppt_text_map, require_textbook_source=need_tb,
                    )
                    if errors:
                        # 带错误回炉 1 轮（PLAN §4.3 护栏）
                        ctx.emit("alignment", {"section": section.title, "textbook": "", "status": "repair",
                                               "detail": f"闸门未过 {len(errors)} 项，回炉…"})
                        sm2 = await synthesize_section(
                            db, job.chapter_name, section, sec_cards, course.data_dir,
                            sec_assets=sec_assets, repair_errors=errors[:20], chapter_label=label,
                        )
                        _tidy(ctx, section.title, sm2.nodes)
                        gate.normalize_chapter_labels(sm2.nodes, label)
                        sm = sm2
                        needs_audit = []
                        if gate.validate_section_map(sm.nodes, sec_pages, tb_total, textbook_text, None,
                                                     tb_pages_map, tb_range, ppt_text_map, need_tb):
                            node_errors = gate.collect_node_errors(sm.nodes, sec_pages, tb_total, textbook_text,
                                                                   tb_pages_map, tb_range, ppt_text_map, need_tb)
                            ctx.emit("alignment", {"section": section.title, "textbook": "", "status": "pending",
                                                   "detail": f"{len(node_errors)} 个节点回炉后仍未过闸门，已标记待人工确认"})

                    # 层次感闸门（移植自用户的医学导图工作流：程序化指标不过，就带着指标打回）。
                    # 硬闸门管的是「对不对」（溯源、引文、上限），这里管的是「够不够深」：一节比手做导图
                    # 明显浅时，把指标和「哪几个知识点一步到底」告诉模型再合成一次。
                    # 新版要同时满足「过硬闸门」和「层次确实更好」才替换（原版本来就没过硬闸门的除外：
                    # 修正确性错误优先）；替换后节点级错误随之清空。这一轮失败不影响已经过闸门的版本。
                    for _ in range(max(0, env_settings.hierarchy_repair_rounds)):
                        issues = hierarchy_issues(sm.nodes, section.title)
                        if not issues:
                            break
                        ctx.emit("alignment", {"section": section.title, "textbook": "", "status": "repair",
                                               "detail": f"层次偏浅（{len(issues)} 项），回炉加深…"})
                        ctx.emit("log", {"message": f"层次闸门 · {section.title}：" + "；".join(i[:70] for i in issues[:3])})

                        async def deepen(errors: list[str]) -> SectionMap:
                            """带着层次问题回炉。加深后的输出更长、更容易被截断（真机实测 3.4 三次握手回炉时
                            解析失败，这一节就停在比回炉前还浅的首答上）：截断了就换精简提示再来一次——
                            层数不变，只减并列的数量。"""
                            try:
                                return await synthesize_section(
                                    db, job.chapter_name, section, sec_cards, course.data_dir,
                                    sec_assets=sec_assets, repair_errors=errors, chapter_label=label,
                                )
                            except LLMError as e:
                                if "解析失败" not in str(e):
                                    raise
                                ctx.emit("alignment", {"section": section.title, "textbook": "", "status": "repair",
                                                       "detail": "回炉加深的输出过长未闭合，改用精简输出重试…"})
                                return await synthesize_section(
                                    db, job.chapter_name, section, sec_cards, course.data_dir,
                                    sec_assets=sec_assets, repair_errors=errors, chapter_label=label, compact=True,
                                )

                        try:
                            sm3 = await deepen(issues)
                            _tidy(ctx, section.title, sm3.nodes)
                            gate.normalize_chapter_labels(sm3.nodes, label)
                            needs_audit3: list[str] = []
                            hard_left = gate.validate_section_map(
                                sm3.nodes, sec_pages, tb_total, textbook_text, needs_audit3,
                                tb_pages_map, tb_range, ppt_text_map, require_textbook_source=need_tb,
                            )
                            better = hierarchy_penalty(sm3.nodes) < hierarchy_penalty(sm.nodes)
                            if not hard_left and (better or node_errors):
                                sm, needs_audit, node_errors = sm3, needs_audit3, {}
                                if better:
                                    async with lock:
                                        hier["deepened"] += 1
                                continue
                        except LLMError as e:
                            ctx.emit("log", {"message": f"层次回炉未成功（{section.title}）：{str(e)[:100]}；保留回炉前的版本"})
                        break   # 没被采用：不再重试，带着原版往下走
                    still_shallow = len(hierarchy_issues(sm.nodes, section.title))
                    if still_shallow:
                        async with lock:
                            hier["shallow"] += 1
                        ctx.emit("log", {"message": (
                            f"层次仍偏浅（{section.title}）：回炉后还有 {still_shallow} 项达不到手做导图的参照，已放行"
                            "（scripts/content_depth.py --sections 可看逐节数字）"
                        )})

                    # 语义审计（强模型，独立证据通道）→ 直改 → 局部重过闸门；硬闸门失败节点不送审
                    skip = gate.flagged_titles(sm.nodes, node_errors)
                    logs, audit_pending = [], []
                    if any(n.title not in skip for n in sm.nodes):
                        try:
                            audited = await audit_section(
                                db, job.chapter_name, section, sm, sec_cards, textbook_text, needs_audit, skip,
                                slide_images=[slide_png_by_page[p] for p in section.slide_pages
                                              if p in slide_png_by_page],
                            )
                            sm, logs, audit_pending = apply_findings(
                                sm, audited.findings, label, section, sec_pages, tb_total, textbook_text,
                                tb_pages_map, tb_range, skip, ppt_text_map,
                            )
                            # 审计的删除/补点可能让某个分类标签只剩一个子节点、或让细节悬到节这一层：整理一遍
                            _tidy(ctx, section.title, sm.nodes)
                            gate.normalize_chapter_labels(sm.nodes, label)
                        except Exception as e:  # noqa: BLE001 审计失败不阻断建库
                            ctx.emit("log", {"message": f"审计跳过（{section.title}）：{str(e)[:140]}"})
                    for p in audit_pending:
                        if p.get("flag") and "node" in p:   # 只标真正出错的那个节点，不连坐同名节点
                            node_errors.setdefault(id(p["node"]), []).append("审计：" + p["detail"])
                    for entry in logs:
                        entry["job_id"] = job.id
                    async with lock:
                        audit_logs_all.extend(logs)
                    if audit_pending:
                        flagged = sum(1 for p in audit_pending if p.get("flag"))
                        ctx.emit("alignment", {"section": section.title, "textbook": "",
                                               "status": "pending" if flagged else "repair",
                                               "detail": "审计建议未应用：" + "；".join(p["detail"] for p in audit_pending[:2])})
                    elif logs:
                        ctx.emit("alignment", {"section": section.title, "textbook": "", "status": "repair",
                                               "detail": f"审计改写 {len(logs)} 处（已重过闸门）"})
                    results.append(SectionResult(
                        section.title, sm, asset_by_ref, node_errors,
                        plan_ids=_plans_by_id.get(id(section), []),
                        order=_order_by_id.get(id(section), -1),
                    ))
                except Exception as e:  # noqa: BLE001 单节失败留显式的洞，不拖垮整章
                    msg = f"{type(e).__name__}: {str(e)[:200]}"
                    section_errors.append(f"{section.title}：{msg}")
                    ctx.emit("alignment", {"section": section.title, "textbook": "", "status": "pending",
                                           "detail": f"本节合成失败：{msg[:140]}"})
                    results.append(SectionResult(
                        section.title, SectionMap(section_title=section.title, nodes=[]),
                        asset_by_ref, {}, section_error=msg,
                        plan_ids=_plans_by_id.get(id(section), []),
                        order=_order_by_id.get(id(section), -1),
                    ))
                async with lock:
                    done_count += 1
                    ctx.stage("synthesize", "running", f"{done_count}/{len(sections)} 节",
                              int(done_count / len(sections) * 100))
                    _log_fallbacks(ctx, fallbacks)

        await asyncio.gather(*(one_section(s) for s in sections))
        if ctx.cancelled():
            return
        # 并发合成按完成顺序入列：按页码（order）还原 PPT 顺序（同名的节不会再互相覆盖）
        results.sort(key=lambda r: r.order if r.order >= 0 else len(sections))
        if section_errors and not any(r.sm.nodes for r in results):
            raise RuntimeError("全部节合成失败：" + "；".join(section_errors[:3]))

        learn_total = _count_nodes(results)
        flagged_total = sum(len(r.node_errors) for r in results)
        topic_note = f" / {len(outline)} 个结构主题" if outline else ""
        hier_note = (
            f" / 层次回炉 {hier['deepened']} 节、仍偏浅 {hier['shallow']} 节"
            if hier["deepened"] or hier["shallow"] else ""
        )
        ctx.stage("synthesize", "done", f"{len(sections)} 节合成完成{topic_note}", 100)
        ctx.stage("gate", "done",
                  f"确定性通过 {learn_total - flagged_total} / 审计改写 {len(audit_logs_all)} / 待人工 {flagged_total}"
                  + (f" / 失败节 {len(section_errors)}" if section_errors else "") + hier_note,
                  100)

        # 变更日志批量入库（PLAN §4.3：节点、前后、理由、证据页码）
        from app.models.entities import AuditChangeLog

        for entry in audit_logs_all:
            db.add(AuditChangeLog(**entry))

        # ---------- ⑥ 入库 + 可选增强 ----------
        ctx.stage("export", "running", "知识树入库…", 50)
        fixups: list[str] = []
        _rebuild_nodes(db, course, job.chapter_name, results, outline, fixups=fixups)
        course.chapter = job.chapter_name
        db.commit()
        if fixups:
            ctx.emit("log", {"message": (
                f"入库兜底：{len(fixups)} 个图节点引用不到图 —— " + "；".join(fixups[:3]) + ("…" if len(fixups) > 3 else "")
            )})
        # 全量终检（移植自用户的医学导图工作流）：入库之后对落库的树再看一遍——图文件在不在、
        # 空标题节点挂得对不对、层数和子节点数有没有超限。能安全修的已修，其余标成待人工确认。
        from app.quality.final_check import check_course

        final_issues = check_course(db, course)
        db.commit()
        if final_issues:
            ctx.emit("log", {"message": (
                f"全量终检：发现 {len(final_issues)} 处问题 —— " + "；".join(i[:60] for i in final_issues[:3])
                + ("…" if len(final_issues) > 3 else "")
            )})
        # 可选增强（P4）：录音挂载与考点加权互不依赖——两次模型调用并发跑，再依次回写
        audio_plan, exam_plan = await asyncio.gather(
            _plan_audio(db, course, transcript), _plan_exam(db, job, course), return_exceptions=True,
        )
        if transcript is not None:
            try:
                from app.pipeline.audio_track import apply_audio_mounts, validate_mounts

                stat = apply_audio_mounts(db, course.id, validate_mounts(audio_plan, transcript))
                ctx.emit("alignment", {"section": "课堂录音", "ppt": "", "textbook": "", "status": "aligned",
                                       "detail": f"挂载 {stat['mounted']} 段 · 课堂强调 {stat['emphasis_added']} 条"})
            except Exception as e:  # noqa: BLE001
                db.rollback()
                ctx.emit("log", {"message": f"录音挂载跳过：{str(e)[:160]}"})
        if job.focus_paths:
            try:
                from app.pipeline.exam_focus import apply_exam_matches

                focus, matches = exam_plan
                stat = apply_exam_matches(db, course.id, matches)
                db.commit()
                ctx.emit("alignment", {"section": "考点加权", "ppt": "", "textbook": "", "status": "aligned",
                                       "detail": f"考点清单 {len(focus.points)} 条 · 命中 {stat['applied']} 个知识点"
                                       + (f" · 树上无对应节点 {len(stat['unmatched'])} 条" if stat["unmatched"] else "")})
            except Exception as e:  # noqa: BLE001
                db.rollback()
                ctx.emit("log", {"message": f"考点加权跳过：{str(e)[:160]}"})

        job.status = "done"
        job.finished_at = datetime.now(timezone.utc)
        ctx.stage("export", "done", "知识树就绪，可导出 .xmind", 100)
        db.commit()
        ctx.emit("done", {
            "sections": len(sections), "pending": flagged_total,
            "rewrites": len(audit_logs_all), "nodes": learn_total,
            "failed_sections": section_errors[:5],
            "hierarchy": {"deepened": hier["deepened"], "shallow": hier["shallow"]},
            "final_check": final_issues[:10],
            "message": "建库完成，进入学习工作台",
        })
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        try:
            job = db.get(IngestJob, job_id)
            job.status = "error"
            job.error = f"{type(e).__name__}: {e}"
            db.add(IngestEvent(job_id=job_id, type="error", data={"message": job.error}))
            db.commit()
        except Exception:  # noqa: BLE001
            pass
    finally:
        db.close()


async def _plan_audio(db: Session, course: Course, transcript):
    """录音挂载·阶段一（只调模型，不改库）：转写分段 × 知识树 → 挂载建议。"""
    if transcript is None:
        return None
    from app.pipeline.audio_track import align_audio

    nodes = db.execute(select(KnowledgeNode).where(KnowledgeNode.course_id == course.id)).scalars().all()
    return await align_audio(db, transcript, _tree_outline(nodes))


async def _plan_exam(db: Session, job: IngestJob, course: Course):
    """考点加权·阶段一（只调模型，不改库）：期末重点/真题 → 考点清单 → 匹配建议。

    模型只建议；回写时代码校验节点真实存在。返回 (考点清单, 匹配结果)。
    """
    if not job.focus_paths:
        return None
    from app.pipeline.exam_focus import extract_exam_focus, match_exam_points

    focus = await extract_exam_focus(db, job.focus_paths)
    points = [n.title for n in db.execute(
        select(KnowledgeNode).where(KnowledgeNode.course_id == course.id, KnowledgeNode.kind == "point")
    ).scalars().all()]
    return focus, await match_exam_points(db, points, focus)


def _slide_text(c) -> str:
    """一页 slide 的文本轨全文（标题 + 要点 + 备注），作为引文校验的课件证据。"""
    parts = [c.title, *c.bullets]
    if c.notes:
        parts.append(f"备注：{c.notes}")
    return "\n".join(parts)


def _tree_outline(nodes: list[KnowledgeNode]) -> list[tuple[str, list[str]]]:
    """DB 节点 → (节标题, [知识点标题...]) 大纲（录音对齐的输入）。

    知识点可以出现在节的任意深度（概念下面挂属性、属性下面再分），所以收的是节子树里的全部知识点。
    """
    by_parent: dict[str | None, list[KnowledgeNode]] = {}
    for n in sorted(nodes, key=lambda x: x.order_idx):
        by_parent.setdefault(n.parent_id, []).append(n)

    def points_under(parent_id: str) -> list[str]:
        out: list[str] = []
        for n in by_parent.get(parent_id, []):
            if n.kind == "point":
                out.append(n.title)
            out.extend(points_under(n.id))
        return out

    chapter_ids = {n.id for n in nodes if n.kind == "chapter"}
    return [(sec.title, points_under(sec.id)) for sec in sorted(nodes, key=lambda x: x.order_idx)
            if sec.kind == "section"
            and (sec.parent_id in chapter_ids or (not chapter_ids and sec.parent_id is None))]


def _count_nodes(results: list[SectionResult]) -> int:
    def cnt(nodes: list[MapNode]) -> int:
        return sum(1 + cnt(n.children) for n in nodes)

    return sum(cnt(r.sm.nodes) for r in results)


# ---------- 多章累积：重复建同一章只替换该章子树 ----------

_CH_RE = re.compile(r"第([0-9一二三四五六七八九十百零〇两]+)([章节讲单元])")
_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_num(s: str) -> int:
    if s.isdigit():
        return int(s)
    total, num = 0, 0
    for ch in s:
        if ch in _DIGITS:
            num = _DIGITS[ch]
        elif ch == "十":
            total += (num or 1) * 10
            num = 0
        elif ch == "百":
            total += (num or 1) * 100
            num = 0
    return total + num


def _chapter_key(title: str) -> str:
    """章标题的归一化键：「第3章 传输层」「第三章传输层」视为同一章。"""
    if m := _CH_RE.search(title or ""):
        return f"{_cn_num(m.group(1))}{m.group(2)}"
    return re.sub(r"\s+", "", title or "")


def _chunked(db: Session, stmt_factory, ids: list[str], size: int = 400) -> None:
    for i in range(0, len(ids), size):
        db.execute(stmt_factory(ids[i : i + size]))


def _delete_subtree(db: Session, course_id: str, root_id: str) -> None:
    nodes = db.execute(select(KnowledgeNode).where(KnowledgeNode.course_id == course_id)).scalars().all()
    children: dict[str | None, list[str]] = {}
    for n in nodes:
        children.setdefault(n.parent_id, []).append(n.id)
    ids, stack = [], [root_id]
    while stack:
        cur = stack.pop()
        ids.append(cur)
        stack.extend(children.get(cur, []))
    _chunked(db, lambda ch: delete(QuizMessage).where(
        QuizMessage.session_id.in_(select(QuizSession.id).where(QuizSession.node_id.in_(ch)))), ids)
    _chunked(db, lambda ch: delete(QuizSession).where(QuizSession.node_id.in_(ch)), ids)
    _chunked(db, lambda ch: delete(MasteryHistory).where(MasteryHistory.node_id.in_(ch)), ids)
    _chunked(db, lambda ch: delete(MasteryState).where(MasteryState.node_id.in_(ch)), ids)
    _chunked(db, lambda ch: delete(KnowledgeNode).where(KnowledgeNode.id.in_(ch)), ids)
    db.flush()


def _display_title(title: str) -> str:
    """节以下的标题去掉「一、」「（三）」「3.1」这类编号：用户手做导图里节以下一律不编号。"""
    import re as _re

    # 编号写法与 pptx_track._number_key 保持一致（「3.1概述」「一）概述」这类不带空格的也要去掉）
    cleaned = _re.sub(
        r"^(?:[一二三四五六七八九十]+[、.．]\s*|[（(]?[一二三四五六七八九十\d]+[）)]\s*|\d+(?:\.\d+)+\.?\s*)",
        "", (title or "").strip(),
    ).strip()
    return cleaned or (title or "").strip()


def _same_title(a: str, b: str) -> bool:
    """节标题比较：忽略编号、标点与空白（「第二节 药物的体内过程」≈「药物的体内过程」）。"""
    import re as _re

    def norm(t: str) -> str:
        t = _re.sub(r"^(?:第[一二三四五六七八九十\d]+[章节讲单元]|[一二三四五六七八九十]+[、.．]|"
                    r"[（(][一二三四五六七八九十\d]+[）)]|\d+(?:\.\d+)*)", "", (t or "").strip())
        return _re.sub(r"[\s、，,。.．()（）【】\[\]：:\-—_·★☆*]+", "", t).lower()

    return norm(a) == norm(b)


def _rebuild_nodes(
    db: Session,
    course: Course,
    chapter_name: str,
    results: list[SectionResult],
    outline: list | None = None,
    fixups: list[str] | None = None,
) -> None:
    """章 →（节 → 主题）→ 知识点入库；同名章替换，其余章保留。待人工确认按节点级错误落库。

    outline 为 None 时保持原来的两层结构（章 → 节）；给了结构骨架就按「章 → 节 → 主题 → 小节」
    入库（节节点只是结构层，不参与闸门/审计）。
    fixups：入库时做的兜底（引用不到图的图节点被降级/跳过）记在这里，调用方写进建库日志。
    """
    fixups = fixups if fixups is not None else []
    roots = db.execute(
        select(KnowledgeNode).where(
            KnowledgeNode.course_id == course.id, KnowledgeNode.parent_id.is_(None)
        ).order_by(KnowledgeNode.order_idx)
    ).scalars().all()
    key = _chapter_key(chapter_name)
    same = next((r for r in roots if _chapter_key(r.title) == key), None)
    order = same.order_idx if same is not None else len(roots)
    if same is not None:
        _delete_subtree(db, course.id, same.id)

    chapter = KnowledgeNode(course_id=course.id, title=chapter_name[:200], kind="chapter", order_idx=order)
    db.add(chapter)
    db.flush()

    if outline is None:
        for idx, res in enumerate(results):
            _insert_section_result(db, course, chapter.id, idx, res, fixups=fixups)
        return

    # 对齐后的节和初步节不是一一对应：对齐模型会把相邻的两个初步节并成一节，也会把一节拆成两节。
    # 所以每个节按「它的课件页落在哪些初步节」去找归宿——包含这些初步节的最低一层结构节点；
    # 初步节已经被并到别处的结构节点不再建空壳。
    parent_of: dict[int, object] = {}
    items: list = []

    def index(nodes: list, parent) -> None:
        for it in nodes:
            parent_of[id(it)] = parent
            items.append(it)
            index(it.children, it)

    index(outline, None)

    def lca(a, b):
        chain, cur = set(), a
        while cur is not None:
            chain.add(id(cur))
            cur = parent_of[id(cur)]
        cur = b
        while cur is not None and id(cur) not in chain:
            cur = parent_of[id(cur)]
        return cur

    anchored: dict[int | None, list[SectionResult]] = {}
    for r in sorted(results, key=lambda x: x.order if x.order >= 0 else 10 ** 9):
        cover = set(r.covered_plans())
        hit = [it for it in items if set(it.plans) & cover]
        target = hit[0] if hit else None
        for other in hit[1:]:
            target = lca(target, other)
            if target is None:
                break
        anchored.setdefault(id(target) if target is not None else None, []).append(r)

    def has_content(item) -> bool:
        return bool(anchored.get(id(item))) or any(has_content(c) for c in item.children)

    def walk(nodes: list, parent_id: str, base: int, depth: int = 0) -> int:
        """按结构骨架建节点；返回这一层实际建了的节点数（空壳不计）。"""
        idx, created = base, 0
        for item in nodes:
            if not has_content(item):
                continue
            owned = anchored.get(id(item), [])
            failed = any(r.section_error for r in owned)
            # 节（depth 0）保留「第X节 …」；节以下按用户导图的习惯去掉「一、」「3.1」这类编号
            title = item.title if depth == 0 else _display_title(item.title)
            node = KnowledgeNode(
                course_id=course.id, parent_id=parent_id, order_idx=idx,
                title=title[:200], kind="section",
                pending_review=any(r.node_errors or r.section_error for r in owned),
                audited=not any(r.node_errors or r.section_error for r in owned),
                gate_errors=[f"本节合成失败：{r.section_error}" for r in owned if r.section_error] if failed else [],
            )
            db.add(node)
            db.flush()
            extra: list[SectionResult] = []
            for r in owned:
                if _same_title(r.section_title, item.title):
                    # 这个节就是本节点：知识点直接挂在它下面，不再套一层同名的子节点
                    _insert_children(db, course.id, node.id, r.sm.nodes, r.asset_by_ref, r.node_errors, fixups)
                else:
                    extra.append(r)   # 并进来的节 / 从这里拆出去的节：作为它的子节点
            for si, res in enumerate(extra):
                _insert_section_result(db, course, node.id, si, res, display=_display_title, fixups=fixups)
            idx += 1 + len(extra)
            created += 1 + len(extra)
            # 子结构的序号接在「并进来的节」后面，免得两边都从 0 开始、排序时交错
            walk(item.children, node.id, len(extra), depth + 1)
        return created

    top = walk(outline, chapter.id, 0)
    # 哪个结构节点都放不下的节（课件页跨了两个节）：留在章下面，别丢内容
    for i, res in enumerate(anchored.get(None, [])):
        _insert_section_result(db, course, chapter.id, top + i, res, display=_display_title, fixups=fixups)


def _insert_section_result(
    db: Session, course: Course, parent_id: str, order_idx: int, res: SectionResult,
    display=None, fixups: list[str] | None = None,
) -> None:
    failed = bool(res.section_error)
    title = display(res.section_title) if display else res.section_title
    section = KnowledgeNode(
        course_id=course.id, parent_id=parent_id, order_idx=order_idx,
        title=title[:200], kind="section",
        pending_review=bool(res.node_errors) or failed,
        audited=not res.node_errors and not failed,
        gate_errors=[f"本节合成失败：{res.section_error}"] if failed else [],
    )
    db.add(section)
    db.flush()
    _insert_children(db, course.id, section.id, res.sm.nodes, res.asset_by_ref, res.node_errors, fixups)


def _insert_children(
    db: Session,
    course_id: str,
    parent_id: str,
    nodes: list[MapNode],
    asset_by_ref: dict | None,
    node_errors: dict[str, list[str]],
    fixups: list[str] | None = None,
) -> None:
    asset_by_ref = asset_by_ref or {}
    fixups = fixups if fixups is not None else []
    for i, n in enumerate(nodes):
        image = None
        if n.kind == "figure" and n.image_ref in asset_by_ref:  # 引用必须存在于本节图清单
            a = asset_by_ref[n.image_ref]
            image = {"src": a.rel_path, "width": a.width, "height": a.height}
        kind = n.kind
        if kind == "figure" and image is None:
            # 引用不到图的「图节点」不能原样入库成一个没有图的图（界面上只有一个 🖼 图标、点开什么都没有）：
            # 有标题的降为知识点，内容还在；连标题都没有的纯图子节点连同图注一起跳过，不留无源之水
            if (n.title or "").strip():
                kind = "point"
                fixups.append(f"「{n.title.strip()[:30]}」引用的图（{n.image_ref or '未选'}）不在本节图资产里，已按知识点入库")
            else:
                fixups.append(f"一个没有标题的图节点（{n.image_ref or '未选图'}）解析不到图，已连同 {len(n.children)} 个图注跳过")
                continue
        own_errors = node_errors.get(id(n), [])[:8]
        row = KnowledgeNode(
            course_id=course_id,
            parent_id=parent_id,
            order_idx=i,
            title=n.title,
            kind=kind,
            content=n.content,
            sources=[s.model_dump(exclude_none=True) for s in n.sources],
            priority=n.priority,
            pending_review=bool(own_errors),   # 节点级：闸门/审计真错才标
            audited=not own_errors,
            image=image,
            gate_errors=own_errors,
        )
        db.add(row)
        db.flush()
        if kind == "point":
            db.add(MasteryState(node_id=row.id))
        if n.children:
            _insert_children(db, course_id, row.id, n.children, asset_by_ref, node_errors, fixups)
