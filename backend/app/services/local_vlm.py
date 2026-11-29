"""本地 VLM / 本地文本模型适配（P3/P6，PLAN §4.6 / §4.4 L3）。

经 Ollama HTTP API（默认 http://127.0.0.1:11434）调用本地开源模型：
- 图像理解：qwen2.5vl / minicpm-v（敏感医学影像不出本机，开源模型几乎无拒绝）
- 文本推理：纯本地档的全部文本角色，以及混合档云端不可达时的回退（接线在 services/llm.py）
未运行 Ollama 时探测返回不可用，调用方按五层路由降级——绝不阻塞流水线。

上下文必须显式设置：Ollama 默认只给几千 token，超出部分会悄悄截断，
模型就看不到教材证据的后半段，溯源自然全错。这里按输入长度估算 num_ctx
（上限取模型自身的 context_length），真放不下时明确报错而不是静默截断。
"""
import asyncio
import base64
import json
import time
from pathlib import Path
from typing import Type, TypeVar

import httpx
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.services.llm import ROLES, LLMError, extract_json, new_client, record_usage

T = TypeVar("T", bound=BaseModel)

LOCAL_TIMEOUT = 600.0          # 秒：本地模型可能部分跑在 CPU 上，给足时间
MIN_CTX = 4096                 # 再短的输入也给这么多上下文
MAX_CTX = 32768                # 8G 显存的稳妥上限：再大的 KV 缓存会挤爆显存、退到 CPU 上变慢
DEFAULT_OUTPUT = 4096          # 调用方未指定输出上限时的 num_predict
DEFAULT_MODEL_CTX = 32768      # 查不到模型上下文上限时的保守值
IMAGE_TOKENS = 2100            # 一页 1440×1080 的 slide 渲染图约 2000 个视觉 token
KEEP_ALIVE = "5m"              # 模型在显存里停留的时间；换模型时 Ollama 自动腾位置


def _local_cfg(db: Session) -> dict:
    """合并 DB 设置与 env 默认：{ollama_url, vision_model, text_model, routing_mode}。"""
    from app.core.config import settings as env_settings
    from app.models.entities import AppSettings

    cfg = {
        "ollama_url": env_settings.ollama_url,
        "vision_model": env_settings.local_vlm_model,
        "text_model": env_settings.local_text_model,
        "routing_mode": "hybrid",
    }
    row = db.get(AppSettings, 1) if db is not None else None
    if row:
        for field, key in (
            ("routing_mode", "routing_mode"),
            ("local_vlm_url", "ollama_url"),
            ("local_vlm_model", "vision_model"),
            ("local_text_model", "text_model"),
        ):
            v = getattr(row, field, "") or ""
            if v:
                cfg[key] = v
    return cfg


def text_model(db: Session | None) -> str:
    return _local_cfg(db)["text_model"]


async def probe(db: Session) -> dict:
    """探测 Ollama 可用性与已装模型。"""
    cfg = _local_cfg(db)
    try:
        async with new_client(timeout=5) as client:
            r = await client.get(f"{cfg['ollama_url'].rstrip('/')}/api/tags")
        if r.status_code != 200:
            return {"available": False, "models": []}
        models = [m.get("name", "") for m in r.json().get("models", [])]
        return {"available": True, "models": models}
    except Exception:  # noqa: BLE001 未启动 Ollama
        return {"available": False, "models": []}


def get_routing_mode(db: Session) -> str:
    """三档路由（cloud_first | hybrid | local_only）。敏感兜底不受此开关影响。"""
    return _local_cfg(db)["routing_mode"]


# ---------- 上下文预算 ----------

_ctx_cache: dict[tuple[str, str], int] = {}


