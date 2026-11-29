"""一键开发启动器：uvicorn(8000，不可用时顺延) + next dev(3000，/api 同源代理到后端)。

用法：
  cd backend && .venv/Scripts/python scripts/dev.py          # Windows venv
  python scripts/dev.py                                      # 已激活 venv / macOS / Linux
Ctrl+C 一并退出（Windows 上按进程树结束，避免 next 的子进程残留占用 3000 端口）。
启动后会自动打开浏览器 http://localhost:3000。
"""
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
FRONTEND = BACKEND.parent / "frontend"
BACKEND_PORTS = (8000, 8100, 8200, 8300)   # 前一个不能监听就顺延到下一个
FRONTEND_PORT = 3000
PY = sys.executable
NPM = "npm.cmd" if os.name == "nt" else "npm"


def _why_unbindable(port: int) -> str:
    """端口现在能不能监听：能就返回空串，否则返回原因。

    必须真的 bind 一次。只用 connect 探测只能看出「有没有人在听」，看不出 Windows 的保留端口段——
    装了 Docker Desktop / Hyper-V 的机器上，保留段每次开机还会变（实测整段 7998-8097 把 8000 盖住，
    bind 直接报 WinError 10013，而那个端口上并没有任何进程）。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows：已有进程在听时这里必须失败
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError as e:
            return f"{type(e).__name__}: {e}"
    return ""


def _pick_backend_port() -> int:
    """第一个能监听的后端端口；都不行返回 0。"""
    for port in BACKEND_PORTS:
        reason = _why_unbindable(port)
        if not reason:
            return port
        print(f"[dev] 端口 {port} 现在不能监听（{reason[:90]}）")
    return 0


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


def main() -> int:
    if not (FRONTEND / "node_modules").exists():
        print("前端依赖未安装：cd frontend && npm install")
        return 1
    backend_port = _pick_backend_port()
    front_err = _why_unbindable(FRONTEND_PORT)
    if not backend_port or front_err:
        print(f"没有可用端口（后端试过 {BACKEND_PORTS}，前端 {FRONTEND_PORT} {front_err}）："
              "可能上一次的服务还在运行，请先关闭它们。")
        return 1

    kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    procs: list[tuple[str, subprocess.Popen]] = []
    try:
        procs.append(("backend", subprocess.Popen(
            [PY, "-m", "uvicorn", "app.main:app", "--port", str(backend_port), "--log-level", "info"],
            cwd=str(BACKEND), **kwargs)))
        time.sleep(2)
        procs.append(("frontend", subprocess.Popen(
            [NPM, "run", "dev", "--", "--port", str(FRONTEND_PORT)],
            cwd=str(FRONTEND), env={**os.environ, "BACKEND_URL": f"http://127.0.0.1:{backend_port}"}, **kwargs)))
        threading.Timer(6.0, lambda: webbrowser.open(f"http://localhost:{FRONTEND_PORT}")).start()
        print(f"\n[dev] 知脉 CourseGraph：http://localhost:{FRONTEND_PORT}  （后端 :{backend_port}，Ctrl+C 全部退出）\n")
        while True:
            time.sleep(1)
            for name, p in procs:
                if p.poll() is not None:
                    raise RuntimeError(f"{name} 已退出（代码 {p.returncode}）")
    except (KeyboardInterrupt, RuntimeError) as e:
        if isinstance(e, RuntimeError):
            print(f"\n[dev] {e}")
        print("[dev] 正在退出…")
        for _, p in procs:
            _kill_tree(p.pid)
        return 0 if isinstance(e, KeyboardInterrupt) else 1


if __name__ == "__main__":
    sys.exit(main())
