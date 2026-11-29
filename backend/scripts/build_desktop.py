"""构建知脉 CourseGraph 桌面版单文件 exe。

两步：
1. 前端静态导出：`ZHIMAI_TARGET=static npm run build` → frontend/out（不需要 Node 运行时）
2. PyInstaller onefile：后端 + 前端 out/ + 样板课包 + 图标 → backend/dist/ZhimaiCourseGraph.exe

用法（在 backend/ 下用项目 venv）：
  .venv/Scripts/python scripts/build_desktop.py                 # 默认不含课堂录音转写，体积小、启动快
  .venv/Scripts/python scripts/build_desktop.py --with-asr      # 含 faster-whisper（约 +150MB）
  .venv/Scripts/python scripts/build_desktop.py --skip-frontend  # 复用已有的 frontend/out

为什么默认不带 ASR：faster-whisper 的运行时（ctranslate2/onnxruntime/av/tokenizers）≈150MB，
而模型首次使用还要另下 480MB；课堂录音仍支持导入已有的 .txt/.srt/.vtt/.json 转写文件，零依赖。
需要音频就地转写时用 --with-asr 构建。
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
REPO = BACKEND.parent
FRONTEND = REPO / "frontend"
DIST = BACKEND / "dist"
BUILD = BACKEND / "build"
NAME = "ZhimaiCourseGraph"

# 只用于在建库时转写课堂录音；不装也能用已有的转写文件
ASR_MODULES = ("faster_whisper", "ctranslate2", "onnxruntime", "av", "tokenizers", "huggingface_hub")

# 服务端用不到、体积又大的包：显式排除，避免误打进来
EXCLUDES = (
    "tkinter", "unittest", "pytest", "matplotlib", "pandas", "scipy", "IPython",
    "jupyter", "notebook", "pymupdf4llm", "pymupdf_layout", "fonttools",
    "PyQt5", "PySide6", "torch", "torchvision",
)

HIDDEN_IMPORTS = (
    # 托盘在 Windows 上走 pystray._win32；pystray 的 hook 之外再显式点名一次
    "pystray._win32",
    # COM（PowerPoint / WPS 渲染）——动态绑定用不到 gen_py，但要把这些模块带上
    "pythoncom", "pywintypes", "win32com", "win32com.client", "win32com.client.dynamic",
    # 上传是 multipart，FastAPI 里是惰性导入，PyInstaller 的分析看不到
    "multipart", "python_multipart",
)


def _run(cmd: list[str], cwd: Path) -> None:
    print(f"\n[build] {' '.join(cmd)}  (cwd={cwd})", flush=True)
    result = subprocess.run(cmd, cwd=str(cwd), check=False)
    if result.returncode != 0:
        raise SystemExit(f"[build] 命令失败（代码 {result.returncode}）：{cmd[0]}")


def build_frontend_env() -> None:
    """带 ZHIMAI_TARGET=static 跑 next build（Windows 上不能靠 shell 前缀赋值，走 env）。"""
    npm = "npm.cmd" if os.name == "nt" else "npm"
    if not (FRONTEND / "node_modules").is_dir():
        raise SystemExit("[build] 前端依赖未安装：cd frontend && npm install")
    env = {**os.environ, "ZHIMAI_TARGET": "static"}
    print(f"\n[build] ZHIMAI_TARGET=static {npm} run build  (cwd={FRONTEND})", flush=True)
    result = subprocess.run([npm, "run", "build"], cwd=str(FRONTEND), env=env, check=False)
    if result.returncode != 0:
        raise SystemExit(f"[build] 前端静态导出失败（代码 {result.returncode}）")
    if not (FRONTEND / "out" / "index.html").is_file():
        raise SystemExit("[build] 前端导出没有生成 out/index.html")


def build_exe(with_asr: bool) -> Path:
    icon = BACKEND / "assets" / "zhimai.ico"
    if not icon.is_file():
        raise SystemExit("[build] 缺少图标 backend/assets/zhimai.ico")

    datas = [
        (FRONTEND / "out", "web"),
        (BACKEND / "samples" / "bundles", "samples/bundles"),
        (BACKEND / "assets", "assets"),
    ]
    missing = [str(src) for src, _ in datas if not src.exists()]
    if missing:
        raise SystemExit(f"[build] 缺少要打包的目录：{missing}")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", NAME,
        "--distpath", str(DIST), "--workpath", str(BUILD), "--specpath", str(BUILD),
        "--icon", str(icon),
    ]
    for src, dest in datas:
        cmd += ["--add-data", f"{src}{os.pathsep}{dest}"]
    for module in EXCLUDES:
        cmd += ["--exclude-module", module]
    if not with_asr:
        for module in ASR_MODULES:
            cmd += ["--exclude-module", module]
    for module in HIDDEN_IMPORTS:
        cmd += ["--hidden-import", module]
    cmd.append(str(BACKEND / "desktop_main.py"))

    print(f"\n[build] PyInstaller onefile（{'含' if with_asr else '不含'}课堂录音转写）", flush=True)
    _run(cmd, cwd=BACKEND)

    exe = DIST / f"{NAME}.exe"
    if not exe.is_file():
        raise SystemExit(f"[build] 没有生成 {exe}")
    return exe


def main() -> int:
    parser = argparse.ArgumentParser(description="构建知脉 CourseGraph 桌面版单文件 exe")
    parser.add_argument("--with-asr", action="store_true", help="打包课堂录音本地转写（约 +150MB）")
    parser.add_argument("--skip-frontend", action="store_true", help="复用已有的 frontend/out")
    args = parser.parse_args()

    if not args.skip_frontend:
        build_frontend_env()
    elif not (FRONTEND / "out" / "index.html").is_file():
        raise SystemExit("[build] --skip-frontend 但 frontend/out 不存在（先跑一次完整构建）")

    exe = build_exe(args.with_asr)
    size = exe.stat().st_size / (1024 * 1024)
    print(f"\n[build] 完成：{exe}  ({size:.0f} MB)")
    print("[build] 双击即可运行；首次启动较慢（onefile 解压 + 导入依赖），之后会快一些。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