async def _context_length(cfg: dict, model: str) -> int:
    """模型自身的上下文上限（/api/show 里的 *.context_length）；查不到按 DEFAULT_MODEL_CTX。进程内缓存。"""
    key = (cfg["ollama_url"], model)
    if key in _ctx_cache:
        return _ctx_cache[key]
    length = DEFAULT_MODEL_CTX
    try:
        async with new_client(timeout=15) as client:
            r = await client.post(f"{cfg['ollama_url'].rstrip('/')}/api/show", json={"model": model})
        if r.status_code == 200:
            info = r.json().get("model_info") or {}
            lengths = [int(v) for k, v in info.items() if k.endswith(".context_length")]
            if lengths:
                length = lengths[0]
    except Exception:  # noqa: BLE001 查不到就用保守值
        pass
    _ctx_cache[key] = min(length, MAX_CTX)
    return _ctx_cache[key]


def estimate_tokens(text: str) -> int:
    """保守估算（宁可高估，让上下文留足）：CJK 约 1 token/字，其余约 0.35 token/字符。"""
    cjk = sum(1 for ch in text if "\u2e80" <= ch <= "\u9fff" or "\uff00" <= ch <= "\uffef")
    return int(cjk + (len(text) - cjk) * 0.35) + 1


def fit_context(prompt_tokens: int, output_tokens: int, model_ctx: int) -> tuple[int, int]:
    """→ (num_ctx, num_predict)。先按需给上下文；不够时压输出保输入；输入本身放不下则报错，绝不静默截断。"""
    need = prompt_tokens + output_tokens + 256
    if need <= model_ctx:
        return _round_up(max(need, MIN_CTX)), output_tokens
    if prompt_tokens + 1024 + 256 <= model_ctx:
        return min(model_ctx, _round_up(model_ctx)), model_ctx - 256 - prompt_tokens
    raise LLMError(
        f"本地模型上下文不足：本次输入约 {prompt_tokens} tokens，超出模型上限 {model_ctx}。"
        "请换上下文更大的本地模型，或把路由档位改为云端优先"
    )


def _round_up(n: int, step: int = 512) -> int:
    return ((n + step - 1) // step) * step


# ---------- Ollama 调用 ----------

def _loads(text: str):
    return json.loads(text) if text.strip().startswith(("{", "[")) else extract_json(text)


async def _post_chat(cfg: dict, payload: dict) -> dict:
    """POST /api/chat。模型正在加载进显存时 Ollama 返回 503，稍等重试；其余错误如实报出。"""
    url = f"{cfg['ollama_url'].rstrip('/')}/api/chat"
    for attempt in range(3):
        try:
            async with new_client(timeout=LOCAL_TIMEOUT) as client:
                r = await client.post(url, json=payload)
        except httpx.TimeoutException as e:
            raise LLMError(
                f"本地模型响应超时（>{LOCAL_TIMEOUT:.0f}s）：模型过大或显存不足，可换更小的模型"
            ) from e
        except httpx.TransportError as e:
            raise LLMError(
                f"本地模型不可用：Ollama 未运行或地址不通（{cfg['ollama_url']}）。"
                "请启动 Ollama 并拉取模型，或在设置里改路由档位"
            ) from e
        if r.status_code == 200:
            return r.json()
        try:
            detail = str(r.json().get("error") or r.text)[:200]
        except ValueError:
            detail = r.text[:200]
        if "not found" in detail:
            detail += f"（尚未拉取：ollama pull {payload['model']}）"
        if r.status_code in (502, 503) and attempt < 2:
            await asyncio.sleep(5 * (attempt + 1))
            continue
        raise LLMError(f"本地模型调用失败 HTTP {r.status_code}: {detail}")
    raise LLMError("本地模型调用失败：Ollama 持续繁忙（503），模型可能加载不进显存")


async def _ollama_chat(
    db: Session | None,
    model: str,
    system: str,
    prompt: str,
    schema: Type[T],
    *,
    images: list[Path] | None = None,
    temperature: float = 0.1,
    max_tokens: int | None = None,
) -> T:
    cfg = _local_cfg(db)
    imgs = list(images or [])
    # Ollama 原生 /api/chat 的图片协议：content 必须是字符串，图片放进消息的 images 字段（纯 base64，无
    # data: 前缀）。照 OpenAI 那样发 [{type:text},{type:image_url}] 数组会被直接拒：
    # HTTP 400 "json: cannot unmarshal array into Go struct field .ChatRequest.messages.content"（真机实测）。
    # 单测里 _post_chat 是 mock 的，这个格式错一直没暴露——本地视觉能力曾经实际上从没跑通过。
    user: dict = {"role": "user", "content": prompt}
    if imgs:
        user["images"] = [base64.b64encode(Path(img).read_bytes()).decode() for img in imgs]
    messages: list[dict] = [{"role": "system", "content": system}, user]
    prompt_tokens = estimate_tokens(system + prompt) + len(imgs) * IMAGE_TOKENS
    num_ctx, num_predict = fit_context(
        prompt_tokens, max_tokens or DEFAULT_OUTPUT, await _context_length(cfg, model)
    )
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "format": "json",  # Ollama 原生强制 JSON 输出
        "keep_alive": KEEP_ALIVE,
        "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": num_predict},
    }
    last_err: Exception | None = None
    for attempt in range(2):
        data = await _post_chat(cfg, payload)
        record_usage(data, local=True)
        text = (data.get("message") or {}).get("content", "")
        try:
            return schema.model_validate(_loads(text))
        except Exception as e:  # noqa: BLE001 带错误信息回炉一轮
            last_err = e
            if attempt:
                break
            payload["messages"] = [
                messages[0], user,
                {"role": "assistant", "content": text[:4000] or "（空输出）"},
                {"role": "user", "content": (
                    f"你上一轮输出无法解析为要求的 JSON（错误：{str(e)[:400]}）。"
                    "请严格只输出符合约定的 JSON 对象，不要任何解释文字。"
                )},
            ]
    raise LLMError(f"本地模型「{model}」输出解析失败：{str(last_err)[:200]}")


