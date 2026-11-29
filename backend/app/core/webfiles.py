"""桌面版的静态前端托管：Next 静态导出是「一页一文件」，需要补一层 .html 回退。

`next build`（ZHIMAI_TARGET=static）把每个页面导出成 `out/course/study.html`，而浏览器地址是
`/course/study?id=…`（课程 id 走查询参数，见 frontend/src/lib/routes.ts）。Starlette 的 StaticFiles
只认「精确文件」和「目录下的 index.html」，直接请求 `/course/study` 会落到 404。这里在 404 时补试
`<path>.html`，让刷新、粘贴链接、直接打开课程页都正常。

只对「没有扩展名」的路径补 .html，`/_next/static/…`、`/course/study.txt`、`/favicon.ico` 保持原样。
"""
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope


class HtmlStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code != 404 or scope["method"] not in ("GET", "HEAD"):
            return response
        # 目录形式（/course/study/）与无扩展名路径（/course/study）都试一下同名 .html
        name = path.rstrip("/").rsplit("/", 1)[-1]
        if not name or "." in name:
            return response
        retry = await super().get_response(f"{path.rstrip('/')}.html", scope)
        return retry if retry.status_code != 404 else response
