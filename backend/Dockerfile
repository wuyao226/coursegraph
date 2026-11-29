# 知脉 CourseGraph · 后端镜像（P6 · 6.2，PLAN §4.5 环境自包含）
#
#   docker build -t zhimai-backend backend/
#   （一般直接用仓库根目录的 docker compose up --build）
#
# 里面有什么：Python 3.11 + 应用依赖 + LibreOffice（无界面版）+ 中文字体 + 本地语音识别（faster-whisper）。
# 不在里面有什么：MinerU（很重，遇到扫描版教材再装，见 README「Docker 启动」）、Ollama（作为独立服务运行）。
# 模型权重不进镜像：whisper 模型首次转写时下载到数据卷 /app/.cache。

FROM python:3.11-slim-bookworm

# LibreOffice 是 .pptx → PDF → 逐页图 的兜底渲染引擎（Windows 上优先用 PowerPoint / WPS，容器里只有它）。
# 无界面版（-nogui）比完整版小很多。fonts-noto-cjk：没有中文字体，渲染出来的幻灯片全是方框。
# tini：转发停止信号并回收僵尸进程（soffice 子进程）。
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-impress-nogui \
        fonts-noto-cjk \
        fonts-dejavu-core \
        tini \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt requirements-asr.txt ./
RUN pip install -r requirements.txt -r requirements-asr.txt

COPY app/ app/
COPY scripts/ scripts/
COPY samples/ samples/
COPY tests/ tests/
COPY pytest.ini ./

# 非 root 运行。数据目录与模型缓存目录先建好并交给这个用户，挂上数据卷之后才写得进去。
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /app/data /app/.cache \
    && chown -R app:app /app
USER app

EXPOSE 8000

# LibreOffice 兜底渲染一个几十页的课件可能要几分钟，健康检查的宽限期给足；接口本身只探 /api/health
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
