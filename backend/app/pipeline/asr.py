"""课堂录音本地语音识别（ASR）适配器：音频 → Transcript。

管线只依赖三样：AsrUnavailable / available_engines() / transcribe()。

设计要点
- 导入轻量：引擎包（faster-whisper、ctranslate2、av …）一律在函数内延迟导入，
  所以没装引擎时 `import app.pipeline.asr` 不报错——available_engines() 如实返回空列表，
  transcribe() 对音频抛带中文安装指引的 AsrUnavailable。
- 已有转写文件（.txt/.srt/.vtt/.json）走零依赖导入，不需要引擎。
- 模型进程内只加载一次；调用用一把锁串行（CPU 密集，单个模型实例不做并发）。
- 模型缓存在 backend/.cache/whisper（桌面版在用户目录 <ZHIMAI_HOME>/cache/whisper），不碰用户主目录；首次使用自动下载，
  官方源连不上时自动改走镜像（ASR_HF_MIRROR 可改地址，置空即关闭）。
- 中文默认带一句「用简体中文转写」的提示（hotwords，每个 30 秒窗口都前置）：
  Whisper 对普通话默认常输出繁体，这句提示让结果稳定为简体。ASR_WHISPER_HINT 可改，置空即关闭。
"""
import importlib.util
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app.core.config import CACHE_DIR
from app.pipeline.transcript import (
    AUDIO_EXTS,
    TRANSCRIPT_EXTS,
    Segment,
    Transcript,
    format_ts,
    load_transcript_file,
)


class AsrUnavailable(RuntimeError):
    """没有可用的本地语音识别引擎；str(e) 是给用户看的中文指引（怎么装 / 怎么修）。"""


class _AsrError(RuntimeError):
    """引擎或音频本身的问题（下不下模型、解码失败、没识别出内容）；消息同样是中文。"""


_ProgressFn = Callable[[int | None, str], None]

_WHISPER_CACHE_DIR = CACHE_DIR / "whisper"                    # 模型缓存（download_root）；位置见 core/config.py
_WHISPER_MODEL_ENV = "ASR_WHISPER_MODEL"                     # 模型名 / HF 仓库 ID / 本地模型目录
_WHISPER_HINT_ENV = "ASR_WHISPER_HINT"                       # 提示词（hotwords）；置空即关闭
_ZH_HINT = "以下是普通话的课堂录音，请用简体中文和中文标点符号转写。"
_WHISPER_DEFAULT_MODEL = "small"
_WHISPER_FILES = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*")
_SAMPLE_RATE = 16000
_HF_ENDPOINT_ENV = "HF_ENDPOINT"
_MIRROR_ENV = "ASR_HF_MIRROR"
_MIRROR_DEFAULT = "https://hf-mirror.com"
_DL_POLL_S = 2.0          # 下载期间每隔这么久看一眼进度
_DL_REPORT_EVERY = 3      # 每 N 次轮询汇报一次（默认 6 秒一条，免得刷屏）

# 引擎按优先级排列；探测只看顶层包是否已安装（find_spec，不执行引擎代码、不联网）
_ENGINE_ORDER = ("faster_whisper",)
_ENGINE_MODULES = {
    "faster_whisper": ("faster_whisper", "ctranslate2", "av", "tokenizers", "huggingface_hub"),
}

_NO_ENGINE_HINT = (
    "未安装本地语音识别引擎（faster-whisper），无法转写录音。"
    "安装方法：cd backend && .venv/Scripts/pip install -r requirements-asr.txt（CPU 即可，无需 GPU）；"
    "也可以直接提供已有的转写文件（.txt/.srt/.vtt/.json）。"
)   # runner.py 只显示前 160 字，关键信息放前面
_INSTALL_CMD = "cd backend && .venv/Scripts/pip install -r requirements-asr.txt"

_LOCK = threading.Lock()   # 模型加载 + 转写整体串行
_MODEL = None              # 进程内唯一的 faster-whisper 模型实例
_MODEL_KEY = None          # 该实例对应的配置 (模型, 缓存目录)，配置变了才重新加载


def available_engines() -> list[str]:
    """已安装的本地引擎名，按优先级排序（如 ["faster_whisper"]）。纯探测：无副作用、可重复调用。"""
    return [
        name for name in _ENGINE_ORDER
        if all(importlib.util.find_spec(mod) is not None for mod in _ENGINE_MODULES[name])
    ]


