"""知脉 CourseGraph · FastAPI 入口。"""
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import courses, export_api, ingest, insights, review, settings_api, study
from app.core.config import settings as env_settings
from app.core.database import init_db
from app.core.webfiles import HtmlStaticFiles
from app.services.bundles import import_sample_bundles

app = FastAPI(title="知脉 CourseGraph", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(courses.router)
app.include_router(ingest.router)
app.include_router(study.router)
app.include_router(export_api.router)
app.include_router(settings_api.router)
app.include_router(review.router)
app.include_router(insights.router)


@app.get("/api/health")
def health():
    return {"ok": True, "service": "zhimai-coursegraph", "version": "0.1.0"}


# 桌面版（单个 exe）：前端是静态导出的文件（ZHIMAI_WEB_DIR），由这里直接托管，运行时不需要 Node。
# 必须挂在所有 API 路由（含上面的 /api/health）之后——Starlette 按注册顺序匹配，这个挂载接住其余的全部
# 路径（页面、/_next/static 静态资源、客户端切换页面用的 .txt）。
# HtmlStaticFiles：静态导出的页面是 `course/study.html`，地址是 `/course/study`，需要补 .html 回退。
_web_dir = Path(env_settings.web_dir) if env_settings.web_dir else None
if _web_dir is not None and _web_dir.is_dir():
    app.mount("/", HtmlStaticFiles(directory=str(_web_dir), html=True), name="web")


@app.on_event("startup")
def startup() -> None:
    init_db()
    import_sample_bundles()  # 样板课：空库启动也能秒级看到、直接可学（PLAN §九）
