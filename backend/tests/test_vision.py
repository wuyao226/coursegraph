"""视觉轨测试（P2）：嵌入图直提 / 装饰过滤 / bbox 裁剪 / VLM 页级缓存与降级 / MinerU 探测。"""
import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Emu

from app.pipeline.renderer import crop_figure, extract_embedded_images, find_soffice


def _fig_png(w=420, h=300, noisy=True) -> bytes:
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    for i in range(40):
        d.line((0, i * 7, w, i * 7 + 25), fill=(i * 6 % 256, 90, 180), width=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _tiny_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "red").save(buf, format="PNG")
    return buf.getvalue()


def _make_pptx(path: Path, pages: list[list[bytes | None]]) -> None:
    prs = Presentation()
    for title, imgs in zip([f"3.{i} 节" for i in range(1, len(pages) + 1)], pages, strict=False):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        for blob in imgs:
            if blob:
                slide.shapes.add_picture(io.BytesIO(blob), Emu(1000000), Emu(2000000))
    prs.save(str(path))


def test_embedded_images_extracted(tmp_path):
    pptx = tmp_path / "a.pptx"
    _make_pptx(pptx, [[_fig_png()], [None, _fig_png(), _fig_png(w=480)]])
    assets = extract_embedded_images(str(pptx), str(tmp_path / "data"))
    assert len(assets) == 3  # 1 + 2（两张不同图）
    assert all(a.origin == "embedded" for a in assets)
    assert (tmp_path / "data" / "resources").exists()
    pages = sorted(a.page for a in assets)
    assert pages == [1, 2, 2]


def test_decorative_images_filtered(tmp_path):
    """同图 ≥3 页 → 校徽/水印；小图 → 图标，均过滤。"""
    deco, tiny = _fig_png(w=200, h=120), _tiny_png()
    pptx = tmp_path / "b.pptx"
    _make_pptx(pptx, [[deco], [deco], [deco], [tiny, _fig_png()]])
    assets = extract_embedded_images(str(pptx), str(tmp_path / "data"))
    assert len(assets) == 1  # 只有最后一张真图
    assert assets[0].page == 4


def test_crop_figure_dimensions(tmp_path):
    src = tmp_path / "slide_03.png"
    img = Image.new("RGB", (1000, 600), "blue")
    img.save(src)
    fa = crop_figure(src, (0.2, 0.3, 0.8, 0.7), tmp_path / "res" / "ppt_p03_crop1.png", page=3)
    assert fa is not None
    assert 610 <= fa.width <= 630 and 240 <= fa.height <= 260  # 0.6*1000 / 0.4*600 + 1% padding
    assert fa.origin == "crop" and fa.page == 3

    tiny = crop_figure(src, (0.0, 0.0, 0.01, 0.01), tmp_path / "res" / "bad.png", page=3)
    assert tiny is None  # 过小区域拒绝


def test_soffice_graceful_missing():
    """本机无 LibreOffice 时 render_slides 返回 None（不抛异常）。"""
    if find_soffice() is not None:
        pytest.skip("本机装了 LibreOffice，跳过降级断言")
    from app.pipeline.renderer import render_slides

    assert render_slides("whatever.pptx", "unused") is None