def transcribe(path: str, language: str = "zh", on_progress: _ProgressFn | None = None) -> Transcript:
    """音频 / 转写文件 → Transcript。

    - 扩展名属于 TRANSCRIPT_EXTS：直接 load_transcript_file（零依赖导入路径）。
    - 音频：按 available_engines() 优先级选第一个引擎；一个都没有抛 AsrUnavailable。
    - on_progress(done_segments, message) 在工作线程里被调用：done_segments 为 None 表示
      处于模型下载/加载等阶段，为整数表示已转写的段数。回调自身出错不影响转写。
    - 模型进程内只加载一次，调用之间串行；引擎出任何问题都抛中文错误，不静默返回空结果。
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"找不到录音或转写文件：{p}")
    ext = p.suffix.lower()
    if ext in TRANSCRIPT_EXTS:
        try:
            return load_transcript_file(p)
        except Exception as e:  # noqa: BLE001  解析失败要让人看得出是哪个文件、什么原因
            raise RuntimeError(f"转写文件解析失败（{p.name}）：{e}") from e
    if ext not in AUDIO_EXTS:
        raise ValueError(
            f"不支持的文件类型「{ext or '无扩展名'}」：录音请用 {'/'.join(sorted(AUDIO_EXTS))}，"
            f"已有转写请用 .txt/.srt/.vtt/.json"
        )

    engines = available_engines()
    if not engines:
        raise AsrUnavailable(_NO_ENGINE_HINT)
    if engines[0] != "faster_whisper":
        raise AsrUnavailable(f"引擎「{engines[0]}」已安装，但当前后端没有对应的适配实现。")

    report = _Progress(on_progress)
    with _LOCK:
        try:
            return _run_faster_whisper(p, language, report)
        except (AsrUnavailable, _AsrError):
            raise
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"本地语音识别失败（{type(e).__name__}: {e}）") from e


# ---------- 进度 ----------

class _Progress:
    """包装 on_progress：段进度限频（每秒最多一次），回调自身异常被吞掉。"""

    def __init__(self, cb: _ProgressFn | None):
        self._cb = cb
        self._last = 0.0

    @property
    def quiet(self) -> bool:
        return self._cb is None

    def __call__(self, done: int | None, message: str, *, force: bool = False) -> None:
        if self._cb is None:
            return
        now = time.monotonic()
        if not force and done is not None and now - self._last < 1.0:
            return
        self._last = now
        try:
            self._cb(done, message)
        except Exception:  # noqa: BLE001  进度提示失败不能连累转写
            pass


# ---------- faster-whisper ----------

def _run_faster_whisper(path: Path, language: str, report: _Progress) -> Transcript:
    """调用方必须持有 _LOCK。"""
    try:
        from faster_whisper import WhisperModel, decode_audio
    except Exception as e:  # noqa: BLE001
        raise AsrUnavailable(
            f"语音识别引擎 faster-whisper 安装不完整（{type(e).__name__}: {e}）。请执行 {_INSTALL_CMD} 修复。"
        ) from e

    name = _whisper_model_name()
    lang = (language or "").strip().lower() or None      # None = 交给引擎自动检测
    report(None, "正在准备语音识别模型…")
    model = _whisper_model(name, report)
    if lang is not None and lang not in model.supported_languages:
        raise _AsrError(f"模型「{name}」不支持语种「{lang}」：请改用多语种模型（如 small），或检查 language 参数。")

    report(None, f"模型「{name}」已就绪，正在解码音频…")
    try:
        audio = decode_audio(str(path), sampling_rate=_SAMPLE_RATE)
    except Exception as e:  # noqa: BLE001
        hint = ""
        if "metadata_errors" in str(e):   # faster-whisper 1.2.x 的解码依赖该参数，av 19 起已删除
            hint = f"这是 faster-whisper 与 av 版本不兼容，请执行 {_INSTALL_CMD} 安装匹配的 av。"
        raise _AsrError(
            f"音频解码失败（{path.name}）：{type(e).__name__}: {e}。{hint}"
            "请确认文件未损坏，或先转成 16kHz 单声道 WAV。"
        ) from e
    if audio.size < _SAMPLE_RATE // 10:
        raise _AsrError(f"音频过短或没有可解码的声音数据（{path.name}）。")
    duration = audio.size / _SAMPLE_RATE

    report(None, f"开始转写：音频 {format_ts(duration)}，模型 {name}（CPU / int8，语种 {lang or '自动'}）…")
    segments, info = model.transcribe(audio, language=lang, vad_filter=True, hotwords=_whisper_hint(lang))
    out: list[Segment] = []
    for seg in segments:
        text = " ".join(seg.text.split())
        if not text:                                    # 过滤空文本片段
            continue
        start = min(max(float(seg.start), 0.0), duration)
        end = min(max(float(seg.end), start), duration)
        out.append(Segment(round(start, 2), round(end, 2), text))
        report(len(out), f"已转写 {len(out)} 段 · {format_ts(end)} / {format_ts(duration)}")

    out.sort(key=lambda s: s.start)                     # 稳定排序：保证 start 单调不减
    if not out:
        raise _AsrError(f"没有识别出任何语音内容（{path.name}）：音频可能没有说话声、语种不符或录音质量过低。")
    report(len(out), f"转写完成：共 {len(out)} 段", force=True)
    return Transcript(segments=out, duration=round(duration, 3), backend="faster_whisper",
                      language=lang or info.language)


def _whisper_model_name() -> str:
    return (os.environ.get(_WHISPER_MODEL_ENV) or "").strip() or _WHISPER_DEFAULT_MODEL


def _whisper_hint(lang: str | None) -> str | None:
    """每个窗口都前置的提示（hotwords）。不设环境变量时只对中文给默认提示；显式配置则对所有语种生效。"""
    if _WHISPER_HINT_ENV in os.environ:
        return os.environ[_WHISPER_HINT_ENV].strip() or None
    return _ZH_HINT if lang == "zh" else None


def _whisper_model(name: str, report: _Progress):
    """取进程内共享的 faster-whisper 模型（首次调用时下载 + 加载）。调用方必须持有 _LOCK。"""
    global _MODEL, _MODEL_KEY
    key = (name, str(_WHISPER_CACHE_DIR))
    if _MODEL is not None and _MODEL_KEY == key:
        return _MODEL

    from faster_whisper import WhisperModel

    model_dir = _whisper_model_dir(name, report)
    report(None, f"正在把模型「{name}」加载进内存…")
    try:
        model = WhisperModel(model_dir, device="cpu", compute_type="int8",
                             download_root=str(_WHISPER_CACHE_DIR))
    except Exception as e:  # noqa: BLE001
        raise _AsrError(
            f"语音识别模型「{name}」加载失败（{type(e).__name__}: {e}）。"
            f"模型文件可能不完整：删除 {CACHE_DIR / 'whisper'} 后重试。"
        ) from e
    _MODEL, _MODEL_KEY = model, key
    return model


def _whisper_model_dir(name: str, report: _Progress) -> str:
    """模型名 / HF 仓库 ID / 本地目录 → 本地模型目录（没有缓存时下载到 _WHISPER_CACHE_DIR）。"""
    local = Path(name).expanduser()
    if local.is_dir():
        return str(local)

    try:
        from faster_whisper.utils import _MODELS   # 模型名 → 官方转换仓库，与 faster-whisper 自己的下载逻辑一致
        from huggingface_hub.errors import LocalEntryNotFoundError
    except Exception as e:  # noqa: BLE001
        raise AsrUnavailable(
            f"语音识别引擎 faster-whisper 安装不完整（{type(e).__name__}: {e}）。请执行 {_INSTALL_CMD} 修复。"
        ) from e

    if local.is_absolute() or name.startswith((".", "~")):
        raise AsrUnavailable(f"{_WHISPER_MODEL_ENV} 指向的本地模型目录不存在：{local}")
    repo_id = name if "/" in name else _MODELS.get(name)
    if not repo_id:
        raise AsrUnavailable(
            f"{_WHISPER_MODEL_ENV} 配置无效：「{name}」不是模型名（如 tiny、base、small、medium、large-v3）、"
            f"本地模型目录或 Hugging Face 仓库 ID。"
        )

    try:  # ① 只查本地缓存：下载过就完全不联网（离线也能用）
        return _snapshot_download(repo_id, local_files_only=True)
    except LocalEntryNotFoundError:
        pass

    _WHISPER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    source = os.environ.get(_HF_ENDPOINT_ENV) or "官方源"
    report(None, f"首次使用，正在下载模型「{name}」（{repo_id}，{source}）…")
    try:  # ② 官方源（或用户用 HF_ENDPOINT 指定的源）
        return _download_model(repo_id, name, report, endpoint=None)
    except Exception as first:  # noqa: BLE001
        mirror = _mirror_endpoint()
        if mirror is None:
            raise _download_failed(name, repo_id, source, first, None) from first
        report(None, f"{source}下载失败，改用镜像 {mirror} 重试…")
        official_error = first   # except 块结束时 first 会被 Python 删除，先留一份
    try:  # ③ 镜像兜底
        return _download_model(repo_id, name, report, endpoint=mirror)
    except Exception as second:  # noqa: BLE001
        raise _download_failed(name, repo_id, source, official_error, second) from second


def _mirror_endpoint() -> str | None:
    """镜像兜底地址。用户自己设了 HF_ENDPOINT 就尊重其选择；ASR_HF_MIRROR 置空即关闭兜底。"""
    if os.environ.get(_HF_ENDPOINT_ENV):
        return None                                   # 用户自己指定了源，尊重其选择
    return os.environ.get(_MIRROR_ENV, _MIRROR_DEFAULT).strip() or None


def _download_failed(name: str, repo_id: str, source: str, first: BaseException,
                     second: BaseException | None) -> AsrUnavailable:
    detail = f"{source}：{_brief(first)}" + ("" if second is None else f"；镜像：{_brief(second)}")
    return AsrUnavailable(
        f"语音识别模型「{name}」下载失败（{detail}）。请检查网络或代理后重试；"
        f"或把 {repo_id} 的模型文件下载到本地目录，再用 {_WHISPER_MODEL_ENV} 指向该目录。"
    )


def _brief(e: BaseException) -> str:
    return " ".join(f"{type(e).__name__}: {e}".split())[:160]


def _download_model(repo_id: str, name: str, report: _Progress, endpoint: str | None) -> str:
    """下载到缓存目录。没有逐字节回调，所以在工作线程里下载、这边定期汇报已缓存体积。"""
    if report.quiet:
        return _snapshot_download(repo_id, endpoint=endpoint)

    box: dict[str, object] = {}
    done = threading.Event()

    def _work() -> None:
        try:
            box["dir"] = _snapshot_download(repo_id, endpoint=endpoint)
        except BaseException as e:  # noqa: BLE001  原样转交给调用线程
            box["error"] = e
        finally:
            done.set()

    threading.Thread(target=_work, name="asr-model-download", daemon=True).start()
    ticks = 0
    while not done.wait(_DL_POLL_S):
        ticks += 1
        if ticks % _DL_REPORT_EVERY == 0:
            report(None, f"正在下载模型「{name}」…模型缓存目录已占用 {_dir_size_mb(_WHISPER_CACHE_DIR):.0f} MB")
    if (err := box.get("error")) is not None:
        raise err   # type: ignore[misc]
    return str(box["dir"])


def _snapshot_download(repo_id: str, *, endpoint: str | None = None, local_files_only: bool = False) -> str:
    """huggingface_hub.snapshot_download 的薄封装：缓存目录固定、只要模型文件、不打印进度条。"""
    import warnings

    import huggingface_hub
    from tqdm.auto import tqdm

    class _SilentBar(tqdm):
        def __init__(self, *args, **kwargs):
            kwargs["disable"] = True
            super().__init__(*args, **kwargs)

    with warnings.catch_warnings():
        # Windows 没开开发者模式时不支持符号链接，hub 会直接把文件落进 snapshots（实测不会双倍占盘），这句警告只会吓人
        warnings.filterwarnings("ignore", message=".*cache-system uses symlinks.*")
        return huggingface_hub.snapshot_download(
            repo_id,
            cache_dir=str(_WHISPER_CACHE_DIR),
            allow_patterns=list(_WHISPER_FILES),
            endpoint=endpoint,
            local_files_only=local_files_only,
            tqdm_class=_SilentBar,
        )


def _dir_size_mb(path: Path) -> float:
    total = 0
    for f in path.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except OSError:   # 下载中的文件可能被改名/删除
            pass
    return total / 1e6
