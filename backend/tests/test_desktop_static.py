"""桌面版静态托管的回退规则：`/course/study` → `course/study.html`。

Next 静态导出是「一页一文件」（out/course/study.html），地址却是 `/course/study?id=…`
（课程 id 走查询参数）。Starlette 的 StaticFiles 只认精确文件和目录下的 index.html，
不补这一层的话，刷新/粘贴链接/直接打开课程页都会 404——桌面版（exe）只有这个后端在托管界面。
"""
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from app.core.webfiles import HtmlStaticFiles


def _client(tmp_path) -> TestClient:
    (tmp_path / "index.html").write_text("<h1>home</h1>", encoding="utf-8")
    (tmp_path / "course").mkdir()
    (tmp_path / "course" / "study.html").write_text("<h1>study</h1>", encoding="utf-8")
    (tmp_path / "course" / "study.txt").write_text("rsc payload", encoding="utf-8")
    (tmp_path / "404.html").write_text("<h1>missing</h1>", encoding="utf-8")
    app = Starlette(routes=[Mount("/", app=HtmlStaticFiles(directory=str(tmp_path), html=True))])
    return TestClient(app)


def test_page_without_extension_serves_sibling_html(tmp_path):
    client = _client(tmp_path)
    r = client.get("/course/study?id=abc")   # 浏览器地址：不带 .html
    assert r.status_code == 200 and "study" in r.text


def test_trailing_slash_also_resolves(tmp_path):
    client = _client(tmp_path)
    assert client.get("/course/study/").status_code == 200


def test_existing_files_are_not_rewritten(tmp_path):
    client = _client(tmp_path)
    assert client.get("/").status_code == 200                      # 精确文件
    assert client.get("/course/study.txt").text == "rsc payload"  # 扩展名不补 .html
    assert client.get("/course/nope.txt").status_code == 404       # 不把 .txt 请求换成 .html


def test_unknown_page_still_404(tmp_path):
    client = _client(tmp_path)
    r = client.get("/course/nope")
    assert r.status_code == 404
    assert "missing" in r.text   # Next 导出的 404.html
