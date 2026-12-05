"""模型适配层：OpenAI 兼容 chat/completions，默认智谱 GLM，可切任意兼容端点。

配置优先级：DB AppSettings（S7 设置中心）> .env > 默认智谱。
角色映射（PLAN §4.6 简化版）：强模型 = 对齐/审计/判分/考点加权；flash = 合成/目录/录音对齐。
结构化输出策略（实测优化）：优先用 response_format=json_object 强制 JSON；
端点不支持（HTTP 400 且报 response_format）时本次进程内自动回退为纯提示词约束。

路由档位（PLAN §4.6 三档开关）——文本推理在这里真正生效：
- cloud_first：只走云端（原行为）；
- local_only：文本推理全部走本地文本模型（Ollama），不碰云端；
- hybrid：云端优先；云端不可达时回退本地文本模型，并记一次降级事件
  （界面提示条 + 建库日志），同时打开熔断：之后一段时间内的调用直接走本地，不再逐次等云端超时。
只对「不可达类」失败回退（拒绝连接 / DNS / 连接超时 / 未配密钥 / 鉴权·限流 / 5xx / 响应超时）；
请求本身有问题（HTTP 400：内容拒绝、参数不支持；输出解析失败）不回退——
换本地小模型同样答不好，还会掩盖真实原因。
"""
import asyncio
import json
import re
import time
from collections import deque
from pathlib import Path
from typing import Type, TypeVar

import httpx
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.models.entities import AppSettings

T = TypeVar("T", bound=BaseModel)

# 角色 → (模型档位, temperature)
ROLES: dict[str, tuple[str, float]] = {
    "toc_extract": ("flash", 0.1),     # 教材目录提取（无书签兜底）
    "coarse_align": ("strong", 0.2),   # 粗对齐：判断质量攸关
    "outline_group": ("flash", 0.0),   # 章以下的「节 → 主题」结构骨架（只排标题层级，不写内容；要稳定）
    "section_synth": ("flash", 0.3),   # 按节合成
    "audit": ("strong", 0.1),          # 语义审计（P1）：强模型，不用另一个 flash（错误相关）
    "slide_extract": ("flash", 0.1),   # 逐页 VLM 提取（P2，走 chat_vision 的 vision 模型）
    "figure_check": ("flash", 0.0),    # 裁图核验（pipeline/figure_review.py）：看裁图是否完整干净，要稳定不要发挥
    "audio_align": ("flash", 0.2),     # 课堂录音语义对齐（P4）
    "exam_extract": ("strong", 0.2),   # 期末重点/真题 → 目标考点清单（P4）
    "exam_match": ("strong", 0.2),     # 考点清单 × 知识树匹配（P4）
    "feynman_tutor": ("strong", 0.5),  # 费曼出题/追问
    "quiz_judge": ("strong", 0.1),     # 费曼判分
}

_JSON_BLOCK = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
_RETRY_STATUS = {429, 500, 502, 503, 504, 529}
_JSON_MODE_BAD: set[str] = set()  # 拒绝 response_format 的端点（进程内记忆）
_THINKING_BAD: set[str] = set()   # 不认识 thinking 参数的端点（进程内记忆）
_NO_VISION = {"", "none", "off", "-"}

CONNECT_TIMEOUT = 10.0          # 建连超时单独设短：端点不通时不必等满 llm_timeout（断网兜底要快）
_BACKOFF = (2, 4, 6)            # 重试间隔（秒）；测试可置零
FALLBACK_STATUS = {401, 403, 404, 408, 429}   # 这些 HTTP 状态说明「云端此刻用不了」
CLOUD_BREAK_SECONDS = 90        # hybrid：云端不可达后，这段时间内的调用直接走本地
CLOUD_BREAK_MAX_SECONDS = 600   # 持续不可达时熔断窗口指数加长的上限
FALLBACK_RECENT_SECONDS = 600   # 降级提示条：这段时间内发生过回退就一直显示

_SSL_CONTEXT: dict = {"ctx": None, "ready": False}


