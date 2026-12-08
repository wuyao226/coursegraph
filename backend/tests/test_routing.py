"""路由档位测试（P6 · 6.1c）：cloud_first / hybrid / local_only 三条路由 + 断网回退 + 熔断。

约定：模型层只建议、代码核对——这里的「代码」是路由本身：哪类失败才回退、回退是否被记录、
熔断何时开合、上下文放不下时是否明确报错而不是悄悄截断证据。
"""
import copy
import time
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from app.models.entities import AppSettings
from app.schemas.pipeline import (
    AlignmentResult,
    AlignedSection,
    AuditResult,
    MapNode,
    SectionMap,
    SourceRef,
)
from app.services import local_vlm, llm


class _Out(BaseModel):
    text: str = ""


def _set_mode(db, mode: str) -> None:
    row = db.get(AppSettings, 1)
    if row is None:
        row = AppSettings(id=1)
        db.add(row)
    row.routing_mode = mode
    db.commit()


@pytest.fixture
def no_backoff(monkeypatch):
    """重试不等退避；云端配置固定（不读本地 .env 里的真实端点）。"""
    monkeypatch.setattr(llm, "_BACKOFF", (0, 0, 0))
    monkeypatch.setattr(llm, "load_llm_config", lambda db: {
        "base_url": "http://cloud.test/v1", "api_key": "k",
        "strong": "STRONG", "flash": "FLASH", "vision": "VISION",
    })


@pytest.fixture
def local(monkeypatch):
    """假的本地文本模型：记录调用，返回预置结果。"""
    holder = SimpleNamespace(calls=[], result={"text": "from-local"})

    async def fake(db, system, prompt, schema, *, role="", max_tokens=None):
        holder.calls.append({"role": role, "prompt": prompt, "max_tokens": max_tokens})
        return schema.model_validate(holder.result)

    monkeypatch.setattr(local_vlm, "chat_text_local", fake)
    return holder


def _cloud(monkeypatch, outcome):
    """假的云端 _post：outcome 是异常（抛出）或 (status, 原始文本, 解析后 JSON)。返回调用记录。"""
    calls: list[str] = []

    async def fake_post(url, headers, payload):
        calls.append(payload["model"])
        current = outcome["outcome"] if isinstance(outcome, dict) else outcome
        if isinstance(current, BaseException):
            raise current
        return current

    monkeypatch.setattr(llm, "_post", fake_post)
    return calls


_OK = (200, "", {"choices": [{"message": {"content": '{"text": "from-cloud"}'}}]})


class TestThreeRoutes:
    async def test_cloud_first_never_falls_back(self, db, no_backoff, local, monkeypatch):
        _set_mode(db, "cloud_first")
        cloud = _cloud(monkeypatch, llm.LLMUnreachable("模型端点不可用：refused"))
        with pytest.raises(llm.LLMUnreachable):
            await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert len(cloud) == 1 and local.calls == []  # 云端重试耗尽后如实报错，不悄悄换模型


