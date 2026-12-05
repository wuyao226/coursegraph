"""裁图核验：VLM 给的坐标框裁出来的图，先让视觉模型回看一眼，再决定要不要嵌进导图。

原先 bbox 裁剪是「裁了就用」：框偏一点就截掉半条坐标轴，框大了就把幻灯片标题栏、页脚一起裁进来，
没人发现，直到导图里出现一张缺角的图。用户自己做导图的工作流里，裁完必须回看（完整、干净、字可读），
不合格就调坐标重裁——这里把这一步搬进来，由代码把关。

每张裁图最多两次视觉调用：
- verdict=ok → 采用；
- verdict=recrop 且给了修正框 → 按修正框重裁一次再查，这次 ok 才采用；
- verdict=drop、没给修正框、第二次仍不过 → 不进图资产清单（文件留在 resources/ 里备查），记日志说明原因。
核验调用本身出错、或没有任何可用的视觉模型 → 不替用户做决定：按原样采用，verified=False、注明没核验过，
并把原因写进建库日志（重裁之后的核验没做成也是一样：修正框是模型估的，没人回看过就不算「通过」）。

路由与逐页提取一致（敏感页不出本机）：敏感页和 local_only 档只走本地 VLM；混合档本地优先、云端兜底。
"""
from pathlib import Path

from sqlalchemy.orm import Session

from app.pipeline import renderer
from app.pipeline.renderer import FigureAsset
from app.schemas.pipeline import FigureCheck
from app.services import local_vlm
from app.services.llm import chat_vision

FIGURE_CHECK_SYSTEM = (
    "你是课件插图质检员。给你看一张从幻灯片上裁出来的图，判断它能不能直接放进学习导图。"
    "只报告你在图里真实看到的问题，不要凭猜测判不合格：\n"
    "- complete：图形主体是否完整——有没有被裁掉一截（缺了半条坐标轴、缺了一侧的标注、图表被拦腰切断）；\n"
    "- clean：是否干净——有没有带进幻灯片的标题栏、页脚、页码，或旁边与这张图无关的文字；\n"
    "- legible：图里的文字和线条是否看得清。\n"
    "三项都合格 → verdict=ok。框偏了但能估计出正确范围 → verdict=recrop 并给出 bbox_fixed。"
    "残缺到看不出是什么、或只是装饰/空白 → verdict=drop。拿不准时判 ok：宁可多一张略有瑕疵的图，也不要丢掉有用的图。"
    "只输出 JSON。"
)


def _prompt(desc: str) -> str:
    about = f"（提取时对它的描述：{desc[:80]}）" if desc else ""
    return (
        f"这是一张从幻灯片上裁下来的图{about}。判断它能不能直接放进学习导图。"
        "输出 JSON：{complete, clean, legible, verdict, bbox_fixed, reason}。"
        "bbox_fixed 是相对这张裁图自身的修正框 [x1,y1,x2,y2]：[0,0,1,1] 表示不变；"
        "要往外多留就小于 0 或大于 1（左侧多留两成写 x1=-0.2），要裁掉就往内收；不需要修正就给 []。"
    )
# 提示词不要改成「complete: true/false，不要写 ok」这种带类型的写法：真机实测本地 3B 模型会因此改口，
# 对每张图都照抄 clean=false 和示例里的 -0.2 修正框（14/14），原本能用的图全被判成要重裁；
# 答成 "ok" 这类文字由 FigureCheck 的解析兜住（schemas/pipeline.py）。


def _attempts(routing_mode: str, local_available: bool, cloud_vision: bool, sensitive: bool) -> list[str]:
    """这一张图可以问谁，按先后顺序。与 extract_vision 的五层路由同一个口径。"""
    if sensitive or routing_mode == "local_only":
        return ["local"] if local_available else []
    local = ["local"] if local_available else []
    cloud = ["cloud"] if cloud_vision else []
    return local + cloud if routing_mode == "hybrid" else cloud + local


