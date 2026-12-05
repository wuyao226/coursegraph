"""全局配置：env 优先，数据库 AppSettings 表可覆盖（S7 设置中心写入）。

程序文件和用户数据的位置：
- 程序文件（依赖、前端、样板课包）：开发时是源码目录 backend/；打包成单个 exe 后是 PyInstaller 每次启动
  才解压出来的临时目录（sys._MEIPASS）。它只读、退出即删，任何要留下的东西都不能写在这里。
- 用户数据（数据库与课程文件、模型缓存）有两种布局：
  · 开发 / Docker（默认）：源码目录下的 backend/data、backend/.cache；
  · 桌面版（环境变量 ZHIMAI_HOME，由启动器 desktop_main.py 在导入本模块之前设置）：<ZHIMAI_HOME>/data、<ZHIMAI_HOME>/cache。
"""
import os
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
# 打包成单个 exe 之后 __file__ 落在解压目录里（…/_MEIxxxx/app/core/config.pyc），BACKEND_DIR 就是解压目录本身；
# 样板课包（samples/bundles）按同样的相对路径打在包里，所以 bundles.BUNDLES_DIR 不用区分两种形态。


def _user_home() -> Path | None:
    """桌面版的用户数据目录（环境变量 ZHIMAI_HOME）；没设就是开发布局。"""
    value = os.environ.get("ZHIMAI_HOME", "").strip()
    return Path(value).expanduser().resolve() if value else None


HOME_DIR = _user_home()
DATA_DIR = HOME_DIR / "data" if HOME_DIR else BACKEND_DIR / "data"
CACHE_DIR = HOME_DIR / "cache" if HOME_DIR else BACKEND_DIR / ".cache"


class Settings(BaseSettings):
    # 模型 API（OpenAI 兼容协议，默认智谱 GLM）
    zhipu_base_url: str = "https://open.bigmodel.cn/api/paas/v4"
    zhipu_api_key: str = ""
    model_strong: str = "glm-4.6"
    model_flash: str = "glm-4.5-flash"
    model_vision: str = "glm-4.5v"   # 逐页 VLM（P2 视觉轨）

    # 兼容任意 OpenAI 兼容端点；OPENAI_MODEL_VISION=none 表示该端点无视觉模型
    use_custom_openai: bool = False
    openai_base_url: str = ""
    openai_api_key: str = ""
    openai_model_strong: str = ""
    openai_model_flash: str = ""
    openai_model_vision: str = ""

    # 结构化输出与调用策略
    llm_json_mode: str = "auto"          # auto: 优先 response_format=json_object，端点拒绝则自动回退
    llm_timeout: float = 300.0
    llm_max_tokens_cap: int = 0          # >0 时把 max_tokens 截到该上限（端点有更小上限时配置）
    llm_omit_max_tokens_match: str = "reasoner"  # 模型名含该子串时不传 max_tokens（推理模型的思考 token 计入上限）
    # 思考型端点（GLM-5 等）的「思考 tokens」也计入 completion 上限：长提示词下思考会把预算吃光、
    # 正文只剩几个字符（finish_reason=length），结构化 JSON 直接解析失败。auto = 智谱端点关闭思考，
    # 其它端点不动；on/off 可强制。端点不认识该参数时自动退回（见 services/llm.py 的 _THINKING_BAD）。
    llm_disable_thinking: str = "auto"
    strong_supports_vision: bool = False         # 强模型能看图时，语义审计用强模型审原始 slide 图
    textbook_ocr_max_pages: int = 60              # 扫描版教材走云端视觉转录的页数上限（0 = 不限制；MinerU 缺席时兜底）

    # 导图层次感闸门（app/quality/hierarchy.py）：一节明显比手做导图浅时，带着指标再合成一次。
    # 0 = 只在进度里报告、不回炉（省调用）。
    hierarchy_repair_rounds: int = 1
    # 裁图核验（app/pipeline/figure_review.py）：按 VLM 给的坐标框裁完，让视觉模型回看一眼
    # （完整 / 不带标题栏页脚 / 清晰），不过关的重裁一次，仍不过关的不进导图。关掉 = 裁了就用。
    figure_review: bool = True

    database_url: str = f"sqlite:///{(DATA_DIR / 'zhimai.db').as_posix()}"
    backend_port: int = 8000

    # 本地模型（P3：Ollama，敏感兜底与三档路由）
    ollama_url: str = "http://127.0.0.1:11434"
    local_vlm_model: str = "qwen2.5vl:7b"
    local_text_model: str = "qwen2.5:7b"

    # 伴学（P5）：遗忘衰减，绿节点超过 N 天未复习降黄；0=关闭
    decay_days: int = 7

    # 静态前端的目录（桌面版 exe，环境变量 ZHIMAI_WEB_DIR）：非空且存在时，后端在 / 下直接托管界面；
    # 留空就是纯 API 服务（dev / Docker 版由 Next 服务代理 /api）。
    # pydantic-settings 默认按字段名找环境变量（WEB_DIR）；这里显式收 ZHIMAI_WEB_DIR，避免和别的程序的
    # WEB_DIR 撞名（桌面启动器设置的就是这个）。
    web_dir: str = Field("", validation_alias=AliasChoices("ZHIMAI_WEB_DIR", "WEB_DIR"))

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"), extra="ignore"
    )


settings = Settings()

DATA_DIR.mkdir(parents=True, exist_ok=True)