class TestThinkingSwitch:
    """思考型端点（GLM-5）：结构化 JSON 调用默认关掉思考，否则思考 tokens 会把输出预算吃光。

    实测：同一份对齐提示词，glm-5.3 默认 finish=length、正文只剩 1 个字符；关掉 thinking 才拿到完整 JSON。
    """

    async def test_bigmodel_endpoint_disables_thinking(self, db, no_backoff, monkeypatch):
        monkeypatch.setattr(llm, "load_llm_config", lambda db: {
            "base_url": "https://open.bigmodel.cn/api/coding/paas/v4", "api_key": "k",
            "strong": "glm-5.3", "flash": "glm-5.3-flash", "vision": "",
        })
        payloads: list[dict] = []

        async def fake_post(url, headers, payload):
            payloads.append(copy.deepcopy(payload))
            return 200, "", {"choices": [{"message": {"content": '{"text": "ok"}'}}]}

        monkeypatch.setattr(llm, "_post", fake_post)
        _set_mode(db, "cloud_first")
        assert (await llm.chat_json(db, "coarse_align", "s", "u", _Out)).text == "ok"
        assert payloads[0]["thinking"] == {"type": "disabled"}

    async def test_other_endpoints_do_not_send_thinking(self, db, no_backoff, monkeypatch):
        payloads: list[dict] = []

        async def fake_post(url, headers, payload):
            payloads.append(copy.deepcopy(payload))
            return 200, "", {"choices": [{"message": {"content": '{"text": "ok"}'}}]}

        monkeypatch.setattr(llm, "_post", fake_post)
        _set_mode(db, "cloud_first")
        await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert "thinking" not in payloads[0]

    async def test_endpoint_rejecting_thinking_is_remembered_and_retried_without_it(self, db, no_backoff, monkeypatch):
        monkeypatch.setattr(llm, "load_llm_config", lambda db: {
            "base_url": "http://glm-reject.test/v1", "api_key": "k",
            "strong": "S", "flash": "F", "vision": "",
        })
        monkeypatch.setattr(llm, "_thinking_off", lambda cfg, url: True)  # 强制走 thinking 分支
        payloads: list[dict] = []

        async def fake_post(url, headers, payload):
            payloads.append(copy.deepcopy(payload))
            if "thinking" in payload:
                return 400, '{"error": {"message": "unknown parameter: thinking"}}', {}
            return 200, "", {"choices": [{"message": {"content": '{"text": "ok"}'}}]}

        monkeypatch.setattr(llm, "_post", fake_post)
        _set_mode(db, "cloud_first")
        out = await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert out.text == "ok"
        assert len(payloads) == 2 and "thinking" not in payloads[1]
        assert "http://glm-reject.test/v1/chat/completions" in llm._THINKING_BAD  # 记住了，下次直接不传

    async def test_cloud_first_happy_path(self, db, no_backoff, local, monkeypatch):
        _set_mode(db, "cloud_first")
        cloud = _cloud(monkeypatch, _OK)
        out = await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert out.text == "from-cloud" and cloud == ["STRONG"] and local.calls == []

    async def test_local_only_skips_cloud(self, db, no_backoff, local, monkeypatch, tmp_path):
        _set_mode(db, "local_only")
        cloud = _cloud(monkeypatch, _OK)
        out = await llm.chat_json(db, "section_synth", "s", "u", _Out, max_tokens=1200)
        assert out.text == "from-local" and cloud == []
        assert local.calls[0]["role"] == "section_synth" and local.calls[0]["max_tokens"] == 1200
        # 纯本地档不碰云端视觉模型：带图调用直接拒绝，审计退回纯文本（逐页图像另由本地 VLM 处理）
        img = tmp_path / "a.png"
        img.write_bytes(b"x")
        with pytest.raises(llm.LLMError, match="纯本地档"):
            await llm.chat_vision(db, "audit", "s", "p", [img], _Out)
        assert cloud == []

    async def test_local_only_without_ollama_is_a_clear_error(self, db, monkeypatch):
        """纯本地档但 Ollama 没起：给出可操作的中文原因（conftest 已禁网 = 连不上 Ollama）。"""
        _set_mode(db, "local_only")
        with pytest.raises(llm.LLMError, match="Ollama 未运行") as ei:
            await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert "路由档位" in str(ei.value)


