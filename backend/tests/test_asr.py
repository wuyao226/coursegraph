"""本地语音识别适配器测试：转写文件导入 / 引擎探测与降级 / 结果后处理 / 模型下载兜底。

除真实 ASR 外全部离线：不装引擎也能跑（用假的 faster_whisper 模块和假的下载器）。
真实转写用例标记 slow，需 `ZHIMAI_REAL_ASR=1` 且模型已下载才运行：
    cd backend && ZHIMAI_REAL_ASR=1 .venv/Scripts/python -m pytest tests/test_asr.py -q -m slow
"""
import importlib.util
import json
import os
import sys
import threading
import time
import types
import wave
from pathlib import Path

import pytest

from app.pipeline import asr
from app.pipeline.transcript import Segment, Transcript

SAMPLE_WAV = Path(__file__).resolve().parents[1] / "samples" / "lecture_ch3.wav"
KEYWORDS = ("三次握手", "必考", "大题", "注意看图", "选择题", "两次握手", "伪首部")
# 实测 small 模型会把「伪首部」听成同音的「围首部」，属已知局限（无提示的繁体基线同样听错），不纳入断言
KNOWN_MISSES = ("伪首部",)
HEAVY_MODULES = ("faster_whisper", "ctranslate2", "av", "huggingface_hub", "tokenizers", "numpy")


@pytest.fixture
def no_engine(monkeypatch):
    """模拟一台没装任何引擎的机器。"""
    monkeypatch.setattr(asr, "_ENGINE_ORDER", ())


# ---------- 引擎探测 / 导入 ----------

def test_import_does_not_load_engine():
    """模块导入保持轻量：重新执行一遍 asr.py，不得拉起引擎或数值库。"""
    before = set(sys.modules)
    spec = importlib.util.spec_from_file_location("asr_copy", asr.__file__)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert not set(HEAVY_MODULES) & (set(sys.modules) - before)
    assert mod.available_engines() == asr.available_engines()


def test_available_engines_type_and_priority():
    engines = asr.available_engines()
    assert isinstance(engines, list) and all(isinstance(e, str) for e in engines)
    assert engines == [e for e in asr._ENGINE_ORDER if e in engines]   # 按优先级
    assert engines == asr.available_engines()                          # 可重复调用


def test_available_engines_empty_when_not_installed(no_engine):
    assert asr.available_engines() == []


def test_no_engine_hint_fits_runner_log():
    """AsrUnavailable 是 RuntimeError；提示语完整落在 runner 日志的前 160 字内。"""
    assert issubclass(asr.AsrUnavailable, RuntimeError)
    assert len(asr._NO_ENGINE_HINT) <= 160 and "pip install" in asr._NO_ENGINE_HINT


def test_audio_without_engine_raises_unavailable(tmp_path, no_engine):
    wav = tmp_path / "课堂录音.wav"
    wav.write_bytes(b"RIFF")
    with pytest.raises(asr.AsrUnavailable, match="pip install -r requirements-asr.txt"):
        asr.transcribe(str(wav))


def test_missing_file_and_unsupported_type(tmp_path, no_engine):
    with pytest.raises(FileNotFoundError, match="找不到"):
        asr.transcribe(str(tmp_path / "不存在.wav"))
    odd = tmp_path / "recording.xyz"
    odd.write_bytes(b"x")
    with pytest.raises(ValueError, match="不支持的文件类型"):
        asr.transcribe(str(odd))


# ---------- 转写文件导入（零依赖路径） ----------

