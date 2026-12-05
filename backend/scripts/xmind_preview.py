"""把 .xmind 渲染成图片预览：本机没装 XMind 客户端时，用来亲眼检查导图的结构。

用法：
  cd backend && .venv/Scripts/python scripts/xmind_preview.py backend/out/e2e/<课程>/course.xmind
  cd backend && .venv/Scripts/python scripts/xmind_preview.py <文件.xmind> -o 某处/预览 [--open]

产物（默认写在 .xmind 旁边）：<名字>.preview.html（缩进大纲，图内嵌）和 <名字>.preview_p1.png、_p2.png…
（用无头的 Chrome / Edge 把 HTML 打印成 PDF，再逐页渲染成图）。--open 会用默认看图程序打开第一页。

说明：这是结构预览，不是 XMind 的放射版式——层次、标题长短、图挂在哪、标记与掌握度都能看，
「在 XMind 客户端里打开是否正常」仍要以真客户端为准。
"""
import argparse
import base64
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
)
MARKDOWN = {"task-done": "🟢", "task-half": "🟡", "task-oct": "🔴", "priority-1": "🏷", "star-red": "⭐"}

HTML = """<!doctype html><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ font-family: "Microsoft YaHei", "PingFang SC", sans-serif; font-size: 13px; color: #1f2937; margin: 18px; }}
  h1 {{ font-size: 17px; margin: 0 0 10px; }}
  .sheet {{ margin-bottom: 28px; }}
  ul {{ list-style: none; margin: 0; padding-left: 16px; border-left: 1px solid #cbd5e1; }}
  li {{ position: relative; padding: 2px 0 2px 14px; line-height: 1.45; }}
  li::before {{ content: ""; position: absolute; left: 0; top: 13px; width: 11px; border-top: 1px solid #cbd5e1; }}
  .root > .t {{ font-size: 16px; font-weight: 700; }}
  .label {{ font-weight: 700; color: #0f766e; }}
  .fig {{ color: #7c3aed; }}
  .img {{ display: block; margin: 3px 0 5px; max-width: 200px; max-height: 130px; border: 1px solid #d1d5db; border-radius: 4px; }}
  .tag {{ font-size: 11px; color: #b45309; margin-left: 6px; }}
  .note {{ font-size: 11px; color: #9ca3af; margin-left: 6px; }}
</style>
{body}"""


def find_browser() -> str | None:
    for cand in BROWSERS:
        if Path(cand).is_file():
            return cand
    for name in ("chrome", "msedge", "chromium", "google-chrome"):
        if p := shutil.which(name):
            return p
    return None


def _topic_html(t: dict, resources: dict[str, bytes], cls: str = "") -> str:
    title = html.escape(t.get("title") or "")
    marks = "".join(MARKDOWN.get(m.get("markerId", ""), "") for m in t.get("markers", []))
    labels = "".join(f'<span class="tag">{html.escape(x)}</span>' for x in t.get("labels", []))
    notes = ((t.get("notes") or {}).get("plain") or {}).get("content", "")
    note = f'<span class="note">{html.escape(notes)}</span>' if notes else ""
    kind = "label" if (t.get("children") or {}).get("attached") and not t.get("image") and len(title) <= 12 else ""
    if t.get("image"):
        kind = "fig"
    # 纯图子节点没有标题（图挂在它所解释的概念之下，和界面上一样显示「原图」）
    name = title or ("🖼 原图" if t.get("image") else "（无标题）")
    out = [f'<li class="{cls}"><span class="t {kind}">{marks}{name}</span>{labels}{note}']
    if (img := t.get("image")) and (src := str(img.get("src", "")).removeprefix("xap:")) in resources:
        mime = "image/png" if src.lower().endswith(".png") else "image/jpeg"
        b64 = base64.b64encode(resources[src]).decode()
        out.append(f'<img class="img" src="data:{mime};base64,{b64}" alt="{name}">')
    for c in (t.get("children") or {}).get("attached", []):
        out.append("<ul>" + _topic_html(c, resources) + "</ul>")
    out.append("</li>")
    return "".join(out)


def build_html(xmind: Path) -> str:
    with zipfile.ZipFile(xmind) as zf:
        sheets = json.loads(zf.read("content.json"))
        resources = {n: zf.read(n) for n in zf.namelist() if n.startswith("resources/")}   # 键带 resources/ 前缀，与 xap: 引用一致
    body = []
    for sheet in sheets:
        root = sheet["rootTopic"]
        items = (root.get("children") or {}).get("attached", [])
        body.append(
            f'<div class="sheet"><h1>{html.escape(sheet.get("title") or root.get("title") or xmind.stem)}</h1>'
            '<ul class="root">' + _topic_html(root, resources, "root") + "</ul></div>"
        )
    return HTML.format(title=html.escape(xmind.stem), body="".join(body))


def render(html_path: Path, out_prefix: Path) -> list[Path]:
    browser = find_browser()
    if browser is None:
        return []
    with tempfile.TemporaryDirectory(prefix="zhimai_preview_") as td:
        pdf = Path(td) / "preview.pdf"
        subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={td}",
             "--no-pdf-header-footer", f"--print-to-pdf={pdf}", html_path.resolve().as_uri()],
            capture_output=True, timeout=180, check=False,
        )
        if not pdf.exists():
            return []
        import fitz

        doc = fitz.open(str(pdf))
        pages = []
        for i, page in enumerate(doc, 1):
            out = out_prefix.with_name(f"{out_prefix.name}_p{i}.png")
            page.get_pixmap(matrix=fitz.Matrix(1.6, 1.6)).save(str(out))
            pages.append(out)
        doc.close()
    return pages


def main() -> int:
    ap = argparse.ArgumentParser(description=".xmind 结构预览：HTML 大纲 + 逐页图片")
    ap.add_argument("xmind", help=".xmind 文件")
    ap.add_argument("-o", "--out", default="", help="输出前缀（默认：<文件名>.preview，放在 .xmind 旁边）")
    ap.add_argument("--open", action="store_true", help="渲染完后用默认看图程序打开第一页")
    args = ap.parse_args()

    xmind = Path(args.xmind)
    if not xmind.is_absolute():
        xmind = ROOT / xmind
    if not xmind.is_file():
        print(f"找不到文件：{xmind}")
        return 1
    prefix = Path(args.out) if args.out else xmind.with_name(xmind.stem + ".preview")
    if not prefix.is_absolute():
        prefix = ROOT / prefix
    prefix.parent.mkdir(parents=True, exist_ok=True)
    html_path = prefix.with_suffix(".html")
    html_path.write_text(build_html(xmind), encoding="utf-8")
    print(f"结构预览：{html_path}")
    pages = render(html_path, prefix)
    if not pages:
        print("没找到无头浏览器（Chrome / Edge），只生成了 HTML；用浏览器打开它即可查看")
        return 0
    for p in pages:
        print(f"  {p}")
    if args.open and pages:
        if sys.platform == "win32":
            os.startfile(str(pages[0]))  # noqa: S606
        else:
            subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(pages[0])], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