class TestHybridFallback:
    async def test_network_failure_falls_back_and_is_recorded(self, db, no_backoff, local, monkeypatch):
        _set_mode(db, "hybrid")
        _cloud(monkeypatch, llm.LLMUnreachable("模型端点不可用：refused"))
        out = await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert out.text == "from-local"
        status = llm.fallback_status()
        assert status["recent"] == 1 and status["last"]["role"] == "coarse_align"
        assert "不可用" in status["last"]["reason"]
        assert llm.cloud_status()["break_open"]  # 云端不可达 → 熔断

    async def test_breaker_skips_cloud_then_recovers(self, db, no_backoff, local, monkeypatch):
        _set_mode(db, "hybrid")
        state = {"outcome": llm.LLMUnreachable("模型端点不可达：refused")}
        cloud = _cloud(monkeypatch, state)
        await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert len(cloud) == 1
        await llm.chat_json(db, "section_synth", "s", "u", _Out)  # 熔断期内：不再逐次等云端超时
        assert len(cloud) == 1 and len(local.calls) == 2
        assert "熔断" in llm.fallback_status()["last"]["reason"]

        later = time.monotonic() + 3600  # 熔断窗口过后：下一次调用重新试探云端
        monkeypatch.setattr(llm, "_clock", lambda: later)
        state["outcome"] = _OK
        out = await llm.chat_json(db, "audit", "s", "u", _Out)
        assert out.text == "from-cloud" and len(cloud) == 2
        assert not llm.cloud_status()["break_open"]  # 恢复即关闭熔断，后续回到云端

        state["outcome"] = llm.LLMUnreachable("模型端点不可用：refused again")
        await llm.chat_json(db, "quiz_judge", "s", "u", _Out)
        assert len(cloud) == 3 and llm.cloud_status()["consecutive_failures"] == 1

    def test_break_window_grows_while_cloud_stays_down(self, monkeypatch):
        """持续不可达：熔断窗口 90s → 180s → … → 封顶；云端一恢复就清零。"""
        monkeypatch.setattr(llm, "_clock", lambda: 1000.0)
        llm._trip_breaker()
        assert llm._BREAKER["open_until"] == 1000.0 + llm.CLOUD_BREAK_SECONDS
        llm._trip_breaker()
        assert llm._BREAKER["open_until"] == 1000.0 + llm.CLOUD_BREAK_SECONDS * 2
        for _ in range(10):
            llm._trip_breaker()
        assert llm._BREAKER["open_until"] == 1000.0 + llm.CLOUD_BREAK_MAX_SECONDS
        assert llm.cloud_status() == {
            "break_open": True, "break_seconds_left": llm.CLOUD_BREAK_MAX_SECONDS, "consecutive_failures": 12,
        }
        llm._cloud_recovered()
        assert llm._BREAKER == {"open_until": 0.0, "fails": 0} and not llm.cloud_breaker_open()

    async def test_bad_request_is_not_an_outage(self, db, no_backoff, local, monkeypatch):
        """HTTP 400（内容拒绝/参数不支持）与输出解析失败：云端是通的，回退只会掩盖真实原因。"""
        _set_mode(db, "hybrid")
        _cloud(monkeypatch, (400, "系统检测到输入可能包含不安全或敏感内容", {}))
        with pytest.raises(llm.LLMHTTPError) as ei:
            await llm.chat_json(db, "audit", "s", "u", _Out)
        assert ei.value.status == 400

        _cloud(monkeypatch, (200, "", {"choices": [{"message": {"content": "这不是 JSON"}}]}))
        with pytest.raises(llm.LLMError) as ei:
            await llm.chat_json(db, "audit", "s", "u", _Out)
        assert not isinstance(ei.value, (llm.LLMUnreachable, llm.LLMHTTPError))

        assert local.calls == [] and llm.fallback_status()["recent"] == 0
        assert not llm.cloud_status()["break_open"]

    async def test_missing_api_key_counts_as_unavailable(self, db, no_backoff, local, monkeypatch):
        """没配 key 的混合档 = 云端不可用：直接走本地，不发请求。"""
        _set_mode(db, "hybrid")
        monkeypatch.setattr(llm, "load_llm_config", lambda db: {
            "base_url": "http://x", "api_key": "", "strong": "S", "flash": "F", "vision": "",
        })
        cloud = _cloud(monkeypatch, AssertionError("must not be called"))
        out = await llm.chat_json(db, "quiz_judge", "s", "u", _Out)
        assert out.text == "from-local" and cloud == [] and llm.fallback_status()["recent"] == 1

    async def test_reports_both_sides_when_local_fails_too(self, db, no_backoff, monkeypatch):
        _set_mode(db, "hybrid")
        _cloud(monkeypatch, llm.LLMUnreachable("模型端点不可用：refused"))

        async def boom(db, system, prompt, schema, **kw):
            raise llm.LLMError("本地模型上下文不足：本次输入约 40000 tokens")

        monkeypatch.setattr(local_vlm, "chat_text_local", boom)
        with pytest.raises(llm.LLMError) as ei:
            await llm.chat_json(db, "coarse_align", "s", "u", _Out)
        assert "云端不可用" in str(ei.value) and "上下文不足" in str(ei.value)
        assert llm.fallback_status()["recent"] == 0  # 没回退成功，不算一次降级

    async def test_vision_short_circuits_while_breaker_open(self, db, no_backoff, monkeypatch, tmp_path):
        """熔断期内带图调用立即失败：审计退回纯文本（再到 chat_json 走本地），不必等云端超时。"""
        _set_mode(db, "hybrid")
        llm._trip_breaker()
        cloud = _cloud(monkeypatch, _OK)
        img = tmp_path / "a.png"
        img.write_bytes(b"x")
        with pytest.raises(llm.LLMUnreachable):
            await llm.chat_vision(db, "audit", "s", "p", [img], _Out)
        assert cloud == []

    async def test_vision_5xx_trips_breaker(self, db, no_backoff, monkeypatch, tmp_path):
        _set_mode(db, "hybrid")
        _cloud(monkeypatch, (503, "upstream unavailable", {}))
        img = tmp_path / "a.png"
        img.write_bytes(b"x")
        with pytest.raises(llm.LLMHTTPError):
            await llm.chat_vision(db, "audit", "s", "p", [img], _Out)
        assert llm.cloud_status()["break_open"]