@pytest.mark.asyncio
async def test_vision_extract_cache_and_fallback(tmp_path, monkeypatch):
    """VLM 页级缓存命中不重复调用；被内容拒绝的页进人工队列（其余页照常）。"""
    from app.pipeline import extract_vision as ev
    from app.services.llm import LLMHTTPError

    calls: list[int] = []

    async def fake_vision(db, role, system, prompt, images, schema, **kw):
        page = int(prompt.split("这是第 ")[1].split(" 页")[0])
        calls.append(page)
        if page == 2:
            raise LLMHTTPError("HTTP 400", 400, "系统检测到输入可能包含不安全或敏感内容")
        return schema.model_validate(
            {
                "page": page,
                "title": f"P{page}",
                "bullets": ["视觉要点"],
                "latex_formulas": ["RTT = 2\\tau"],
                "figures": [],
            }
        )

    monkeypatch.setattr(ev, "chat_vision", fake_vision)
    pngs = []
    for p in (1, 2, 3):
        f = tmp_path / f"slide_{p:02d}.png"
        Image.new("RGB", (100, 60), "white").save(f)
        pngs.append(f)
    cards = [{"page": p, "title": "", "bullets": [], "notes": ""} for p in (1, 2, 3)]
    from app.schemas.pipeline import SlideCard

    kw = dict(cloud_vision=True, local_available=False, routing_mode="cloud_first")
    out, disabled = await ev.run_vision_extract(None, pngs, [SlideCard(**c) for c in cards], str(tmp_path), **kw)
    assert set(out) == {1, 3}          # P2 被拒 → 队列（此处无 DB，入队失败被吞但不抛错）
    assert disabled == ""              # 内容拒绝不是全局故障，视觉轨不降级
    assert sorted(calls) == [1, 2, 3]  # 每页都调过一次

    out2, _ = await ev.run_vision_extract(None, pngs, [SlideCard(**c) for c in cards], str(tmp_path), **kw)
    # 成功页（1、3）缓存命中零调用；被拒页（2）无缓存，下一轮重试
    assert calls == [1, 2, 3, 2]
    assert out2[1].latex_formulas == ["RTT = 2\\tau"]


@pytest.mark.asyncio
async def test_vision_infra_failure_disables_track(tmp_path, monkeypatch):
    """模型不支持图片/配置错误 → 不刷人工队列，连续失败后整条视觉轨降级。"""
    from app.pipeline import extract_vision as ev

    async def infra(db, role, system, prompt, images, schema, **kw):
        raise ev.LLMHTTPError("HTTP 400", 400, "Model Not Exist")

    monkeypatch.setattr(ev, "chat_vision", infra)
    pngs = []
    for p in (1, 2, 3, 4, 5, 6):
        f = tmp_path / f"slide_{p:02d}.png"
        Image.new("RGB", (100, 60), "white").save(f)
        pngs.append(f)
    from app.schemas.pipeline import SlideCard

    cards = [SlideCard(page=p, title="t", bullets=[], notes="") for p in range(1, 7)]
    out, disabled = await ev.run_vision_extract(
        None, pngs, cards, str(tmp_path), cloud_vision=True, local_available=False, routing_mode="cloud_first",
    )
    assert out == {} and "Model Not Exist" in disabled
    attempted = sum("[图片待人工补充]" in c.notes for c in cards)
    assert 1 <= attempted < 6  # 降级后尚未开始的页不再尝试


def test_classify_failure():
    from app.pipeline.extract_vision import classify_failure
    from app.services.llm import LLMError, LLMHTTPError

    assert classify_failure(LLMHTTPError("x", 400, "系统检测到输入可能包含不安全或敏感内容")) == "refusal"
    assert classify_failure(LLMHTTPError("x", 400, "request blocked by safety system")) == "refusal"
    assert classify_failure(LLMHTTPError("x", 400, "Model Not Exist")) == "infra"
    assert classify_failure(LLMHTTPError("x", 400, "invalid max_tokens")) == "infra"
    assert classify_failure(LLMHTTPError("x", 401, "Unauthorized")) == "infra"
    assert classify_failure(LLMError("模型调用超时")) == "infra"


