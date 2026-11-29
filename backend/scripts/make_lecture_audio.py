"""生成「课堂录音」测试音频：计算机网络 第3章 传输层（讲稿见 SCRIPT，每行一句）。

用 Windows 自带的 PowerShell System.Speech 合成中文语音（优先 Microsoft Huihui Desktop / zh-CN，
语速稍放慢），逐句朗读并串成一段连续的课堂录音，作为本地语音识别（app/pipeline/asr.py）
可复现、可对照的测试素材。

用法：python scripts/make_lecture_audio.py [输出目录]        （默认 backend/samples）
产物：
  lecture_ch3.wav         16 kHz / 单声道 / 16-bit PCM（声卡引擎不支持时退回引擎默认格式）
  lecture_ch3.script.txt  讲稿原文，每行一句，供人工对照识别结果
两个文件都在且讲稿未变则跳过，可重复运行。
"""
import base64
import os
import shutil
import subprocess
import sys
import wave
from pathlib import Path

SAMPLE_RATE = 16000
RATE = -1                      # 语速：-10..10，0 为正常，-1 稍放慢
PAUSE_MS = 500                 # 句间停顿，模拟老师换气
VOICE = "Microsoft Huihui Desktop"

# 讲稿原样保留（含英文缩写两侧的空格），每行一句
SCRIPT = [
    "同学们好，今天我们讲第三章传输层。",
    "传输层为应用进程之间提供端到端的逻辑通信，这一章主要有两个协议，UDP 和 TCP。",
    "先看 UDP。UDP 是无连接的，发送数据之前不需要建立连接，它尽最大努力交付，不保证可靠，而且是面向报文的，保留应用层给的边界。",
    "UDP 没有拥塞控制，支持一对一、一对多、多对多的通信，首部只有八个字节，开销很小。这一块主要出选择题。",
    "再看 UDP 的校验。发送方在数据前面加一个十二字节的伪首部，和首部、数据一起计算校验和。注意，伪首部只用于计算校验，并不真正交给网络层传输，这个细节要记住。",
    "接下来是 TCP，这是本章的重点。TCP 是面向连接的、可靠的、面向字节流的传输层协议，提供全双工通信，只能是点对点，一对一。",
    "TCP 建立连接要经过三次握手。第一步，客户端发送一个 SYN 报文，序号是 x。第二步，服务端回复 SYN 加 ACK，确认号是 x 加一，同时带上自己的序号 y。第三步，客户端再回一个 ACK，确认号是 y 加一。这三步大家一定要记住。",
    "那为什么不能两次握手？这个必考，画个星号。如果只握手两次，一个已经失效的连接请求报文突然传到了服务端，服务端以为是新的请求，发出确认就建立了连接，但客户端并没有发数据，服务端就一直等着，白白浪费了资源。所以要三次握手，让客户端最后确认一次。这道题经常出大题，大家要会画图并且说明原因。",
    "最后简单说一下释放连接。TCP 释放连接要四次挥手，主动关闭的一方发完最后一个 ACK 之后，要等待两倍的 MSL，也就是两倍的报文最大生存时间，这个状态叫 TIME_WAIT，注意看图。",
    "本章的重点就是三次握手和为什么不能两次握手，其它的以选择题为主。下课。",
]

# 只用 ASCII：经 -EncodedCommand（UTF-16LE base64）传入，路径含中文也不受代码页影响
_PS_SYNTH = r"""
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}   # 中文报错不乱码
try {
    Add-Type -AssemblyName System.Speech
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $voices = $synth.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo }
    $pick = $voices | Where-Object { $_.Name -eq '__VOICE__' } | Select-Object -First 1
    if (-not $pick) { $pick = $voices | Where-Object { $_.Culture.Name -like 'zh-*' } | Select-Object -First 1 }
    if (-not $pick) { [Console]::Error.WriteLine('NO_ZH_VOICE'); exit 2 }
    [Console]::Error.WriteLine('VOICE=' + $pick.Name)
    $synth.SelectVoice($pick.Name)
    $synth.Rate = __RATE__
    $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
        __RATE_HZ__, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
        [System.Speech.AudioFormat.AudioChannel]::Mono)
    $synth.SetOutputToWaveFile('__WAV__', $fmt)
    $first = $true
    foreach ($line in [System.IO.File]::ReadAllLines('__TXT__', [System.Text.Encoding]::UTF8)) {
        $t = $line.Trim()
        if ($t -eq '') { continue }
        if ($first) {
            $synth.Speak($t)
            $first = $false
        } else {
            $ssml = '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="zh-CN">' +
                    '<break time="__PAUSE__ms"/>' + [System.Security.SecurityElement]::Escape($t) + '</speak>'
            $synth.SpeakSsml($ssml)
        }
    }
    $synth.Dispose()
    exit 0
} catch {
    [Console]::Error.WriteLine('TTS_ERROR: ' + $_.Exception.Message)
    exit 1
}
"""