def test_outage_classification():
    unreachable = llm.LLMUnreachable("x")
    assert llm.should_fallback(unreachable) and llm.should_trip(unreachable)
    no_key = llm.LLMNotConfigured("x")
    assert llm.should_fallback(no_key) and not llm.should_trip(no_key)
    slow = llm.LLMTimeout("x")
    assert llm.should_fallback(slow) and not llm.should_trip(slow)  # 云端只是慢，不算不可达
    for status in (401, 403, 404, 429, 500, 502, 503):
        err = llm.LLMHTTPError("x", status)
        assert llm.should_fallback(err), status
        assert llm.should_trip(err) == (status >= 500 or status == 429), status
    for status in (400, 422):
        err = llm.LLMHTTPError("x", status)
        assert not llm.should_fallback(err) and not llm.should_trip(err)
    assert not llm.should_fallback(ValueError("x"))


async def test_connect_timeout_is_short_read_timeout_waits(monkeypatch):
    """建连超时 10s 判不可达（断网兜底要快）；响应超时按 llm_timeout 等且不算不可达。"""
    from app.core.config import settings as env_settings

    seen: list[httpx.Timeout] = []
    orig_init = httpx.AsyncClient.__init__
    outcome: dict = {"raise": httpx.ConnectTimeout("t")}

    def init(self, *a, timeout=None, **kw):
        seen.append(timeout)
        orig_init(self, *a, timeout=timeout, **kw)

    async def post(self, *a, **kw):
        raise outcome["raise"]

    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(llm.LLMUnreachable, match="连接模型端点超时"):
        await llm._post("http://x/v1/chat/completions", {}, {})
    assert seen[0].connect == llm.CONNECT_TIMEOUT == 10.0
    assert seen[0].read == env_settings.llm_timeout

    outcome["raise"] = httpx.ReadTimeout("t")
    with pytest.raises(llm.LLMTimeout, match="模型响应超时") as ei:
        await llm._post("http://x/v1/chat/completions", {}, {})
    assert not llm.should_trip(ei.value)


