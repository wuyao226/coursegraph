"""S7 设置中心 API（P3 完整版）：API 端点/模型 + 三档路由 + 本地模型探测 + 敏感配置。"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.core.database import get_db
from app.models.entities import AppSettings
from app.services import local_vlm
from app.services.llm import load_llm_config, test_connectivity
from app.services.mastery import get_decay_days

router = APIRouter(prefix="/api/settings", tags=["settings"])

ROUTING_MODES = ("cloud_first", "hybrid", "local_only")


class SettingsBody(BaseModel):
    base_url: str = ""
    api_key: str = ""
    model_strong: str = ""
    model_flash: str = ""
    model_vision: str = ""
    routing_mode: str = ""
    local_vlm_url: str = ""
    local_vlm_model: str = ""
    local_text_model: str = ""
    deidentify: bool = True
    decay_days: int | None = None   # None = 不修改；0 = 关闭；>0 = 天数


def _row(db: Session) -> AppSettings:
    row = db.get(AppSettings, 1)
    if not row:
        row = AppSettings(id=1)
        db.add(row)
        db.flush()  # 立刻可见，避免后续按主键再查时重复建行
    return row


@router.get("")
def get_settings(db: Session = Depends(get_db)):
    row = db.get(AppSettings, 1)
    effective = load_llm_config(db)
    routing = local_vlm._local_cfg(db)
    return {
        "base_url": row.base_url if row else "",
        "api_key_set": bool(effective["api_key"]),
        "model_strong": row.model_strong if row else "",
        "model_flash": row.model_flash if row else "",
        "model_vision": row.model_vision if row else "",
        "routing_mode": routing["routing_mode"],
        "local_vlm_url": row.local_vlm_url if row else "",
        "local_vlm_model": row.local_vlm_model if row else "",
        "local_text_model": row.local_text_model if row else "",
        "deidentify": (row.deidentify if row and row.deidentify is not None else True),
        "decay_days": get_decay_days(db),
        "effective": {
            "base_url": effective["base_url"],
            "model_strong": effective["strong"],
            "model_flash": effective["flash"],
            "model_vision": effective["vision"],
            "local_vlm_url": routing["ollama_url"],
            "local_vlm_model": routing["vision_model"],
            "local_text_model": routing["text_model"],
        },
    }


@router.put("")
def put_settings(body: SettingsBody, db: Session = Depends(get_db)):
    row = _row(db)
    row.base_url = body.base_url.strip()
    row.model_strong = body.model_strong.strip()
    row.model_flash = body.model_flash.strip()
    row.model_vision = body.model_vision.strip()
    if body.routing_mode in ROUTING_MODES:
        row.routing_mode = body.routing_mode
    row.local_vlm_url = body.local_vlm_url.strip()
    row.local_vlm_model = body.local_vlm_model.strip()
    row.local_text_model = body.local_text_model.strip()
    row.deidentify = body.deidentify
    from app.services.mastery import set_decay_days

    if body.decay_days is not None:
        set_decay_days(db, body.decay_days)
    # 这里必须 flush 而不是 refresh：会话关了 autoflush，refresh 会从库里重读，
    # 把上面还没写入的改动全部冲掉（请求不带 decay_days 时就没有 set_decay_days 的提交来兜底）。
    db.flush()
    if body.api_key and body.api_key != "********":
        row.api_key = body.api_key.strip()
    db.commit()
    return get_settings(db)


@router.get("/routing-status")
def routing_status(db: Session = Depends(get_db)):
    """降级提示条的数据源：当前档位 + 最近的「云端不可达 → 本地」次数 + 云端熔断状态。"""
    from app.services.llm import cloud_status, fallback_status

    return {
        "routing_mode": local_vlm.get_routing_mode(db),
        "fallback": fallback_status(),
        "cloud": cloud_status(),
    }


@router.post("/test")
async def test_settings(db: Session = Depends(get_db)):
    cloud = await test_connectivity(db)
    local = await local_vlm.probe(db)
    if local["available"]:  # 端口通不代表模型已拉取：做一次最小往返，顺带暖机
        ok, note = await local_vlm.test_text(db)
        local_message = (
            f"Ollama 在线（模型：{'、'.join(local['models'][:6]) or '无'}）；{note}" if ok
            else f"Ollama 在线，但本地文本模型不可用：{note}"
        )
    else:
        local_message = f"Ollama 未运行（{env_settings.ollama_url}）：敏感兜底将退至纯文本降级"
    return {"cloud": cloud, "local": {"ok": local["available"], "message": local_message}}
