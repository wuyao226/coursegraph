"""课堂录音转写数据模型 + 文本转写导入（零依赖路径，P4 难题3）。

- Segment/Transcript 是 ASR 引擎（asr.py）与管线之间的唯一契约；
- 文本转写导入：用户已有的 .txt（[mm:ss] 文本）/.srt/.vtt/.json 转写文件可直接使用，
  未安装本地 ASR 引擎时的平滑降级路径（知识不丢，只是换一种来源）。
"""
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

TRANSCRIPT_EXTS = {".txt", ".srt", ".vtt", ".json"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".wma", ".mp4", ".mkv", ".amr"}

_TS = re.compile(r"(\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?)")


@dataclass
class Segment:
    start: float      # 秒
    end: float        # 秒
    text: str


@dataclass
class Transcript:
    segments: list[Segment] = field(default_factory=list)
    duration: float = 0.0
    backend: str = "unknown"   # funasr | faster_whisper | transcript | ...
    language: str = "zh"

    def render(self) -> str:
        """渲染为「[mm:ss] 文本」行（prompt 输入与可视化共用）。"""
        return "\n".join(f"[{format_ts(s.start)}] {s.text}" for s in self.segments)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Transcript":
        segs = [Segment(**s) for s in d.get("segments", [])]
        return cls(
            segments=segs,
            duration=float(d.get("duration") or (segs[-1].end if segs else 0.0)),
            backend=d.get("backend", "unknown"),
            language=d.get("language", "zh"),
        )


def format_ts(sec: float) -> str:
    """秒 → mm:ss（≥1 小时用 h:mm:ss）；溯源「录音 mm:ss」的规范格式。"""
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def parse_ts(token: str) -> float | None:
    """解析 mm:ss / h:mm:ss / mm:ss.mmm / hh:mm:ss,mmm → 秒；非法返回 None。

    小数部分单独处理：不能把毫秒当成第三段数值（否则 01:05.500 会被算成 1 小时 5 分 500 秒）。
    """
    if not (m := _TS.fullmatch(token.strip())):
        return None
    main, _, frac = m.group(1).replace(",", ".").partition(".")
    try:
        secs = 0.0
        for part in main.split(":"):
            secs = secs * 60 + float(part)
    except ValueError:
        return None
    if frac:
        secs += float(f"0.{frac}")
    return secs


def transcript_path(course_data_dir: str) -> Path:
    return Path(course_data_dir) / "audio" / "transcript.json"


def save_transcript(tr: Transcript, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(tr.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")


def load_transcript(path: Path) -> Transcript | None:
    if not path.exists():
        return None
    try:
        return Transcript.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return None


# ---------- 文本转写导入 ----------

def _clean(lines: list[str]) -> str:
    return " ".join(ln.strip() for ln in lines if ln.strip()).strip()


def _from_srt_vtt(text: str) -> list[Segment]:
    """SRT / WebVTT：以时间轴行 `HH:MM:SS,mmm --> HH:MM:SS,mmm` 分块。"""
    segs: list[Segment] = []
    buf: list[str] = []
    cur: Segment | None = None
    for raw in text.replace("\r", "").split("\n"):
        line = raw.strip()
        if "-->" in line:
            if cur and cur.text:
                segs.append(cur)
            a, b = line.split("-->", 1)
            start = parse_ts(a.split()[-1])
            end = parse_ts(b.split()[0])
            cur = Segment(start or 0.0, end or 0.0, "") if start is not None else None
            buf = []
        elif cur is not None:
            if not (line.isdigit() or line.upper().startswith("WEBVTT") or line.startswith(("NOTE", "STYLE"))):
                buf.append(line)
            cur.text = _clean(buf)
    if cur and cur.text:
        segs.append(cur)
    return segs


def _from_timestamped_text(text: str) -> list[Segment]:
    """带时间戳文本：`[mm:ss] 文本` / `mm:ss 文本` / `mm:ss-mm:ss 文本`；无时间戳的行并入上一段。"""
    segs: list[Segment] = []
    for raw in text.replace("\r", "").split("\n"):
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^[\[\(（]?(\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?)\s*(?:[-–~]\s*(\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?))?\s*[\]\)）]?\s*[:：]?\s*(.*)$", line)
        if m and (start := parse_ts(m.group(1))) is not None:
            end = parse_ts(m.group(2)) if m.group(2) else start
            segs.append(Segment(start, max(start, end), m.group(3).strip()))
        elif segs:
            segs[-1].text = f"{segs[-1].text} {line}".strip()
        else:
            segs.append(Segment(0.0, 0.0, line))
    return [s for s in segs if s.text]


def load_transcript_file(path: Path) -> Transcript:
    """解析 .txt/.srt/.vtt/.json 转写文件为 Transcript（时长取最后一段结束时间）。"""
    ext = path.suffix.lower()
    text = path.read_text(encoding="utf-8-sig", errors="ignore")
    if ext == ".json":
        data = json.loads(text)
        if isinstance(data, dict) and "segments" in data:
            tr = Transcript.from_dict(data)
        else:  # 兼容通用 [{start|start_time, end|end_time, text}]
            segs = []
            for it in data:
                a = it.get("start", it.get("start_time", 0))
                b = it.get("end", it.get("end_time", a))
                segs.append(Segment(float(a), float(b), str(it.get("text", "")).strip()))
            tr = Transcript(segments=[s for s in segs if s.text])
    elif ext in (".srt", ".vtt"):
        tr = Transcript(segments=_from_srt_vtt(text))
    else:
        tr = Transcript(segments=_from_timestamped_text(text))
    tr.backend = "transcript"
    tr.duration = max(tr.duration, max((s.end for s in tr.segments), default=0.0))
    return tr