# ---------- 本地适配器：上下文预算与回炉 ----------

def test_fit_context_grows_then_refuses():
    assert local_vlm.fit_context(1000, 2000, 32768) == (4096, 2000)       # 短输入：给最小上下文
    assert local_vlm.fit_context(20000, 8000, 32768) == (28672, 8000)     # 按需增长
    ctx, out = local_vlm.fit_context(30000, 8000, 32768)                  # 放不下输出：压输出保输入
    assert ctx == 32768 and out == 32768 - 256 - 30000
    with pytest.raises(llm.LLMError, match="上下文不足"):                  # 输入本身放不下：明确报错
        local_vlm.fit_context(33000, 8000, 32768)


def test_estimate_tokens_is_conservative():
    assert local_vlm.estimate_tokens("教材原文" * 100) == 401      # CJK 约 1 token/字
    assert local_vlm.estimate_tokens("a" * 100) == 36             # 其余约 0.35 token/字符


async def test_ollama_chat_sets_context_and_retries_once(monkeypatch):
    payloads: list[dict] = []
    replies = iter([
        {"message": {"content": "这不是 JSON"}},
        {"message": {"content": '{"text": "ok"}'}},
    ])

    async def fake_post_chat(cfg, payload):
        payloads.append(copy.deepcopy(payload))  # 生产里每次调用即序列化；这里留个快照供断言
        return next(replies)

    async def fake_ctx(cfg, model):
        return 32768

    monkeypatch.setattr(local_vlm, "_post_chat", fake_post_chat)
    monkeypatch.setattr(local_vlm, "_context_length", fake_ctx)
    out = await local_vlm.chat_text_local(
        None, "sys", "教材原文" * 5000, _Out, role="section_synth", max_tokens=6000,
    )
    assert out.text == "ok" and len(payloads) == 2
    assert payloads[0]["format"] == "json"
    assert payloads[0]["options"] == {"temperature": 0.3, "num_ctx": 26624, "num_predict": 6000}
    assert len(payloads[0]["messages"]) == 2 and len(payloads[1]["messages"]) == 4  # 第二轮带错误回炉
    assert "无法解析" in payloads[1]["messages"][-1]["content"]


async def test_local_vision_sends_ollama_native_images(monkeypatch, tmp_path):
    """真机踩过：按 OpenAI 的 [{type:text},{type:image_url}] 发图片会被 Ollama 原生 /api/chat 直接拒
    （HTTP 400 cannot unmarshal array into messages.content）。图片必须放消息的 images 字段，content 是字符串。"""
    from PIL import Image

    png = tmp_path / "slide.png"
    Image.new("RGB", (8, 8), "white").save(str(png))
    payloads = []

    async def fake_post_chat(cfg, payload):
        payloads.append(copy.deepcopy(payload))
        return {"message": {"content": '{"desc": "白色方块"}'}}

    async def fake_ctx(cfg, model):
        return 32768

    monkeypatch.setattr(local_vlm, "_post_chat", fake_post_chat)
    monkeypatch.setattr(local_vlm, "_context_length", fake_ctx)
    out = await local_vlm.chat_vision_local(None, "sys", "看图", png, local_vlm._Desc)
    assert out.desc == "白色方块"
    msg = payloads[0]["messages"][1]
    assert isinstance(msg["content"], str) and msg["content"] == "看图"
    assert msg["images"] and isinstance(msg["images"][0], str)
    assert not msg["images"][0].startswith("data:")          # 纯 base64，不带 data URL 前缀


