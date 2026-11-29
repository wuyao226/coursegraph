"""知脉 CourseGraph · 桌面版启动器（打包成单个 exe 时的入口）。

它做五件事：
1. 定好用户数据目录（ZHIMAI_HOME，默认 `%LOCALAPPDATA%\\ZhimaiCourseGraph`）：数据库、课程文件、
   模型缓存都写在这里。exe 每次启动解压出来的临时目录是只读的，留下的东西必须写用户目录。
2. 让后端直接托管前端静态导出（ZHIMAI_WEB_DIR = 包内 `web/`），浏览器只访问一个同源地址，不需要 Node。
3. 选一个真正能监听的端口（8000 起步；Windows 保留端口段会顺延），启动 uvicorn，就绪后打开浏览器。
4. 常驻托盘：默认双击打开界面，「退出」停服务。托盘不可用时退化为后台运行（日志见用户目录）。
5. 重复启动只把已有实例的界面打开，不再起第二份服务（实例锁 + /api/health 确认）。

另外：打包后进程里没有独立的 Python 解释器，PowerPoint/WPS COM 子进程改用
`ZhimaiCourseGraph.exe --zhimai-com-worker …`，由这里分发给 app/pipeline/com_worker.py。
"""
import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "ZhimaiCourseGraph"
APP_TITLE = "知脉 CourseGraph"
HEALTH_SERVICE = "zhimai-coursegraph"
DEFAULT_PORTS = (8000, 8100, 8200, 8300)  # 与 scripts/dev.py 一致：前一个不能监听就顺延
STARTUP_TIMEOUT = 90                      # 秒；首次启动要导入依赖与样板课


# ---------- 路径 ----------

def _backend_dir() -> Path:
    """程序文件所在目录：开发时是 backend/，打包后是 PyInstaller 的临时解压目录。"""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def _web_dir() -> Path | None:
    """前端静态导出目录：包内 web/（构建时由 build_desktop.py 放进去）；开发时用 ../frontend/out。"""
    if getattr(sys, "frozen", False):
        candidate = _backend_dir() / "web"
    else:
        candidate = _backend_dir().parent / "frontend" / "out"
    return candidate if (candidate / "index.html").is_file() else None


def _home_dir(cli_value: str | None) -> Path:
    """用户数据目录：--home > ZHIMAI_HOME > 系统默认。"""
    if cli_value:
        return Path(cli_value).expanduser().resolve()
    if value := os.environ.get("ZHIMAI_HOME", "").strip():
        return Path(value).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_NAME


# ---------- 端口与实例 ----------

def _why_unbindable(port: int) -> str:
    """真的 bind 一次：Windows 的保留端口段上没有任何进程也会 bind 失败（WinError 10013）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(s, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError as e:
            return f"{type(e).__name__}: {e}"
    return ""


def _pick_port(preferred: int | None) -> int:
    if preferred:
        reason = _why_unbindable(preferred)
        if reason:
            _alert(f"端口 {preferred} 不能监听：{reason}")
            return 0
        return preferred
    for port in DEFAULT_PORTS:
        if not _why_unbindable(port):
            return port
    return 0


def _healthy(port: int, timeout: float = 1.5) -> bool:
    """确认端口上跑的是本程序（而不是别的服务恰好占着端口）。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data.get("service") == HEALTH_SERVICE
    except (OSError, ValueError):
        return False


