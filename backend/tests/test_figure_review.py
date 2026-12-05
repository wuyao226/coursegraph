"""裁图核验（app/pipeline/figure_review.py）：VLM 给的坐标框裁出来的图，先回看一眼再决定嵌不嵌。

原先 bbox 裁剪是「裁了就用」：框偏了截掉半个坐标轴、框大了带进标题栏，没人发现。
"""
from pathlib import Path

from app.pipeline import figure_review
from app.schemas.pipeline import FigureCheck
from app.services import local_vlm


def _page(tmp_path: Path) -> Path:
    """一张 400×300 的「幻灯片」：中间一个黑框矩形当作要裁的图。"""
    from PIL import Image, ImageDraw

    p = tmp_path / "slide_05.png"
    im = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(im).rectangle((100, 75, 300, 225), outline="black", width=4)
    im.save(p)
    return p


def _size(path: Path) -> tuple[int, int]:
    from PIL import Image

    with Image.open(path) as im:
        return im.size


class _Calls:
    """记录视觉调用走了哪一层，并按预设依次给出核验结论。"""

    def __init__(self, verdicts, cloud_raises: bool = False):
        self.verdicts = list(verdicts)
        self.cloud_raises = cloud_raises
        self.layers: list[str] = []
        self.budgets: list = []

    def cloud(self, db, role, system, prompt, images, schema, **kw):
        self.layers.append("cloud")
        self.budgets.append(kw.get("max_tokens"))
        if self.cloud_raises:
            raise RuntimeError("云端不可用")
        return self._next()

    def local(self, db, system, prompt, image, schema):
        self.layers.append("local")
        return self._next()

    def _next(self) -> FigureCheck:
        v = self.verdicts.pop(0) if self.verdicts else {"verdict": "ok"}
        if isinstance(v, Exception):   # 预设「这一次核验调用本身失败」
            raise v
        return FigureCheck.model_validate(v) if isinstance(v, dict) else v


def _patch(monkeypatch, calls: _Calls):
    async def cloud(db, role, system, prompt, images, schema, **kw):
        return calls.cloud(db, role, system, prompt, images, schema, **kw)

    async def local(db, system, prompt, image, schema):
        return calls.local(db, system, prompt, image, schema)

    monkeypatch.setattr(figure_review, "chat_vision", cloud)
    monkeypatch.setattr(local_vlm, "chat_vision_local", local)


# ---------- 路由口径 ----------

def test_routing_follows_the_same_policy_as_page_extraction():
    a = figure_review._attempts
    assert a("cloud_first", local_available=True, cloud_vision=True, sensitive=False) == ["cloud", "local"]
    assert a("hybrid", local_available=True, cloud_vision=True, sensitive=False) == ["local", "cloud"]
    assert a("local_only", local_available=True, cloud_vision=True, sensitive=False) == ["local"]
    assert a("cloud_first", local_available=True, cloud_vision=True, sensitive=True) == ["local"]   # 敏感页不出本机
    assert a("cloud_first", local_available=False, cloud_vision=True, sensitive=False) == ["cloud"]
    assert a("cloud_first", local_available=False, cloud_vision=False, sensitive=False) == []


def test_apply_fix_maps_a_crop_relative_box_back_to_the_page():
    """首刀四周各留了 pad；修正框是相对裁图自身的位置坐标（[0,0,1,1] = 不变）：
    这里左右各往外扩一成（x1=-0.1、x2=1.1），上下不动。"""
    fixed = figure_review.apply_fix((0.2, 0.2, 0.8, 0.8), [-0.1, 0.0, 1.1, 1.0], pad=0.01)
    assert fixed[0] < 0.19 and abs(fixed[0] - (0.19 - 0.1 * 0.62)) < 1e-9
    assert fixed[2] > 0.81 and abs(fixed[2] - (0.81 + 0.1 * 0.62)) < 1e-9
    assert (fixed[1], fixed[3]) == (0.19, 0.81)
    clamped = figure_review.apply_fix((0.2, 0.2, 0.8, 0.8), [-5, -5, 5, 5])
    assert clamped == [0.0, 0.0, 1.0, 1.0]           # 不能伸出页面