def new_client(**kwargs) -> httpx.AsyncClient:
    """新建 httpx 客户端，SSL 上下文按进程只建一次。

    httpx 默认每新建一个客户端都重新加载系统证书库——Windows 上实测每次约 2.5 秒。
    建库有十几次模型调用，失败重试时还会连续新建，这笔开销足以让一次建库里多出几十秒空等。
    客户端仍按次新建（不跨事件循环共享），只是把证书上下文复用起来。
    """
    if not _SSL_CONTEXT["ready"]:
        try:
            _SSL_CONTEXT["ctx"] = httpx.create_ssl_context()
        except Exception:  # noqa: BLE001 构造失败就退回 httpx 的默认行为
            _SSL_CONTEXT["ctx"] = None
        _SSL_CONTEXT["ready"] = True
    if _SSL_CONTEXT["ctx"] is not None:
        kwargs.setdefault("verify", _SSL_CONTEXT["ctx"])
    return httpx.AsyncClient(**kwargs)


class LLMError(RuntimeError):
    pass


class LLMUnreachable(LLMError):
    """云端端点不可达：拒绝连接 / DNS 失败 / 连接超时 / 重试耗尽。断网兜底的触发条件，并触发熔断。"""


class LLMNotConfigured(LLMError):
    """云端没配好（缺 API key / 缺模型名）：hybrid 档视同云端不可用。"""


class LLMTimeout(LLMError):
    """连上了但响应太慢：hybrid 档本次改走本地，但不算云端不可达（不熔断）。"""


class LLMHTTPError(LLMError):
    """带 HTTP 状态码与响应体的模型调用错误（供敏感路由区分「配置/基础设施」与「内容拒绝」）。"""

    def __init__(self, message: str, status: int = 0, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


# ---------- 路由档位：熔断与降级记录（进程内状态） ----------

_clock = time.monotonic
_wall = time.time
_BREAKER = {"open_until": 0.0, "fails": 0}
_FALLBACKS: deque[dict] = deque(maxlen=100)
_fallback_seq = 0


def reset_routing_state() -> None:
    """清空熔断与降级记录（测试用例之间隔离全局状态）。"""
    _BREAKER.update(open_until=0.0, fails=0)
    _FALLBACKS.clear()
    global _fallback_seq
    _fallback_seq = 0


def routing_mode(db: Session | None) -> str:
    """当前路由档位（cloud_first | hybrid | local_only）。local_vlm 反向依赖本模块，这里延迟导入。"""
    from app.services import local_vlm

    return local_vlm.get_routing_mode(db)


def should_fallback(err: Exception) -> bool:
    """hybrid 档：这次失败要不要改走本地文本模型。"""
    if isinstance(err, (LLMUnreachable, LLMNotConfigured, LLMTimeout)):
        return True
    if isinstance(err, LLMHTTPError):
        return err.status >= 500 or err.status in FALLBACK_STATUS
    return False  # 请求本身有问题（400 内容拒绝/参数不支持）或输出解析失败：换了本地也答不好


def should_trip(err: Exception) -> bool:
    """这次失败是否说明「云端此刻不可达」→ 打开熔断。响应太慢、没配密钥不算。"""
    if isinstance(err, LLMUnreachable):
        return True
    return isinstance(err, LLMHTTPError) and (err.status >= 500 or err.status == 429)


def cloud_breaker_open() -> bool:
    return _clock() < _BREAKER["open_until"]


def _trip_breaker() -> None:
    _BREAKER["fails"] += 1
    _BREAKER["open_until"] = _clock() + min(
        CLOUD_BREAK_SECONDS * 2 ** (_BREAKER["fails"] - 1), CLOUD_BREAK_MAX_SECONDS
    )


def _cloud_recovered() -> None:
    _BREAKER.update(open_until=0.0, fails=0)


def cloud_status() -> dict:
    """云端可达性快照（S7 / 演示前自检用）。"""
    left = _BREAKER["open_until"] - _clock()
    return {"break_open": left > 0, "break_seconds_left": max(0, int(left)),
            "consecutive_failures": _BREAKER["fails"]}


def record_fallback(role: str, reason: str, model: str = "") -> None:
    """记一次「云端不可用、改走本地」（界面提示条与建库日志的数据源）。"""
    global _fallback_seq
    _fallback_seq += 1
    _FALLBACKS.append({"seq": _fallback_seq, "at": _wall(), "role": role,
                       "reason": reason[:300], "model": model})


def fallback_cursor() -> int:
    return _fallback_seq


def fallbacks_after(seq: int) -> list[dict]:
    return [e for e in _FALLBACKS if e["seq"] > seq]


def fallback_status() -> dict:
    """最近 FALLBACK_RECENT_SECONDS 内的回退次数与最后一次详情。"""
    recent = [e for e in _FALLBACKS if _wall() - e["at"] <= FALLBACK_RECENT_SECONDS]
    return {"recent": len(recent), "last": dict(recent[-1]) if recent else None}


# ---------- 用量（实测报告要写「建库耗时与 token 估算」） ----------

_USAGE = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "via_local": 0}