async def review_crop(
    db: Session | None,
    crop_png: Path,
    desc: str = "",
    *,
    routing_mode: str = "cloud_first",
    local_available: bool = False,
    cloud_vision: bool = True,
    sensitive: bool = False,
    on_error=None,
) -> FigureCheck | None:
    """让视觉模型回看一张裁图。没有任何可用模型、或每次调用都失败时返回 None（调用方按「没核验」处理）；
    最后一次的失败原因交给 on_error。原先异常在这里被直接吞掉：建库日志里只看得到「N 张没核验上」，
    看不到是余额不足、超时还是模型答得不对。"""
    last = ""
    for label in _attempts(routing_mode, local_available, cloud_vision, sensitive):
        try:
            if label == "local":
                return await local_vlm.chat_vision_local(db, FIGURE_CHECK_SYSTEM, _prompt(desc), crop_png, FigureCheck)
            # 输出预算要留够思考：推理型视觉模型（deepseek-flash）的思考 token 计入 max_tokens，
            # 真机实测给 600 时有的图思考就用掉 600、正文为空，核验直接失败（一次真实建库里 14 张有 5 张如此）
            return await chat_vision(
                db, "figure_check", FIGURE_CHECK_SYSTEM, _prompt(desc), [crop_png], FigureCheck, max_tokens=4000,
            )
        except Exception as e:  # noqa: BLE001 这一层不可用就换下一层；全都不行由调用方按没核验处理
            last = f"{'本地' if label == 'local' else '云端'}视觉模型 {type(e).__name__}: {str(e)[:160]}"
    if last and on_error:
        on_error(last)
    return None


def apply_fix(bbox, fix, pad: float = 0.01) -> list[float]:
    """把「相对这张裁图自身」的修正框换算回整页的归一化坐标。

    crop_figure 裁的时候在四个方向各留了 pad 的边，所以首刀实际覆盖的范围比 bbox 大一圈；
    修正框是相对这个实际范围说的，先还原实际范围再按比例伸缩。
    """
    x1, y1, x2, y2 = (float(v) for v in bbox)
    ax1, ay1 = max(0.0, x1 - pad), max(0.0, y1 - pad)
    ax2, ay2 = min(1.0, x2 + pad), min(1.0, y2 + pad)

    def clamp(v: float) -> float:
        return min(1.0, max(0.0, v))

    return [
        clamp(ax1 + float(fix[0]) * (ax2 - ax1)),
        clamp(ay1 + float(fix[1]) * (ay2 - ay1)),
        clamp(ax1 + float(fix[2]) * (ax2 - ax1)),
        clamp(ay1 + float(fix[3]) * (ay2 - ay1)),
    ]


async def verified_crop(
    page_png: Path,
    bbox,
    out_path: Path,
    page: int,
    *,
    desc: str = "",
    kind: str = "",
    db: Session | None = None,
    routing_mode: str = "cloud_first",
    local_available: bool = False,
    cloud_vision: bool = True,
    sensitive: bool = False,
    on_log=None,
) -> FigureAsset | None:
    """裁一张图并核验。返回可以进图资产清单的 FigureAsset；核验没过关返回 None。

    db / 路由参数与 run_vision_extract 一致，由调用方传入。
    """
    routing = dict(
        routing_mode=routing_mode, local_available=local_available, cloud_vision=cloud_vision, sensitive=sensitive,
    )
    asset = renderer.crop_figure(page_png, tuple(bbox), out_path, page=page)
    if asset is None:
        return None
    asset.desc, asset.kind = desc, kind

    def why(notes: list[str]) -> str:
        return notes[-1] if notes else "没有可用的视觉模型"

    notes: list[str] = []
    check = await review_crop(db, out_path, desc, on_error=notes.append, **routing)
    if check is None:
        asset.verified = False
        asset.review_note = f"未核验（{why(notes)}）"
        if on_log:
            on_log(f"P{page} 的裁图没核验上（{why(notes)}）：按原样采用，图里的内容仍由文字节点承载")
        return asset
    if check.verdict == "ok":
        return asset

    if check.verdict == "recrop" and len(check.bbox_fixed) == 4:
        again = renderer.crop_figure(page_png, tuple(apply_fix(bbox, check.bbox_fixed)), out_path, page=page, pad=0.0)
        if again is not None:
            asset = again   # 重裁覆盖同一个文件，宽高以新图为准
            asset.desc, asset.kind = desc, kind
            notes.clear()
            second = await review_crop(db, out_path, desc, on_error=notes.append, **routing)
            if second is not None and second.verdict == "ok":
                asset.review_note = f"按核验意见重裁过（{check.reason[:60]}）"
                return asset
            if second is None:
                # 修正框是模型估的，重裁之后还没有人回看过：不能当成「核验通过」，如实标成没核验上
                asset.verified = False
                asset.review_note = f"按核验意见重裁过，重裁后没核验上（{why(notes)[:80]}）"
                if on_log:
                    on_log(f"P{page} 的裁图按核验意见重裁过，但重裁后没核验上（{why(notes)}）：按重裁的采用")
                return asset
            check = second

    asset.verified = False
    asset.review_note = f"核验未通过：{check.reason[:120]}"
    if on_log:
        on_log(f"P{page} 的裁图核验未通过（{check.reason[:60]}），不嵌进导图，图里的内容仍由文字节点承载")
    return None