async def chat_vision_local(
    db: Session, system: str, prompt: str, image: Path, schema: Type[T]
) -> T:
    """本地 VLM 图像理解（敏感兜底 / 混合档图像路由）。"""
    return await _ollama_chat(db, _local_cfg(db)["vision_model"], system, prompt, schema, images=[image])


async def chat_text_local(
    db: Session | None, system: str, prompt: str, schema: Type[T],
    *, role: str = "", max_tokens: int | None = None,
) -> T:
    """本地文本模型的文本推理（纯本地档的全部文本角色 / 混合档云端不可达时的回退）。"""
    temperature = ROLES[role][1] if role in ROLES else 0.2
    return await _ollama_chat(
        db, _local_cfg(db)["text_model"], system, prompt, schema, temperature=temperature, max_tokens=max_tokens
    )


class _Ping(BaseModel):
    ok: bool = False


class _Desc(BaseModel):
    desc: str = ""


async def test_text(db: Session | None) -> tuple[bool, str]:
    """本地文本模型最小往返（S7 测试连通 / 演示前自检）：确认模型真的能加载并作答，顺带暖机。"""
    model = text_model(db)
    try:
        t0 = time.monotonic()
        await _ollama_chat(
            db, model, "你是连通性测试助手。", '只输出 JSON：{"ok": true}', _Ping, temperature=0, max_tokens=16
        )
    except LLMError as e:
        return False, str(e)
    return True, f"本地文本模型「{model}」可用（{time.monotonic() - t0:.1f}s，含加载）"


async def test_vision(db: Session | None, sample_png: Path) -> tuple[bool, str]:
    """本地 VLM 最小往返：看一张纯色小图。确认视觉模型能加载并作答，顺带暖机。"""
    model = _local_cfg(db)["vision_model"]
    try:
        t0 = time.monotonic()
        await _ollama_chat(
            db, model, "你是连通性测试助手。", "用一句话描述这张图。只输出 JSON：{\"desc\": \"...\"}",
            _Desc, images=[sample_png], temperature=0, max_tokens=48,
        )
    except LLMError as e:
        return False, str(e)
    return True, f"本地视觉模型「{model}」可用（{time.monotonic() - t0:.1f}s，含加载）"