def _read_runtime(home: Path) -> dict:
    try:
        return json.loads((home / "runtime.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_runtime(home: Path, port: int) -> None:
    (home / "runtime.json").write_text(
        json.dumps({"pid": os.getpid(), "port": port, "url": f"http://127.0.0.1:{port}"}, ensure_ascii=False),
        encoding="utf-8",
    )


def _try_lock(home: Path):
    """占住实例锁；返回打开的文件对象（必须一直留着到退出）。拿不到说明已有实例在跑。

    锁文件永远保持空文件：Windows 的文件锁会连带阻止别人写这片区域，所以 pid 之类的东西只放
    runtime.json，锁文件里不写任何内容。进程退出（包括崩溃）时系统自动释放锁，不会留下死锁。
    """
    handle = open(home / "instance.lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _open_existing(home: Path) -> bool:
    """已有实例：等它就绪（可能正在启动），然后打开它的界面。成功返回 True。"""
    deadline = time.time() + 30
    while time.time() < deadline:
        port = _read_runtime(home).get("port")
        if port and _healthy(int(port)):
            webbrowser.open(f"http://127.0.0.1:{port}")
            return True
        time.sleep(0.5)
    return False


# ---------- 窗口与日志 ----------

def _alert(message: str) -> None:
    """错误提示：打包后的窗口程序没有控制台，用系统弹窗；开发时打印即可。"""
    print(f"[desktop] {message}", flush=True)
    if getattr(sys, "frozen", False) and os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, APP_TITLE, 0x10)  # MB_ICONERROR
        except Exception:  # noqa: BLE001 弹窗失败不影响主流程
            pass


def _redirect_streams(home: Path) -> None:
    """窗口程序没有 stdout/stderr；把两者都接到 <home>/logs/desktop.log，port/uvicorn 的日志才有处可查。

    打包后一律写日志：双击启动时两个流本来就是 None，从资源管理器/命令行启动时又可能连着父进程的管道，
    两种情况用户都看不到，留着终端输出没有意义。
    """
    if not getattr(sys, "frozen", False) and sys.stdout is not None and sys.stderr is not None:
        return  # 开发 / 控制台运行：保留终端输出
    log_dir = home / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log = log_dir / "desktop.log"
    try:
        if log.is_file() and log.stat().st_size > 2 * 1024 * 1024:  # 简单轮转，只留一份旧的
            (log_dir / "desktop.1.log").unlink(missing_ok=True)
            log.replace(log_dir / "desktop.1.log")
    except OSError:
        pass
    stream = open(log, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None or getattr(sys, "frozen", False):
        sys.stdout = stream
    if sys.stderr is None or getattr(sys, "frozen", False):
        sys.stderr = stream


def _load_dotenv(home: Path) -> None:
    """<home>/.env 里的配置（模型 API key 等）在导入 app.core.config 之前进环境变量。"""
    path = home / ".env"
    if not path.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(path, override=False)
    except ImportError:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


# ---------- 托盘 ----------

def _icon_image():
    from PIL import Image

    for candidate in (
        _backend_dir() / "assets" / "zhimai.ico",
        _backend_dir().parent / "frontend" / "src" / "app" / "favicon.ico",
    ):
        if candidate.is_file():
            return Image.open(candidate).convert("RGBA")
    return None


def _run_tray(url: str, home: Path) -> bool:
    """常驻托盘。返回 True 表示已由托盘结束（正常），False 表示托盘不可用。"""
    try:
        import pystray
        from pystray import MenuItem
    except ImportError:
        return False
    image = _icon_image()
    if image is None:
        return False

    def open_ui(icon=None, item=None):
        webbrowser.open(url)

    def open_folder(icon=None, item=None):
        if os.name == "nt":
            os.startfile(home)  # noqa: S606 用户主动点「数据目录」时打开资源管理器
        else:
            webbrowser.open(home.as_uri())

    icon = pystray.Icon(
        APP_NAME,
        image,
        f"{APP_TITLE} · {url}",
        menu=pystray.Menu(
            MenuItem("打开知脉", open_ui, default=True),
            MenuItem("打开数据目录", open_folder),
            MenuItem("退出", lambda icon, item: icon.stop()),
        ),
    )
    try:
        icon.run()  # 阻塞在主线程（Windows 托盘的要求）；点「退出」后返回
    except Exception as e:  # noqa: BLE001 某些环境没有托盘（如无 explorer 的会话）
        print(f"[desktop] 托盘不可用：{type(e).__name__}: {e}", flush=True)
        return False
    return True


# ---------- 启动 ----------

def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=APP_NAME, description=f"{APP_TITLE} 桌面版")
    parser.add_argument("--port", type=int, default=None, help="固定端口（默认自动选 8000/8100/8200/8300）")
    parser.add_argument("--home", default=None, help="用户数据目录（默认 %%LOCALAPPDATA%%/ZhimaiCourseGraph）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--no-tray", action="store_true", help="不开托盘（调试用，Ctrl+C 或关进程退出）")
    # 内部参数：renderer.py 打包后会这样调自己跑 COM 子进程（见 app/pipeline/com_worker.py）
    parser.add_argument("--zhimai-com-worker", dest="com_worker", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    # COM 子进程：同一个 exe 的另一个调用方式（见 app/pipeline/com_worker.py）
    if args.com_worker is not None:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w")  # noqa: SIM115 子进程短暂存活，随进程退出
        if sys.stderr is None:
            sys.stderr = sys.stdout
        from app.pipeline import com_worker

        return com_worker.main(args.com_worker)

    home = _home_dir(args.home)
    home.mkdir(parents=True, exist_ok=True)
    _redirect_streams(home)

    lock = _try_lock(home)
    if lock is None:
        if _open_existing(home):
            return 0
        _alert("知脉已经在运行，但没有响应。请先在托盘中退出，或结束残留进程后重试。")
        return 1

    runtime_path = home / "runtime.json"
    try:
        web = _web_dir()
        if web is None:
            _alert("缺少前端静态文件（web/）。开发时请先执行：cd frontend && ZHIMAI_TARGET=static npm run build")
            return 1

        os.environ["ZHIMAI_HOME"] = str(home)
        os.environ["ZHIMAI_WEB_DIR"] = str(web)
        # 数据库必须和 ZHIMAI_HOME 在一起：backend/.env（开发用）里可能写着 DATABASE_URL 指向源码目录的库，
        # 桌面版的配置全在用户目录，不能把课程写到程序目录或开发库里。
        os.environ["DATABASE_URL"] = f"sqlite:///{(home / 'data' / 'zhimai.db').as_posix()}"
        os.environ.setdefault("PYTHONUTF8", "1")
        _load_dotenv(home)

        port = _pick_port(args.port)
        if not port:
            _alert(f"没有可用端口（试过 {', '.join(map(str, DEFAULT_PORTS))}）。"
                   "可能上一次的服务还在运行，或 Windows 保留了这一段端口。")
            return 1

        # 导入要放在环境变量设置之后：config 在导入时就会读 ZHIMAI_HOME / ZHIMAI_WEB_DIR
        from app.main import app as fastapi_app
        import uvicorn

        config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, access_log=False, log_level="info")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, name="zhimai-server", daemon=True)
        thread.start()

        url = f"http://127.0.0.1:{port}"
        deadline = time.time() + STARTUP_TIMEOUT
        ready = False
        while time.time() < deadline:
            if not thread.is_alive():
                break
            if _healthy(port):
                ready = True
                break
            time.sleep(0.25)
        if not ready:
            _alert(f"服务启动失败（{url}）。日志：{home / 'logs' / 'desktop.log'}")
            server.should_exit = True
            thread.join(timeout=5)
            return 1

        _write_runtime(home, port)
        print(f"[desktop] {APP_TITLE} 已启动：{url}  数据目录：{home}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)

        tray_running = False
        if not args.no_tray:
            tray_running = _run_tray(url, home)
            if not tray_running:
                print("[desktop] 托盘不可用：服务继续在后台运行，关闭本进程即退出。", flush=True)

        if tray_running:
            # 托盘「退出」：停服务、清理 runtime
            server.should_exit = True
            thread.join(timeout=10)
        else:
            # 没有托盘：保持进程存活（有控制台时 Ctrl+C 退出，窗口程序结束进程即退出）
            try:
                while thread.is_alive():
                    time.sleep(0.5)
            except KeyboardInterrupt:
                server.should_exit = True
                thread.join(timeout=10)
        return 0
    finally:
        runtime_path.unlink(missing_ok=True)
        try:
            lock.close()
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
