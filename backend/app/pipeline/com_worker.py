"""PowerPoint / WPS COM 子进程：渲染 slide、老格式 .ppt 转 .pptx。

为什么要单独进程：COM 调用可能弹窗或卡死，放在 Web 服务进程里会把整个建库任务挂住；
独立子进程可以带超时、超时即放弃，Office 崩溃也影响不到服务本身（见 renderer._run_com）。

两种运行方式：
- 开发 / Docker：`python -m app.pipeline.com_worker <动作> …`（有独立解释器）
- 桌面版单个 exe：没有独立解释器，由 desktop_main.py 接住同一条命令行：
  `ZhimaiCourseGraph.exe --zhimai-com-worker <动作> …`

动作：
- render   progid pptx outdir width height   逐页 Slide.Export 成 PNG
- convert  progid src dst                     .ppt 另存为 .pptx（24 = ppSaveAsOpenXMLPresentation）
"""
import os
import sys


def render(progid: str, pptx: str, outdir: str, width: int, height: int) -> None:
    """用指定 Office 的 COM 逐页导出 slide。失败抛异常（由 main 转成非零退出码）。"""
    import pythoncom
    import win32com.client

    os.makedirs(outdir, exist_ok=True)
    pythoncom.CoInitialize()
    app = pres = None
    try:
        app = win32com.client.DispatchEx(progid)  # 独立新实例，不复用可能残留的半死实例
        pres = app.Presentations.Open(pptx, True, False, False)  # ReadOnly / Untitled / 无窗口
        for i in range(1, pres.Slides.Count + 1):
            pres.Slides(i).Export(os.path.join(outdir, "slide_%02d.png" % i), "PNG", width, height)
    finally:
        for closer in ((lambda: pres.Close()) if pres is not None else (lambda: None),
                       (lambda: app.Quit()) if app is not None else (lambda: None)):
            try:
                closer()
            except Exception:
                pass
        pythoncom.CoUninitialize()


def convert(progid: str, src: str, dst: str) -> None:
    """用指定 Office 的 COM 把 .ppt 另存为 .pptx。"""
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    app = pres = None
    try:
        app = win32com.client.DispatchEx(progid)
        pres = app.Presentations.Open(src, True, False, False)
        pres.SaveAs(dst, 24)  # 24 = ppSaveAsOpenXMLPresentation
    finally:
        for closer in ((lambda: pres.Close()) if pres is not None else (lambda: None),
                       (lambda: app.Quit()) if app is not None else (lambda: None)):
            try:
                closer()
            except Exception:
                pass
        pythoncom.CoUninitialize()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("用法: com_worker.py render|convert <参数…>", file=sys.stderr)
        return 2
    action = args[0]
    try:
        if action == "render":
            render(args[1], args[2], args[3], int(args[4]), int(args[5]))
        elif action == "convert":
            convert(args[1], args[2], args[3])
        else:
            print(f"未知动作: {action}", file=sys.stderr)
            return 2
    except Exception as e:  # noqa: BLE001 给父进程留一句可读的原因（调试开关下会打印）
        print(f"COM worker failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