def test_timestamped_txt_and_untimed_lines(tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("[00:03] 同学们好\n[00:09] 今天讲传输层\n这一句没有时间戳，并入上一段\n\n[00:30] 下课\n", encoding="utf-8")
    tr = asr.transcribe(str(f))
    assert isinstance(tr, Transcript) and tr.backend == "transcript"
    assert [(s.start, s.text) for s in tr.segments] == [
        (3.0, "同学们好"),
        (9.0, "今天讲传输层 这一句没有时间戳，并入上一段"),     # 无时间戳行并入上一段
        (30.0, "下课"),
    ]
    assert tr.duration == 30.0


def test_srt_vtt_json_import(tmp_path, no_engine):
    def write(name, text):
        p = tmp_path / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    srt = "1\n00:00:01,000 --> 00:00:03,000\n第一句\n\n2\n00:00:04,000 --> 00:00:07,000\n第二句\n"
    assert [(s.start, s.end, s.text) for s in asr.transcribe(write("a.srt", srt)).segments] == [
        (1.0, 3.0, "第一句"), (4.0, 7.0, "第二句")]

    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n第一句\n\n00:00:04.000 --> 00:00:07.000\n第二句\n"
    assert [(s.start, s.end, s.text) for s in asr.transcribe(write("a.vtt", vtt)).segments] == [
        (1.0, 3.0, "第一句"), (4.0, 7.0, "第二句")]

    own = Transcript(segments=[Segment(1.0, 3.0, "第一句")], duration=3.0)
    tr = asr.transcribe(write("a.json", json.dumps(own.to_dict(), ensure_ascii=False)))
    assert tr.backend == "transcript" and tr.duration == 3.0
    assert [(s.start, s.end, s.text) for s in tr.segments] == [(1.0, 3.0, "第一句")]

    generic = [{"start": 1, "end": 3, "text": "第一句"}, {"start_time": 4, "end_time": 6.5, "text": " 第二句 "}]
    tr = asr.transcribe(write("b.json", json.dumps(generic, ensure_ascii=False)))
    assert [(s.start, s.end, s.text) for s in tr.segments] == [(1.0, 3.0, "第一句"), (4.0, 6.5, "第二句")]


def test_broken_transcript_file_is_a_clear_error(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match="转写文件解析失败（bad.json）"):
        asr.transcribe(str(bad))


# ---------- 假引擎：结果后处理 / 进度 / 串行 ----------

class _FakeModel:
    def __init__(self, segments):
        self.segments = segments
        self.supported_languages = ["zh", "en"]
        self.calls = 0
        self.active = 0
        self.max_active = 0

    def transcribe(self, audio, language=None, vad_filter=False, **kw):
        assert vad_filter is True and audio.size > 0
        self.calls += 1
        self.kw = kw
        self.active += 1
        self.max_active = max(self.max_active, self.active)

        def gen():
            try:
                for start, end, text in self.segments:
                    time.sleep(0.01)
                    yield types.SimpleNamespace(start=start, end=end, text=text)
            finally:
                self.active -= 1

        return gen(), types.SimpleNamespace(language=language or "zh")


def _fake_engine(monkeypatch, tmp_path, segments, seconds=60.0, decode=None, load_error=None):
    """把 faster_whisper 换成假模块：不下载、不加载真模型，只验证 asr.py 自己的逻辑。"""
    model = _FakeModel(segments)
    loads: list[dict] = []

    def whisper_model(path, **kw):
        loads.append({"path": path, **kw})
        if load_error:
            raise load_error
        return model

    fw = types.ModuleType("faster_whisper")
    fw.WhisperModel = whisper_model
    fw.decode_audio = decode or (lambda p, sampling_rate=16000: types.SimpleNamespace(size=int(sampling_rate * seconds)))
    monkeypatch.setitem(sys.modules, "faster_whisper", fw)
    monkeypatch.setattr(asr, "available_engines", lambda: ["faster_whisper"])
    model_dir = tmp_path / "本地模型"
    model_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("ASR_WHISPER_MODEL", str(model_dir))       # 本地目录：不触发下载
    monkeypatch.delenv("ASR_WHISPER_HINT", raising=False)
    monkeypatch.setattr(asr, "_MODEL", None)
    monkeypatch.setattr(asr, "_MODEL_KEY", None)
    wav = tmp_path / "lecture.wav"
    wav.write_bytes(b"RIFF")
    return model, loads, wav


def test_engine_filters_empty_normalizes_and_clamps(tmp_path, monkeypatch):
    model, loads, wav = _fake_engine(monkeypatch, tmp_path, [
        (1.0, 3.5, "  同学们好，今天讲\n传输层。 "),   # 首尾与内部空白规整
        (3.5, 4.0, "   "),                            # 空文本片段 → 过滤
        (4.0, 61.5, "这一句的结束时间超出音频"),       # end 超时长 → 截到时长
        (-0.5, 1.0, "这一句乱序"),                    # start<0 → 0；稳定排序后归位
    ])
    events: list[tuple] = []
    tr = asr.transcribe(str(wav), "zh", on_progress=lambda d, m: events.append((d, m)))

    assert loads == [{"path": str(tmp_path / "本地模型"), "device": "cpu", "compute_type": "int8",
                      "download_root": str(asr._WHISPER_CACHE_DIR)}]
    assert tr.backend == "faster_whisper" and tr.language == "zh" and tr.duration == 60.0
    assert [(s.start, s.end, s.text) for s in tr.segments] == [
        (0.0, 1.0, "这一句乱序"),
        (1.0, 3.5, "同学们好，今天讲 传输层。"),
        (4.0, 60.0, "这一句的结束时间超出音频"),
    ]
    starts = [s.start for s in tr.segments]
    assert starts == sorted(starts) and all(s.text and s.text == s.text.strip() for s in tr.segments)
    done = [d for d, _ in events]
    assert done[0] is None and isinstance(done[-1], int) and done[-1] == 3   # 阶段消息 + 段计数
    assert all(isinstance(m, str) and m for _, m in events)


def test_model_loaded_once_and_calls_serialized(tmp_path, monkeypatch):
    model, loads, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲"), (1.0, 2.0, "乙")])
    assert len(asr.transcribe(str(wav)).segments) == 2
    assert len(asr.transcribe(str(wav)).segments) == 2
    assert len(loads) == 1 and model.calls == 2                     # 模型进程内只加载一次

    threads = [threading.Thread(target=lambda: asr.transcribe(str(wav))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert model.calls == 5 and len(loads) == 1
    assert model.max_active == 1                                     # 调用之间串行


def test_progress_callback_failure_does_not_break_transcription(tmp_path, monkeypatch):
    _, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")])

    def boom(done, msg):
        raise ValueError("进度通道断了")

    assert len(asr.transcribe(str(wav), "zh", on_progress=boom).segments) == 1


def test_no_speech_is_an_error_not_empty_result(tmp_path, monkeypatch):
    _, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "  ")])
    with pytest.raises(RuntimeError, match="没有识别出任何语音内容"):
        asr.transcribe(str(wav))