def record_usage(data: dict, local: bool = False) -> None:
    """累计一次模型调用的 token 用量（端点没返回 usage 时只计次数）。"""
    usage = data.get("usage") or {}
    details = (usage.get("completion_tokens_details") or {}) if isinstance(usage, dict) else {}
    _USAGE["calls"] += 1
    _USAGE["via_local"] += int(local)
    _USAGE["prompt_tokens"] += int(usage.get("prompt_tokens") or data.get("prompt_eval_count") or 0)
    _USAGE["completion_tokens"] += int(usage.get("completion_tokens") or data.get("eval_count") or 0)
    _USAGE["reasoning_tokens"] += int(details.get("reasoning_tokens") or 0)


def usage_snapshot() -> dict:
    return dict(_USAGE)


def reset_usage() -> None:
    for key in _USAGE:
        _USAGE[key] = 0


def _note_cloud_failure(mode: str, err: LLMError) -> None:
    if mode == "hybrid" and should_trip(err):
        _trip_breaker()


def load_llm_config(db: Session | None) -> dict:
    """合并 DB 设置与 env，返回 {base_url, api_key, strong, flash, vision}。vision 为空串=无云端视觉模型。"""
    cfg = {
        "base_url": env_settings.zhipu_base_url,
        "api_key": env_settings.zhipu_api_key,
        "strong": env_settings.model_strong,
        "flash": env_settings.model_flash,
        "vision": env_settings.model_vision.strip(),
    }
    if env_settings.use_custom_openai:
        cfg.update(
            base_url=env_settings.openai_base_url or cfg["base_url"],
            api_key=env_settings.openai_api_key or cfg["api_key"],
            strong=env_settings.openai_model_strong or cfg["strong"],
            flash=env_settings.openai_model_flash or cfg["flash"],
        )
        custom_vision = env_settings.openai_model_vision.strip()
        if custom_vision.lower() in _NO_VISION:
            cfg["vision"] = ""
        elif custom_vision:
            cfg["vision"] = custom_vision
    row = db.get(AppSettings, 1) if db is not None else None
    if row:
        if row.base_url:
            cfg["base_url"] = row.base_url
        if row.api_key:
            cfg["api_key"] = row.api_key
        if row.model_strong:
            cfg["strong"] = row.model_strong
        if row.model_flash:
            cfg["flash"] = row.model_flash
        if row.model_vision:
            cfg["vision"] = "" if row.model_vision.strip().lower() in _NO_VISION else row.model_vision.strip()
    return cfg


def extract_json(text: str) -> dict | list:
    """容错解析模型输出：```json 块 → 首尾大括号截取 → 直接 json.loads。"""
    text = text.strip()
    if m := _JSON_BLOCK.search(text):
        text = m.group(1)
    else:
        for a, b in (("{", "}"), ("[", "]")):
            i, j = text.find(a), text.rfind(b)
            if i != -1 and j > i:
                text = text[i : j + 1]
                break
    return json.loads(text)


def _resolve_max_tokens(model: str, max_tokens: int) -> int | None:
    """推理模型的思考 token 计入上限 → 不传（用端点默认/上限）；端点上限更小时按配置截断。"""
    key = env_settings.llm_omit_max_tokens_match.strip().lower()
    if key and key in model.lower():
        return None
    cap = env_settings.llm_max_tokens_cap
    return min(max_tokens, cap) if cap > 0 else max_tokens