@pytest.mark.asyncio
async def test_vision_rate_limit_stops_the_track_early(tmp_path, monkeypatch):
    """端点限流（智谱 1302）时不要逐页硬试：累计几次就整轨停下，其余页走文本轨。"""
    from app.pipeline import extract_vision as ev
    from app.services.llm import LLMHTTPError
    from app.schemas.pipeline import SlideCard

    calls: list[int] = []

    async def limited(db, role, system, prompt, images, schema, **kw):
        page = int(prompt.split("这是第 ")[1].split(" 页")[0])
        calls.append(page)
        raise LLMHTTPError(
            "HTTP 429", 429,
            '{"error":{"code":"1302","message":"您的账户已达到速率限制，请您控制请求频率"}}',
        )

    monkeypatch.setattr(ev, "chat_vision", limited)
    monkeypatch.setattr(ev, "SEM_LIMIT", 1)          # 顺序执行，便于数调用次数
    pngs = []
    for p in range(1, 13):
        f = tmp_path / f"slide_{p:02d}.png"
        Image.new("RGB", (100, 60), "white").save(f)
        pngs.append(f)
    cards = [SlideCard(page=p) for p in range(1, 13)]
    logs: list[str] = []
    out, disabled = await ev.run_vision_extract(
        None, pngs, cards, str(tmp_path), on_log=logs.append,
        cloud_vision=True, local_available=False, routing_mode="cloud_first",
    )
    assert out == {}
    assert "限流" in disabled
    assert len(calls) == ev._RATE_DISABLE       # 达到阈值就停，不再把后面每一页都撞一遍
    assert any("提前停止" in m for m in logs)


@pytest.mark.asyncio
async def test_vision_stops_when_job_cancelled(tmp_path, monkeypatch):
    """点「取消」后视觉轨不再发起新的调用（正在飞的那一页收完即停）。"""
    from app.pipeline import extract_vision as ev
    from app.schemas.pipeline import SlideCard

    calls: list[int] = []

    async def ok(db, role, system, prompt, images, schema, **kw):
        page = int(prompt.split("这是第 ")[1].split(" 页")[0])
        calls.append(page)
        return schema.model_validate({"page": page, "title": f"P{page}", "bullets": [], "latex_formulas": [], "figures": []})

    monkeypatch.setattr(ev, "chat_vision", ok)
    monkeypatch.setattr(ev, "SEM_LIMIT", 1)
    pngs = []
    for p in range(1, 9):
        f = tmp_path / f"slide_{p:02d}.png"
        Image.new("RGB", (100, 60), "white").save(f)
        pngs.append(f)
    cards = [SlideCard(page=p) for p in range(1, 9)]
    cancelled = {"yes": False}

    def should_cancel() -> bool:
        return len(calls) >= 2      # 第 2 页完成后用户取消

    out, disabled = await ev.run_vision_extract(
        None, pngs, cards, str(tmp_path), should_cancel=should_cancel,
        cloud_vision=True, local_available=False, routing_mode="cloud_first",
    )
    assert len(calls) <= 2
    assert out and disabled == ""


def _slides(tmp_path, pages):
    from app.schemas.pipeline import SlideCard

    pngs = []
    for p in pages:
        f = tmp_path / f"slide_{p:02d}.png"
        Image.new("RGB", (100, 60), "white").save(f)
        pngs.append(f)
    return pngs, [SlideCard(page=p, title=f"第{p}页", bullets=["要点"], notes="讲稿") for p in pages]