async def test_review_falls_back_to_local_when_cloud_fails(monkeypatch):
    calls = _Calls([{"verdict": "ok"}], cloud_raises=True)
    _patch(monkeypatch, calls)
    out = await figure_review.review_crop(
        None, Path("x.png"), routing_mode="cloud_first", local_available=True, cloud_vision=True)
    assert out is not None and out.verdict == "ok" and calls.layers == ["cloud", "local"]


async def test_review_returns_none_when_nothing_is_available(monkeypatch):
    calls = _Calls([])
    _patch(monkeypatch, calls)
    assert await figure_review.review_crop(None, Path("x.png"), cloud_vision=False) is None
    assert calls.layers == []


# ---------- verified_crop 的四条路径 ----------

async def test_crop_that_passes_review_is_kept(tmp_path, monkeypatch):
    calls = _Calls([{"verdict": "ok"}])
    _patch(monkeypatch, calls)
    out = tmp_path / "res" / "ppt_p05_crop1.png"
    fa = await figure_review.verified_crop(
        _page(tmp_path), (0.25, 0.25, 0.75, 0.75), out, 5, desc="三次握手时序图", kind="mechanism")
    assert fa is not None and fa.verified and fa.review_note == ""
    assert fa.rel_path == "resources/ppt_p05_crop1.png" and fa.page == 5 and fa.origin == "crop"
    assert fa.kind == "mechanism" and fa.desc == "三次握手时序图"
    assert _size(out) == (208, 156)                 # bbox 加 1% 的边
    assert calls.budgets == [4000]                  # 思考型视觉模型的思考 token 计入预算：600 不够（真机实测）


async def test_crop_is_recut_once_when_the_reviewer_gives_a_corrected_box(tmp_path, monkeypatch):
    calls = _Calls([{"verdict": "recrop", "bbox_fixed": [-0.1, -0.1, 1.1, 1.1], "reason": "左侧坐标轴被裁掉"},
                    {"verdict": "ok"}])
    _patch(monkeypatch, calls)
    out = tmp_path / "res" / "ppt_p05_crop1.png"
    fa = await figure_review.verified_crop(_page(tmp_path), (0.25, 0.25, 0.75, 0.75), out, 5)
    assert fa is not None and fa.verified and "重裁" in fa.review_note
    assert _size(out) == (249, 187)                 # 首刀实际范围（0.24~0.76）四周各扩一成：0.52×1.2×400、×300
    assert calls.layers == ["cloud", "cloud"]       # 最多两次


async def test_crop_is_dropped_when_the_reviewer_says_so(tmp_path, monkeypatch):
    calls = _Calls([{"verdict": "drop", "complete": False, "reason": "只剩半张图，看不出是什么"}])
    _patch(monkeypatch, calls)
    logs = []
    out = tmp_path / "res" / "ppt_p05_crop1.png"
    fa = await figure_review.verified_crop(
        _page(tmp_path), (0.25, 0.25, 0.75, 0.75), out, 5, on_log=logs.append)
    assert fa is None and out.exists()              # 不进图资产清单，但文件留着备查
    assert logs and "核验未通过" in logs[0] and "P5" in logs[0]


async def test_recut_that_still_fails_is_dropped(tmp_path, monkeypatch):
    calls = _Calls([{"verdict": "recrop", "bbox_fixed": [0, 0, 1, 1]}, {"verdict": "drop", "reason": "仍不完整"}])
    _patch(monkeypatch, calls)
    fa = await figure_review.verified_crop(
        _page(tmp_path), (0.25, 0.25, 0.75, 0.75), tmp_path / "res" / "c.png", 5)
    assert fa is None and len(calls.layers) == 2


async def test_unreviewed_crop_is_kept_but_marked(tmp_path, monkeypatch):
    """没有任何可用的视觉模型：不替用户做决定——按原样采用，但注明没核验过。"""
    _patch(monkeypatch, _Calls([]))
    fa = await figure_review.verified_crop(
        _page(tmp_path), (0.25, 0.25, 0.75, 0.75), tmp_path / "res" / "c.png", 5, cloud_vision=False)
    assert fa is not None and fa.verified is False and "未核验" in fa.review_note