async def test_ollama_chat_gives_up_after_retry(monkeypatch):
    async def fake_post_chat(cfg, payload):
        return {"message": {"content": ""}}

    async def fake_ctx(cfg, model):
        return 32768

    monkeypatch.setattr(local_vlm, "_post_chat", fake_post_chat)
    monkeypatch.setattr(local_vlm, "_context_length", fake_ctx)
    with pytest.raises(llm.LLMError, match="输出解析失败"):
        await local_vlm.chat_text_local(None, "sys", "u", _Out)


async def test_post_chat_errors_are_actionable(monkeypatch):
    """本地侧的错误要能照着做：没起 Ollama → 去启动；没拉模型 → 给出 pull 命令；其余带状态码。"""
    exc: dict = {}
    reply: dict = {}

    class _Resp:
        status_code = 200
        text = "{}"
        headers = {"content-type": "application/json"}

        def json(self):
            import json

            return json.loads(self.text)

    async def post(self, url, json=None):
        if exc:
            raise exc["e"]
        r = _Resp()
        r.status_code, r.text = reply["status"], reply["body"]
        return r

    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    async def call():
        return await local_vlm._post_chat({"ollama_url": "http://127.0.0.1:11434"}, {"model": "m"})

    exc["e"] = httpx.ConnectError("x")
    with pytest.raises(llm.LLMError, match="Ollama 未运行"):
        await call()
    exc.clear()

    reply.update(status=404, body='{"error": "model \'m\' not found, try pulling it first"}')
    with pytest.raises(llm.LLMError, match="ollama pull m"):
        await call()

    reply.update(status=400, body='{"error": "input length exceeds context length"}')
    with pytest.raises(llm.LLMError, match="HTTP 400.*context length"):
        await call()


# ---------- 接口级：断网建库 ----------

async def _fake_local(db, system, prompt, schema, *, role="", max_tokens=None):
    """本地 3B 模型的替身：按角色给出合法但朴素的结果。"""
    if role == "coarse_align":
        return AlignmentResult(sections=[
            AlignedSection(title="3.1 UDP", slide_pages=[2, 3], textbook_start=200, textbook_end=201),
            AlignedSection(title="3.2 TCP", slide_pages=[4, 5, 6], textbook_start=214, textbook_end=216),
        ])
    if role == "section_synth":
        udp = "3.1" in prompt
        return SectionMap(
            section_title="3.1 UDP" if udp else "3.2 TCP",
            nodes=[MapNode(
                title="UDP特点" if udp else "TCP三次握手", kind="point",
                sources=[SourceRef(type="ppt", ppt_page=2 if udp else 5),
                         SourceRef(type="textbook", chapter="第3章",
                                   start_page=200 if udp else 215, end_page=201 if udp else 216)],
                children=[MapNode(
                    title="核心定义：无连接、尽最大努力交付的传输层协议" if udp else "核心定义：面向连接的可靠传输协议",
                    kind="definition",
                    sources=[SourceRef(type="textbook", chapter="第3章", start_page=200 if udp else 215)],
                )],
            )],
        )
    if role == "outline_group":   # 结构骨架：样例课件没有目录页，返回空树 → 退回两层结构
        return schema.model_validate({"nodes": []})
    if role == "audit":
        return AuditResult(findings=[])
    raise AssertionError(f"未预期的角色 {role}")