@pytest.mark.asyncio
async def test_pages_lost_to_a_transient_failure_are_reread_once(tmp_path, monkeypatch):
    """覆盖校验（移植自用户的医学导图工作流：任务页逐页对账，不许静默少页）。
    P2 首轮因超时回退文本轨，模型本身可用（P1、P3 成功）、整轨没降级 → 结束前补读一轮；
    读到的结果进结果集，页上留下的「图片待人工补充」标记随之撤掉，读全了就不报缺页。"""
    from app.pipeline import extract_vision as ev
    from app.services.llm import LLMError

    calls: list[int] = []
    timed_out: set[int] = set()

    async def flaky(db, role, system, prompt, images, schema, **kw):
        page = int(prompt.split("这是第 ")[1].split(" 页")[0])
        calls.append(page)
        if page == 2 and page not in timed_out:          # 只超时这一次
            timed_out.add(page)
            raise LLMError("模型调用超时")
        return schema.model_validate({"page": page, "title": f"P{page}", "bullets": [], "latex_formulas": [], "figures": []})

    monkeypatch.setattr(ev, "chat_vision", flaky)
    monkeypatch.setattr(ev, "SEM_LIMIT", 1)              # 顺序执行，便于数调用次数
    pngs, cards = _slides(tmp_path, (1, 2, 3))
    logs: list[str] = []
    out, disabled = await ev.run_vision_extract(
        None, pngs, cards, str(tmp_path), on_log=logs.append,
        cloud_vision=True, local_available=False, routing_mode="cloud_first",
    )
    assert set(out) == {1, 2, 3} and disabled == ""
    assert calls == [1, 2, 3, 2]                          # 首轮每页一次，只有 P2 补读
    assert any("补读一轮" in m and "P2" in m for m in logs)
    assert not any("视觉轨对账" in m for m in logs)      # 读全了就不报缺页
    assert cards[1].notes == "讲稿"                       # 读到了就不再标「图片待人工补充」
    assert out[2].page == 2 and (tmp_path / "vision" / "page_02.json").exists()   # 补读结果也进页级缓存


@pytest.mark.asyncio
async def test_pages_never_read_are_accounted_for_at_the_end(tmp_path, monkeypatch):
    """补读仍失败：结束时逐页对账（读全了几页、哪几页没读到），页上保留降级标记，这些页只按文字层处理。"""
    from app.pipeline import extract_vision as ev
    from app.services.llm import LLMError

    calls: list[int] = []

    async def always_slow(db, role, system, prompt, images, schema, **kw):
        page = int(prompt.split("这是第 ")[1].split(" 页")[0])
        calls.append(page)
        if page == 2:
            raise LLMError("模型调用超时")
        return schema.model_validate({"page": page, "title": f"P{page}", "bullets": [], "latex_formulas": [], "figures": []})

    monkeypatch.setattr(ev, "chat_vision", always_slow)
    monkeypatch.setattr(ev, "SEM_LIMIT", 1)
    pngs, cards = _slides(tmp_path, (1, 2, 3))
    logs: list[str] = []
    out, disabled = await ev.run_vision_extract(
        None, pngs, cards, str(tmp_path), on_log=logs.append,
        cloud_vision=True, local_available=False, routing_mode="cloud_first",
    )
    assert set(out) == {1, 3} and disabled == ""          # 有成功先例：整轨不降级
    assert calls == [1, 2, 3, 2]                          # 补读只补一轮，不无限重试
    assert cards[1].notes.endswith("[图片待人工补充]") and cards[0].notes == "讲稿"
    assert any("视觉轨对账：2/3 页有视觉理解；1 页没有（P2）" in m for m in logs)
    assert any("视觉轨对账" in m and "只按文字层处理" in m for m in logs)


def test_detect_hard_pages_and_mineru_probe(tmp_path):
    from app.pipeline import textbook as tb

    # 未装 MinerU 时探测为 False（本机一般未装；装了则跳过断言）
    if not tb.mineru_available():
        assert tb.run_mineru_hard_pages(str(tmp_path), "x.pdf", [1]) == 0

    pages_dir = tmp_path / "textbook" / "pages"
    pages_dir.mkdir(parents=True)
    (pages_dir / "page_0001.txt").write_text("--- [PAGE 1] ---\n", encoding="utf-8")        # 扫描页
    (pages_dir / "page_0002.txt").write_text("--- [PAGE 2] ---\n正常文字页", encoding="utf-8")
    (pages_dir / "page_0003.txt").write_text("--- [PAGE 3] ---\n" + "∫∑∂" * 3, encoding="utf-8")  # 公式密集
    hard = tb.detect_hard_pages(str(tmp_path), 3)
    assert hard == [1, 3]