async def test_a_review_that_never_ran_reports_why(tmp_path, monkeypatch):
    """核验调用失败的原图要写进建库日志。真机上出现过「裁图核验 9 张通过、5 张没核验上」，
    却查不到那 5 张为什么没核验上——异常被直接吞掉了。"""
    calls = _Calls([RuntimeError("本地模型输出解析失败")], cloud_raises=True)   # 云端不可用，本地答得不对
    _patch(monkeypatch, calls)
    logs: list[str] = []
    out = tmp_path / "res" / "ppt_p05_crop1.png"
    fa = await figure_review.verified_crop(
        _page(tmp_path), (0.25, 0.25, 0.75, 0.75), out, 5, local_available=True, on_log=logs.append)
    assert fa is not None and fa.verified is False                       # 云端、本地都没做成：按原样采用
    assert "本地视觉模型 RuntimeError: 本地模型输出解析失败" in fa.review_note   # 说的是最后一层的失败原因
    assert len(logs) == 1 and logs[0].startswith("P5 的裁图没核验上（") and "按原样采用" in logs[0]
    assert calls.layers == ["cloud", "local"]


async def test_recrop_whose_second_review_never_ran_is_not_counted_as_verified(tmp_path, monkeypatch):
    """第一次核验给了修正框，重裁之后的那次核验调用本身失败（超时、余额不足…）：重裁的图还没有人回看过，
    不能记成「核验通过」——按重裁的采用，但标成没核验上，原因写进日志。"""
    calls = _Calls([{"verdict": "recrop", "bbox_fixed": [-0.1, -0.1, 1.1, 1.1], "reason": "左侧坐标轴被裁掉"},
                    RuntimeError("模型调用失败 HTTP 402: Insufficient Balance")])
    _patch(monkeypatch, calls)
    logs: list[str] = []
    out = tmp_path / "res" / "ppt_p05_crop1.png"
    fa = await figure_review.verified_crop(
        _page(tmp_path), (0.25, 0.25, 0.75, 0.75), out, 5, on_log=logs.append)
    assert fa is not None and fa.verified is False
    assert "重裁后没核验上" in fa.review_note and "HTTP 402" in fa.review_note
    assert len(logs) == 1 and "重裁后没核验上" in logs[0] and "HTTP 402" in logs[0] and "按重裁的采用" in logs[0]
    assert calls.layers == ["cloud", "cloud"]


def test_figure_check_accepts_flag_words_but_not_gibberish():
    """本地 qwen2.5vl:3b 真机实测（14 张裁图无一例外）：三项判断都写成 "ok" 而不是 JSON 的 true，
    严格校验下每一次核验都失败——纯本地档的裁图核验形同虚设。认得出的说法照单全收，认不出的照旧报错。"""
    import pytest
    from pydantic import ValidationError

    ok = FigureCheck.model_validate({"complete": "ok", "clean": "Yes", "legible": "true", "verdict": " OK "})
    assert (ok.complete, ok.clean, ok.legible, ok.verdict) == (True, True, True, "ok")
    mixed = FigureCheck.model_validate(
        {"complete": "ok", "clean": "no", "legible": "合格", "verdict": "Recrop", "bbox_fixed": ["0", "0", "1", "1"]})
    assert (mixed.complete, mixed.clean, mixed.legible, mixed.verdict) == (True, False, True, "recrop")
    assert mixed.bbox_fixed == [0.0, 0.0, 1.0, 1.0]                      # 重裁要认这种修正框
    with pytest.raises(ValidationError):
        FigureCheck.model_validate({"complete": "maybe"})                # 认不出的判断不猜：报错 → 没核验上，图仍保留
    with pytest.raises(ValidationError):
        FigureCheck.model_validate({"verdict": "perhaps"})


async def test_too_small_box_yields_nothing(tmp_path, monkeypatch):
    _patch(monkeypatch, _Calls([]))
    assert await figure_review.verified_crop(
        _page(tmp_path), (0.5, 0.5, 0.51, 0.51), tmp_path / "res" / "c.png", 5) is None