async def _post(url: str, headers: dict, payload: dict) -> tuple[int, str, dict]:
    """POST chat/completions；对限流/5xx/连接错误做指数退避重试。返回 (status, 原始文本, 解析后 JSON)。

    建连超时单独设短：端点不通（断网、地址写错）时十几秒内判定为不可达，hybrid 档随即回退本地；
    响应超时仍按 llm_timeout 等待（推理模型可能要算几分钟）。
    """
    timeout = httpx.Timeout(env_settings.llm_timeout, connect=CONNECT_TIMEOUT)
    last: Exception | None = None
    for attempt in range(4):
        try:
            async with new_client(timeout=timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.ConnectTimeout as e:
            endpoint = url.split("/chat/completions")[0]
            raise LLMUnreachable(f"连接模型端点超时（{CONNECT_TIMEOUT:.0f}s 内未连上：{endpoint}）") from e
        except httpx.TimeoutException as e:
            raise LLMTimeout(f"模型响应超时（>{env_settings.llm_timeout:.0f}s）") from e
        except httpx.TransportError as e:
            last = e
        else:
            if resp.status_code in _RETRY_STATUS and attempt < 3:
                last = LLMHTTPError(f"HTTP {resp.status_code}", resp.status_code, resp.text)
            else:
                try:
                    data = resp.json() if resp.status_code == 200 else {}
                except ValueError:
                    data = {}
                return resp.status_code, resp.text, data
        if attempt < 3:
            await asyncio.sleep(_BACKOFF[attempt % len(_BACKOFF)])
    raise LLMUnreachable(f"模型端点不可用：{str(last)[:200]}")


def _correction(err: Exception) -> str:
    return (
        f"你上一轮输出无法解析为要求的 JSON（错误：{str(err)[:600]}）。"
        "请严格只输出符合约定的 JSON 对象，不要任何解释文字或代码块标记。"
    )


def _thinking_off(cfg: dict, url: str) -> bool:
    """这个端点要不要关掉「思考」。

    思考型端点（GLM-5.x）的思考 tokens 也算进 completion：长提示词下思考会把预算吃光，
    正文只剩几个字符，JSON 解析必然失败（实测 8192/16384 都截断）。结构化输出用不着思考，
    所以 auto 档对智谱端点默认关闭；端点在 400 里抱怨 thinking 时退回不传（见 _cloud_json）。
    """
    mode = (env_settings.llm_disable_thinking or "auto").strip().lower()
    if mode in ("off", "false", "0", "no"):
        return False
    if mode in ("on", "true", "1", "yes"):
        return True
    host = (cfg.get("base_url") or "").lower()
    return "bigmodel" in host or "zhipu" in host


async def _cloud_json(
    db: Session | None, role: str, system: str, user: str, schema: Type[T], max_tokens: int, attempts: int,
) -> T:
    """只走云端：按角色调用模型并解析为 pydantic schema；解析/校验失败带错误信息回炉重试。"""
    cfg = load_llm_config(db)
    tier, temperature = ROLES[role]
    model = cfg[tier]
    if not cfg["api_key"] or not model:
        raise LLMNotConfigured("未配置 API key：请在 .env 或设置中心（S7）填写")

    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}
    base_messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    messages = list(base_messages)
    json_mode = env_settings.llm_json_mode == "auto" and url not in _JSON_MODE_BAD
    mt = _resolve_max_tokens(model, max_tokens)

    last_err: Exception | None = None
    try_no = 0
    while try_no < attempts:
        try_no += 1
        payload = {"model": model, "messages": messages, "temperature": temperature}
        if mt:
            payload["max_tokens"] = mt
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if _thinking_off(cfg, url) and url not in _THINKING_BAD:
            payload["thinking"] = {"type": "disabled"}
        status, text, data = await _post(url, headers, payload)
        if status != 200:
            if json_mode and status == 400 and "response_format" in text:
                _JSON_MODE_BAD.add(url)
                json_mode = False
                try_no -= 1  # 端点不支持 JSON 模式：回退后重发，不计入回炉次数
                continue
            if status == 400 and "thinking" in text.lower() and url not in _THINKING_BAD:
                _THINKING_BAD.add(url)   # 端点不认识 thinking：去掉参数重发，不计入回炉次数
                try_no -= 1
                continue
            raise LLMHTTPError(f"模型调用失败 HTTP {status}: {text[:300]}", status, text)
        record_usage(data)
        content = (data["choices"][0]["message"].get("content") or "").strip()
        try:
            return schema.model_validate(extract_json(content))
        except Exception as e:  # noqa: BLE001 带错误信息回炉重试
            last_err = e
            messages = base_messages + [
                {"role": "assistant", "content": content[:4000] or "（空输出）"},
                {"role": "user", "content": _correction(e)},
            ]
    raise LLMError(f"模型输出解析失败（角色 {role}，{try_no} 轮）：{str(last_err)[:300]}")


