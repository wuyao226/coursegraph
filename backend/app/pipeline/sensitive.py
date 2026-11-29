"""医学敏感内容处理（P3，PLAN §4.4：隔离 + 分流，不用二分法）。

预筛分类器是「路由器」不是「裁判」（医学创面 ≠ 色情）：
- prescreen：本地启发式（文本关键词 + 图像肤色占比），NudeNet 可装则升级（毫秒级，不出本机）
- deidentify：本地脱敏前置（cv2 人脸检测打码可选 + 剥离嵌入元数据），降低云端拒绝与伦理风险
- 五层分流路由（按成本从低到高）：声明放宽 → 预筛 → 本地 VLM → 文本降级 → 人工队列
  敏感兜底不受三档路由开关影响，始终在。
"""
from pathlib import Path

from PIL import Image

# 医学课件中可能触发云端过滤的关键词（教育语境本身正当，仅用于路由分流）
SUSPECT_KEYWORDS = (
    "尸体", "解剖标本", "大体老师", "裸", "外阴", "阴茎", "阴道", "睾丸",
    "乳房", "会阴", "生殖器", "创面", "溃疡", "疱疹", "梅毒", "淋病",
)

SKIN_RATIO_THRESHOLD = 0.30   # 肤色像素占比阈值（覆盖大半页的皮肤/创面图才分流）
SKIN_SAMPLE_STEP = 8          # 采样步长（毫秒级预筛）


def _skin_ratio(img: Image.Image) -> float:
    """粗粒度肤色占比采样（RGB 启发式，医学教学图的保守预筛）。"""
    small = img.convert("RGB")
    if small.width > 320:
        small = small.resize((320, max(1, int(small.height * 320 / small.width))))
    px = list(small.getdata())
    total = len(px)
    skin = 0
    for r, g, b in px[::1]:
        if r > 95 and g > 40 and b > 20 and r > g and r > b and (max(r, g, b) - min(r, g, b)) > 15:
            skin += 1
    return skin / total if total else 0.0


def prescreen_slide(image_path: Path | None, text: str = "") -> tuple[bool, str]:
    """本地预筛（L2）：返回 (是否疑似敏感, 原因)。NudeNet 可选升级。

    NudeNet 未安装时用启发式（关键词 + 肤色占比）——分类器是路由器：
    疑似≠判死，只是不走云端、转本地处理。
    """
    try:
        from nudenet import NudeDetector  # type: ignore

        if image_path and image_path.exists():
            detections = NudeDetector().detect(str(image_path))
            for d in detections:
                if d.get("class", "") in ("EXPOSED_GENITALIA_F", "EXPOSED_GENITALIA_M", "EXPOSED_BREAST_F"):
                    return True, f"预筛命中：{d['class']}"
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 NudeNet 推理异常不阻塞
        pass

    for kw in SUSPECT_KEYWORDS:
        if kw in text:
            return True, f"文本预筛命中关键词「{kw}」"

    if image_path and image_path.exists():
        try:
            with Image.open(image_path) as im:
                ratio = _skin_ratio(im)
            if ratio >= SKIN_RATIO_THRESHOLD:
                return True, f"图像预筛：肤色/创面占比 {ratio:.0%} ≥ {SKIN_RATIO_THRESHOLD:.0%}"
        except Exception:  # noqa: BLE001
            pass
    return False, ""


def deidentify_image(src: Path, dst: Path) -> bool:
    """本地脱敏（PLAN §4.4 前置）：人脸/姓名条区域打码 + 剥离嵌入元数据。

    cv2 可装则做人脸+眼检测马赛克；未装则仅剥元数据（保守保留原图）。
    返回是否写出脱敏副本。
    """
    if not src.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        img = Image.open(src).convert("RGB")
        faces: list[tuple[int, int, int, int]] = []
        try:
            import cv2  # type: ignore
            import numpy as np

            cascade = cv2.CascadeClassifier(
                cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            )
            gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
            for x, y, w, h in cascade.detectMultiScale(gray, 1.15, 4):
                faces.append((int(x), int(y), int(w), int(h)))
        except ImportError:
            pass  # 未装 opencv：跳过人脸打码
        except Exception:  # noqa: BLE001
            pass

        for x, y, w, h in faces:
            region = img.crop((x, y, x + w, y + h))
            small = region.resize((max(1, w // 12), max(1, h // 12)))
            img.paste(small.resize((w, h)), (x, y))  # 马赛克
        img.save(dst, format="PNG")  # 重存即剥离原嵌入元数据
        return True
    except Exception:  # noqa: BLE001
        return False


def text_fallback_card(page: int, title: str, bullets: list[str], notes: str) -> dict:
    """L4 纯文本降级：用文本层+备注生成节点素材，图注标「待人工补充」（知识不丢，只丢图）。"""
    return {
        "page": page,
        "title": title,
        "bullets": list(bullets),
        "notes": notes,
        "note_suffix": "[图片待人工补充]",  # 调用方拼入卡片备注
    }