def _wait_job(c, job_id: str, timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = c.get(f"/api/ingest/{job_id}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.2)
    raise AssertionError("建库任务超时未结束")


def _upload(c, tmp_path, **files):
    from scripts.make_samples import make_pdf, make_pptx

    make_pptx(str(tmp_path / "ch3.pptx"))
    make_pdf(str(tmp_path / "tb.pdf"))
    course = c.post("/api/courses", json={"name": "断网测试"}).json()
    parts = [("pptx_file", ("ch3.pptx", open(tmp_path / "ch3.pptx", "rb"))),
             ("pdf_file", ("tb.pdf", open(tmp_path / "tb.pdf", "rb")))]
    r = c.post(f"/api/courses/{course['id']}/ingest", data={"chapter_name": "第3章 传输层"}, files=parts)
    for _, (_, fh) in parts:
        fh.close()
    assert r.status_code == 200, r.text
    return course["id"], r.json()["job_id"]


def test_hybrid_build_survives_cloud_outage(isolated_app, tmp_path, monkeypatch):
    """断网场景（验收 3）：混合档 + 云端连不上（单测禁网）→ 文本推理回退本地，建库照常完成并留日志。"""
    c, S = isolated_app
    # CI 环境没有 .env：显式配置一个「连不上」的云端，才能覆盖「已配置但不可达 → 熔断」分支；
    # 未配置 key 属于 LLMNotConfigured，按设计只回退、不熔断。
    monkeypatch.setattr(llm, "load_llm_config", lambda db=None: {
        "base_url": "https://cloud-unreachable.invalid",
        "api_key": "test-key",
        "strong": "test-strong",
        "flash": "test-flash",
        "vision": "test-vision",
    })
    monkeypatch.setattr(llm, "_BACKOFF", (0, 0, 0))
    monkeypatch.setattr(local_vlm, "chat_text_local", _fake_local)
    monkeypatch.setattr("app.pipeline.runner.renderer.render_slides", lambda *a, **k: None)
    course_id, job_id = _upload(c, tmp_path)

    job = _wait_job(c, job_id)
    assert job["status"] == "done", job["error"]
    assert [s["status"] for s in job["stages"]] == ["done"] * 6

    points = [
        n for top in c.get(f"/api/courses/{course_id}/outline").json()["nodes"]
        for sec in top["children"] for n in sec["children"] if n["kind"] == "point"
    ]
    assert sorted(p["title"] for p in points) == ["TCP三次握手", "UDP特点"]
    assert all(not p["pending_review"] for p in points)  # 本地结果同样过了确定性闸门

    # 建库日志里有降级说明（S2 实时进度可见）
    db = S()
    from sqlalchemy import select

    from app.models.entities import IngestEvent

    logs = [e.data.get("message", "") for e in db.execute(
        select(IngestEvent).where(IngestEvent.job_id == job_id, IngestEvent.type == "log")).scalars()]
    db.close()
    assert any("云端模型不可达，已改用本地文本模型" in m for m in logs)
    # 合成是 3 路并发：两节的云端调用可能同时越过熔断检查，日志里不保证出现「熔断」字样。
    # 熔断状态由下方 routing-status 断言直接验证，不依赖日志文本。

    status = c.get("/api/settings/routing-status").json()
    assert status["routing_mode"] == "hybrid" and status["fallback"]["recent"] >= 3
    assert status["cloud"]["break_open"]


def test_local_only_build_fails_loudly_without_ollama(isolated_app, tmp_path, monkeypatch):
    """纯本地档但 Ollama 没起：任务以可读原因结束（界面不崩、不假成功）。"""
    c, S = isolated_app
    monkeypatch.setattr(llm, "_BACKOFF", (0, 0, 0))
    monkeypatch.setattr("app.pipeline.runner.renderer.render_slides", lambda *a, **k: None)
    r = c.put("/api/settings", json={"routing_mode": "local_only", "deidentify": True, "decay_days": None})
    assert r.status_code == 200 and r.json()["routing_mode"] == "local_only"
    _, job_id = _upload(c, tmp_path)

    job = _wait_job(c, job_id)
    assert job["status"] == "error" and "Ollama 未运行" in job["error"]
    assert "路由档位" in job["error"]


def test_routing_status_endpoint(isolated_app):
    c, _ = isolated_app
    body = c.get("/api/settings/routing-status").json()
    assert body["routing_mode"] == "hybrid"  # 未设置时的默认档位
    assert body["fallback"] == {"recent": 0, "last": None}
    assert body["cloud"]["break_open"] is False