async def _local_text(
    db: Session | None, role: str, system: str, user: str, schema: Type[T], max_tokens: int,
) -> T:
    from app.services import local_vlm

    return await local_vlm.chat_text_local(db, system, user, schema, role=role, max_tokens=max_tokens)


async def _fallback_local(
    db: Session | None, role: str, system: str, user: str, schema: Type[T], max_tokens: int, reason: str,
) -> T:
    """hybrid：云端不可达 → 本地文本模型；本地也不可用时把两边原因一起报出来。"""
    from app.services import local_vlm

    try:
        result = await _local_text(db, role, system, user, schema, max_tokens)
    except LLMError as e:
        raise LLMError(f"云端不可用（{reason[:120]}）；本地文本模型也失败：{str(e)[:200]}") from e
    record_fallback(role, reason, model=local_vlm.text_model(db))
    return result


async def chat_json(
    db: Session | None,
    role: str,
    system: str,
    user: str,
    schema: Type[T],
    max_tokens: int = 8192,
    attempts: int = 3,
) -> T:
    """按路由档位调用文本模型并解析为 pydantic schema（档位语义见模块文档）。

    local_only → 本地文本模型；hybrid → 云端优先，不可达则回退本地并熔断；cloud_first → 只走云端。
    """
    if role not in ROLES:
        raise LLMError(f"未知角色 {role}")
    mode = routing_mode(db)
    if mode == "local_only":
        return await _local_text(db, role, system, user, schema, max_tokens)
    if mode == "hybrid" and cloud_breaker_open():
        return await _fallback_local(
            db, role, system, user, schema, max_tokens, "云端不可达（熔断中，稍后自动重试云端）",
        )
    try:
        result = await _cloud_json(db, role, system, user, schema, max_tokens, attempts)
    except LLMError as e:
        if mode != "hybrid" or not should_fallback(e):
            raise
        _note_cloud_failure(mode, e)
        return await _fallback_local(db, role, system, user, schema, max_tokens, str(e)[:200])
    if mode == "hybrid":
        _cloud_recovered()
    return result