def test_unsupported_language_is_a_clear_error(tmp_path, monkeypatch):
    _, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")])
    with pytest.raises(RuntimeError, match="不支持语种「fr」"):
        asr.transcribe(str(wav), "FR")


def test_decode_problems_are_clear_errors(tmp_path, monkeypatch):
    def broken(p, sampling_rate=16000):
        raise OSError("Invalid data found when processing input")

    _, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")], decode=broken)
    with pytest.raises(RuntimeError, match="音频解码失败（lecture.wav）"):
        asr.transcribe(str(wav))
    _, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")], seconds=0)
    with pytest.raises(RuntimeError, match="没有可解码的声音数据"):
        asr.transcribe(str(wav))


def test_language_normalization_and_auto_detect(tmp_path, monkeypatch):
    _, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "hello")])
    assert asr.transcribe(str(wav), " ZH ").language == "zh"
    assert asr.transcribe(str(wav), "").language == "zh"            # 空 → 交给引擎自动检测，记录检测结果


def test_simplified_chinese_hint_is_passed_as_hotwords(tmp_path, monkeypatch):
    """Whisper 对普通话默认常输出繁体：中文要带「用简体中文」提示（每个窗口前置的 hotwords）。"""
    model, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")])
    asr.transcribe(str(wav), "zh")
    assert model.kw["hotwords"] == asr._ZH_HINT
    assert "简体" in asr._ZH_HINT and "握手" not in asr._ZH_HINT      # 只约束文字风格，不含任何讲稿内容

    asr.transcribe(str(wav), "en")
    assert model.kw["hotwords"] is None                             # 其他语种默认不带

    monkeypatch.setenv("ASR_WHISPER_HINT", "")
    asr.transcribe(str(wav), "zh")
    assert model.kw["hotwords"] is None                             # 置空即关闭

    monkeypatch.setenv("ASR_WHISPER_HINT", "以下是英文课程录音。")
    asr.transcribe(str(wav), "en")
    assert model.kw["hotwords"] == "以下是英文课程录音。"             # 显式配置对所有语种生效


