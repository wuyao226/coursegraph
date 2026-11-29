"""模型能力探测（实测）：可用模型列表 / JSON 输出模式 / max_tokens 上限 / 视觉支持。

用法：python scripts/probe_llm.py
密钥只从本地配置读取，输出不含密钥。
"""
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.core.config import settings as s  # noqa: E402
from app.services.llm import load_llm_config  # noqa: E402


def main() -> None:
    cfg = load_llm_config(None)
    base = cfg["base_url"].rstrip("/")
    headers = {"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"}
    print("endpoint:", base, "| key set:", bool(cfg["api_key"]))
    print("strong:", cfg["strong"], "| flash:", cfg["flash"], "| vision:", cfg["vision"] or "(none)")

    r = httpx.get(f"{base}/models", headers=headers, timeout=30)
    print("GET /models:", r.status_code, [m.get("id") for m in r.json().get("data", [])])

    def chat(model: str, extra: dict, label: str, content="只回复 ok") -> None:
        payload = {"model": model, "messages": [{"role": "user", "content": content}], **extra}
        t0 = time.time()
        try:
            resp = httpx.post(f"{base}/chat/completions", headers=headers, json=payload, timeout=180)
        except Exception as e:  # noqa: BLE001
            print(f"  [{label}] EXC {type(e).__name__}: {str(e)[:120]}")
            return
        dt = time.time() - t0
        if resp.status_code != 200:
            print(f"  [{label}] HTTP {resp.status_code} ({dt:.1f}s): {resp.text[:220]}")
            return
        msg = resp.json()["choices"][0]["message"]
        usage = resp.json().get("usage", {})
        print(
            f"  [{label}] 200 ({dt:.1f}s) content={str(msg.get('content'))[:60]!r} "
            f"finish={resp.json()['choices'][0].get('finish_reason')} usage={usage}"
        )

    for model in dict.fromkeys([cfg["flash"], cfg["strong"]]):
        print(f"== {model} ==")
        chat(model, {"max_tokens": 64}, label="plain")
        chat(model, {"max_tokens": 12000}, label="max_tokens=12000")
        chat(
            model,
            {"response_format": {"type": "json_object"}, "max_tokens": 200},
            content='输出 JSON：{"a": 1}',
            label="json_object",
        )
        chat(
            model,
            {"max_tokens": 200},
            content=[{"type": "text", "text": "这张图是什么颜色？只回答颜色。"},
                     {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="}}],
            label="vision",
        )


if __name__ == "__main__":
    main()