async def chat_vision(
    db: Session | None,
    role: str,
    system: str,
    prompt: str,
    images: list[Path],
    schema: Type[T],
    max_tokens: int = 4096,
    tier: str = "vision",
) -> T:
    """多模态调用（P2 视觉轨）：图片转 base64 data URL，走 OpenAI 兼容 image_url 协议。

    tier="vision" 用视觉模型；tier="strong" 用强模型看图（PLAN §4.3：语义审计要用更强的模型看原图）。
    纯本地档不走云端视觉模型：逐页图像已由本地 VLM 处理，审计带图调用会在这里失败并退回纯文本审计。
    """
    import base64

    if role not in ROLES:
        raise LLMError(f"未知角色 {role}")
    mode = routing_mode(db)
    if mode == "local_only":
        raise LLMError("纯本地档：不走云端视觉模型（逐页图像由本地 VLM 处理，语义审计退回纯文本）")
    if mode == "hybrid" and cloud_breaker_open():
        raise LLMUnreachable("云端不可达（熔断中，稍后自动重试云端）")

    cfg = load_llm_config(db)
    if not cfg["api_key"]:
        raise LLMNotConfigured("未配置 API key：请在 .env 或设置中心（S7）填写")
    model = cfg["strong"] if tier == "strong" else cfg["vision"]
    if not model:
        raise LLMNotConfigured("未配置云端视觉模型（纯文本端点无 VLM）：可配置视觉模型或本地 Ollama")

    content: list[dict] = [{"type": "text", "text": prompt}]
    for img in images:
        mime = "image/png" if str(img).lower().endswith(".png") else "image/jpeg"
        b64 = base64.b64encode(Path(img).read_bytes()).decode()
        content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})

    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}
    messages: list[dict] = [
        {"role": "system", "content": system},
        {"role": "user", "content": content},
    ]
    mt = _resolve_max_tokens(model, max_tokens)
    last_err: Exception | None = None
    thinking = _thinking_off(cfg, url) and url not in _THINKING_BAD
    for _ in range(2):
        payload = {
            "model": model,
            "messages": messages,
            "temperature": ROLES[role][1],
        }
        if mt:
            payload["max_tokens"] = mt
        if thinking:
            payload["thinking"] = {"type": "disabled"}
        try:
            status, text, data = await _post(url, headers, payload)
        except LLMError as e:
            _note_cloud_failure(mode, e)
            raise
        if status != 200:
            if status == 400 and thinking and "thinking" in text.lower():
                _THINKING_BAD.add(url)   # 端点不认识 thinking：去掉参数再来一次
                thinking = False
                continue
            err = LLMHTTPError(f"模型调用失败 HTTP {status}: {text[:300]}", status, text)
            _note_cloud_failure(mode, err)
            raise err
        record_usage(data)
        choice = data["choices"][0]
        out = (choice["message"].get("content") or "").strip()
        if not out and choice.get("finish_reason") == "length":
            # 思考型模型的思考 token 计入 max_tokens：预算不够时正文一个字都没有（真机实测 deepseek-flash
            # 给 600 时思考就用掉 600）。照实报出来，不要让它变成一句误导人的「输出解析失败」
            raise LLMError(
                f"视觉模型输出被截断（角色 {role}）：max_tokens={mt} 被思考 token 用光，正文为空；请调大这个角色的输出预算"
            )
        try:
            result = schema.model_validate(extract_json(out))
        except Exception as e:  # noqa: BLE001
            last_err = e
            messages = messages[:1] + [
                {"role": "user", "content": content},
                {"role": "assistant", "content": out[:4000] or "（空输出）"},
                {"role": "user", "content": _correction(e)},
            ]
            continue
        if mode == "hybrid":
            _cloud_recovered()
        return result
    raise LLMError(f"视觉模型输出解析失败（角色 {role}）：{str(last_err)[:200]}")


async def list_models(cfg: dict) -> list[str]:
    """GET /models（部分兼容端点不实现，失败返回空）。"""
    try:
        async with new_client(timeout=20) as client:
            r = await client.get(
                cfg["base_url"].rstrip("/") + "/models",
                headers={"Authorization": f"Bearer {cfg['api_key']}"},
            )
        if r.status_code == 200:
            return [m.get("id", "") for m in r.json().get("data", [])]
    except Exception:  # noqa: BLE001
        pass
    return []


async def test_connectivity(db: Session | None) -> dict:
    """S7「测试连通」：最小调用验证端点与 key。"""
    cfg = load_llm_config(db)
    if not cfg["api_key"]:
        return {"ok": False, "message": "未配置 API key"}
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    try:
        status, text, data = await _post(
            url,
            {"Authorization": f"Bearer {cfg['api_key']}"},
            {
                "model": cfg["flash"],
                "messages": [{"role": "user", "content": "回复 ok"}],
                "max_tokens": 8,
            },
        )
        models = await list_models(cfg) if status == 200 else []
        if status == 200:
            extra = f"；可用模型：{'、'.join(models[:6])}" if models else ""
            return {"ok": True, "message": f"连通成功（{cfg['flash']}）{extra}"}
        return {"ok": False, "message": f"HTTP {status}: {text[:200]}"}
    except Exception as e:  # noqa: BLE001 建连超时 / 端点不可达 / 响应超时：给出原因而不是堆栈
        return {"ok": False, "message": str(e)[:200]}