def test_unexpected_engine_error_is_wrapped_in_chinese(tmp_path, monkeypatch):
    model, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")])

    def explode(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(model, "transcribe", explode)
    with pytest.raises(RuntimeError, match="本地语音识别失败（RuntimeError: boom）"):
        asr.transcribe(str(wav))


def test_broken_engine_install_and_model_load_are_clear_errors(tmp_path, monkeypatch):
    model, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")])
    monkeypatch.setitem(sys.modules, "faster_whisper", None)        # 装了却导入不了（文件损坏 / 依赖缺失）
    with pytest.raises(asr.AsrUnavailable, match="安装不完整"):
        asr.transcribe(str(wav))

    _, _, wav = _fake_engine(monkeypatch, tmp_path, [(0.0, 1.0, "甲")], load_error=OSError("model.bin truncated"))
    # 路径按当前布局来（桌面版缓存目录在 <ZHIMAI_HOME>/cache/whisper），不写死 backend/.cache
    with pytest.raises(RuntimeError, match=r"模型「.+」加载失败.*删除 .*whisper"):
        asr.transcribe(str(wav))


def test_download_progress_and_error_propagation(monkeypatch):
    """下载在工作线程里进行：有回调时定期汇报、不堵调用线程；线程里的异常原样抛回。"""
    monkeypatch.setattr(asr, "_DL_POLL_S", 0.05)
    monkeypatch.setattr(asr, "_DL_REPORT_EVERY", 2)
    seen: list[tuple] = []

    def slow(repo_id, *, endpoint=None, local_files_only=False):
        assert threading.current_thread() is not threading.main_thread()
        time.sleep(0.3)
        return "DIR"

    monkeypatch.setattr(asr, "_snapshot_download", slow)
    report = asr._Progress(lambda done, msg: seen.append((done, msg)))
    assert asr._download_model("acme/fw-small", "small", report, endpoint=None) == "DIR"
    assert len(seen) >= 2 and all(d is None and "正在下载模型「small」" in m for d, m in seen)

    def broken(repo_id, **kwargs):
        raise ConnectionError("boom")

    monkeypatch.setattr(asr, "_snapshot_download", broken)
    with pytest.raises(ConnectionError, match="boom"):
        asr._download_model("acme/fw-small", "small", report, endpoint=None)
    with pytest.raises(ConnectionError, match="boom"):              # 没有回调时直接调用，不额外起线程
        asr._download_model("acme/fw-small", "small", asr._Progress(None), endpoint=None)


# ---------- 模型目录解析 / 下载兜底（假下载器） ----------

@pytest.fixture
def fake_hub(monkeypatch, tmp_path):
    """假的 huggingface_hub / faster_whisper.utils / 下载器：离线验证下载决策。"""
    errors = types.ModuleType("huggingface_hub.errors")

    class LocalEntryNotFoundError(FileNotFoundError):
        pass

    errors.LocalEntryNotFoundError = LocalEntryNotFoundError
    hub = types.ModuleType("huggingface_hub")
    hub.errors = errors
    utils = types.ModuleType("faster_whisper.utils")
    utils._MODELS = {"small": "acme/fw-small"}
    for name, mod in (("huggingface_hub", hub), ("huggingface_hub.errors", errors), ("faster_whisper.utils", utils)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(asr, "_WHISPER_CACHE_DIR", tmp_path / "whisper")
    for var in ("HF_ENDPOINT", "ASR_HF_MIRROR"):
        monkeypatch.delenv(var, raising=False)

    state = {"calls": [], "cached": False, "official": None, "mirror": None}

    def download(repo_id, *, endpoint=None, local_files_only=False):
        state["calls"].append((repo_id, endpoint, local_files_only))
        if local_files_only:
            if state["cached"]:
                return "CACHED"
            raise LocalEntryNotFoundError("not cached")
        if endpoint is None and state["official"]:
            raise state["official"]
        if endpoint is not None and state["mirror"]:
            raise state["mirror"]
        return f"DIR:{endpoint or '官方源'}"

    monkeypatch.setattr(asr, "_snapshot_download", download)
    return state


def test_cached_model_never_touches_network(fake_hub):
    fake_hub["cached"] = True
    assert asr._whisper_model_dir("small", asr._Progress(None)) == "CACHED"
    assert fake_hub["calls"] == [("acme/fw-small", None, True)]      # 只查本地缓存


def test_download_falls_back_to_mirror(fake_hub):
    fake_hub["official"] = ConnectionError("official source unreachable")
    msgs: list[str] = []
    got = asr._whisper_model_dir("small", asr._Progress(lambda done, m: msgs.append(m)))
    assert got == "DIR:https://hf-mirror.com"
    assert fake_hub["calls"] == [
        ("acme/fw-small", None, True),
        ("acme/fw-small", None, False),
        ("acme/fw-small", "https://hf-mirror.com", False),
    ]
    assert any("镜像" in m for m in msgs)                             # 换源要让人知道


def test_no_fallback_when_user_chose_endpoint(fake_hub, monkeypatch):
    monkeypatch.setenv("HF_ENDPOINT", "https://my-hub.example")
    fake_hub["official"] = ConnectionError("down")
    with pytest.raises(asr.AsrUnavailable, match="下载失败"):
        asr._whisper_model_dir("small", asr._Progress(None))
    assert all(endpoint is None for _, endpoint, _ in fake_hub["calls"])


def test_mirror_can_be_disabled_or_retargeted(fake_hub, monkeypatch):
    fake_hub["official"] = ConnectionError("down")
    monkeypatch.setenv("ASR_HF_MIRROR", "")
    with pytest.raises(asr.AsrUnavailable):
        asr._whisper_model_dir("small", asr._Progress(None))
    assert len(fake_hub["calls"]) == 2

    fake_hub["calls"].clear()
    monkeypatch.setenv("ASR_HF_MIRROR", "https://hub.internal")
    assert asr._whisper_model_dir("small", asr._Progress(None)) == "DIR:https://hub.internal"


def test_download_failure_reports_both_sources_and_fix(fake_hub):
    fake_hub["official"] = ConnectionError("官方 A")
    fake_hub["mirror"] = TimeoutError("镜像 B")
    with pytest.raises(asr.AsrUnavailable) as e:
        asr._whisper_model_dir("small", asr._Progress(None))
    msg = str(e.value)
    assert "官方 A" in msg and "镜像 B" in msg
    assert "acme/fw-small" in msg and "ASR_WHISPER_MODEL" in msg      # 给出可行的手动补救办法


def test_bad_model_config_is_actionable(fake_hub, tmp_path):
    with pytest.raises(asr.AsrUnavailable, match="ASR_WHISPER_MODEL.*不是模型名"):
        asr._whisper_model_dir("huge", asr._Progress(None))
    with pytest.raises(asr.AsrUnavailable, match="本地模型目录不存在"):
        asr._whisper_model_dir(str(tmp_path / "nope"), asr._Progress(None))
    assert fake_hub["calls"] == []


# ---------- 真实 ASR（慢，显式开启） ----------

def _model_cached() -> bool:
    """只查本地缓存（local_files_only），pytest 里不做几百 MB 的下载。"""
    name = asr._whisper_model_name()
    if Path(name).expanduser().is_dir():
        return True
    try:
        from faster_whisper.utils import _MODELS
        asr._snapshot_download(_MODELS.get(name, name), local_files_only=True)
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.slow
@pytest.mark.skipif(os.environ.get("ZHIMAI_REAL_ASR") != "1", reason="真实 ASR 较慢：设置 ZHIMAI_REAL_ASR=1 后运行")
def test_real_asr_transcribes_lecture():
    if not SAMPLE_WAV.is_file():
        pytest.skip("缺少测试音频：先运行 python scripts/make_lecture_audio.py")
    if "faster_whisper" not in asr.available_engines():
        pytest.skip("未安装 faster-whisper")
    if not _model_cached():
        pytest.skip("模型尚未下载：先在 pytest 之外执行一次 asr.transcribe")

    events: list[tuple] = []
    started = time.perf_counter()
    tr = asr.transcribe(str(SAMPLE_WAV), "zh", on_progress=lambda d, m: events.append((d, m)))
    elapsed = time.perf_counter() - started

    with wave.open(str(SAMPLE_WAV), "rb") as w:
        wav_seconds = w.getnframes() / w.getframerate()

    assert tr.backend == "faster_whisper" and tr.language == "zh"
    assert abs(tr.duration - wav_seconds) < 0.5
    assert len(tr.segments) >= len(KEYWORDS)
    assert all(0 <= s.start <= s.end <= tr.duration for s in tr.segments)
    assert [s.start for s in tr.segments] == sorted(s.start for s in tr.segments)
    assert all(s.text == s.text.strip() and s.text for s in tr.segments)
    assert isinstance(events[-1][0], int) and events[-1][0] == len(tr.segments)   # 「转写完成」总会送达
    print(f"\n真实 ASR：音频 {wav_seconds:.1f}s，转写 {elapsed:.1f}s（{wav_seconds / elapsed:.1f}x 实时），"
          f"{len(tr.segments)} 段")

    text = "".join(s.text for s in tr.segments)
    assert "傳" not in text and "選" not in text and "課" not in text   # 简体，而不是 Whisper 默认的繁体
    missing = [k for k in KEYWORDS if k not in text and k not in KNOWN_MISSES]
    assert not missing, f"讲稿关键词未识别出：{missing}\n{tr.render()}"