def find_powershell() -> str | None:
    """Windows PowerShell 5.1（自带 System.Speech；pwsh 7 默认没有）。"""
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if exe.is_file():
        return str(exe)
    return shutil.which("powershell")


def synth_wav(script_txt: Path, wav: Path) -> str:
    """逐句合成到 wav；返回实际使用的声音名。"""
    ps = find_powershell()
    if ps is None:
        raise RuntimeError("找不到 Windows PowerShell（System.Speech），无法合成测试音频。")

    def q(p: Path) -> str:
        return str(p.resolve()).replace("'", "''")

    script = (_PS_SYNTH.replace("__VOICE__", VOICE).replace("__RATE__", str(RATE))
              .replace("__RATE_HZ__", str(SAMPLE_RATE)).replace("__PAUSE__", str(PAUSE_MS))
              .replace("__WAV__", q(wav)).replace("__TXT__", q(script_txt)))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    proc = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    err = (proc.stderr or "").strip()
    if proc.returncode != 0 or not wav.is_file():
        hint = ""
        if "NO_ZH_VOICE" in err:
            hint = "系统没有中文语音（需要「Microsoft Huihui Desktop」或其他 zh-CN 声音）。"
        elif "TTS_ERROR" in err:
            hint = "System.Speech 合成失败。"
        raise RuntimeError(f"语音合成失败（退出码 {proc.returncode}）：{hint} {err}".strip())
    for line in err.splitlines():
        if line.startswith("VOICE="):
            return line[6:].strip()
    return VOICE


def wav_info(path: Path) -> dict:
    with wave.open(str(path), "rb") as w:
        return {
            "channels": w.getnchannels(), "rate": w.getframerate(), "width": w.getsampwidth(),
            "duration": w.getnframes() / w.getframerate(),
        }


def make_lecture(out_dir: Path) -> list[Path]:
    """生成 lecture_ch3.wav 与 lecture_ch3.script.txt；返回新生成的文件。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    wav, txt = out_dir / "lecture_ch3.wav", out_dir / "lecture_ch3.script.txt"
    text = "\n".join(SCRIPT) + "\n"
    fresh = []

    if not txt.is_file() or txt.read_text(encoding="utf-8-sig") != text:
        txt.write_text(text, encoding="utf-8")           # 原样按行写入，供人工对照
        fresh.append(txt)
        if wav.is_file():                                # 讲稿变了，旧音频作废
            wav.unlink()

    if not wav.is_file():
        tmp = wav.with_suffix(".tmp.wav")
        tmp.unlink(missing_ok=True)
        voice = synth_wav(txt, tmp)
        os.replace(tmp, wav)                             # 成功后才落位，不会留下半截文件
        info = wav_info(wav)
        print(f"已合成 {wav.name}：{info['duration']:.1f} 秒 · {info['rate']} Hz · "
              f"{info['channels']} 声道 · {info['width'] * 8} bit · 声音 {voice} · 语速 {RATE}")
        fresh.append(wav)
    return fresh


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "samples"
    made = make_lecture(target)
    if made:
        print("已生成：" + "、".join(p.name for p in made))
    else:
        print(f"已存在，跳过：{target / 'lecture_ch3.wav'} 与 {target / 'lecture_ch3.script.txt'}")
