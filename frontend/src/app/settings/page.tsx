"use client";

import { useEffect, useLayoutEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { TopBar } from "@/components/TopBar";

/** S7 设置中心（GUI §十）：三档路由 + 按角色模型 + 敏感内容处理 + 连通测试。 */

const ROUTINGS: { key: string; label: string; desc: string }[] = [
  { key: "cloud_first", label: "云端优先", desc: "图像与文本均走云端，最快，需联网" },
  { key: "hybrid", label: "混合", desc: "图像本地 VLM · 文本云端，医学课推荐，隐私优先（默认）" },
  { key: "local_only", label: "纯本地", desc: "全部本地（Ollama），完全离线，最高隐私，较慢" },
];

export default function SettingsPage() {
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: ["settings"], queryFn: api.getSettings });
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [strong, setStrong] = useState("");
  const [flash, setFlash] = useState("");
  const [vision, setVision] = useState("");
  const [routing, setRouting] = useState("cloud_first");
  const [vlmUrl, setVlmUrl] = useState("");
  const [vlmModel, setVlmModel] = useState("");
  const [textModel, setTextModel] = useState("");
  const [deid, setDeid] = useState(true);
  // 遗忘衰减天数（decay_days）：0 = 关闭，默认 7。输入框按字符串保存，保存时再转整数。
  const [decayDays, setDecayDays] = useState("7");
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<{ cloud?: string; local?: string }>({});

  useEffect(() => {
    if (data) {
      setBaseUrl(data.base_url || data.effective.base_url);
      setStrong(data.model_strong || data.effective.model_strong);
      setFlash(data.model_flash || data.effective.model_flash);
      setVision(data.model_vision || data.effective.model_vision);
      setRouting(data.routing_mode);
      setVlmUrl(data.local_vlm_url || data.effective.local_vlm_url);
      setVlmModel(data.local_vlm_model || data.effective.local_vlm_model);
      setTextModel(data.local_text_model || data.effective.local_text_model);
      setDeid(data.deidentify);
      setDecayDays(String(data.decay_days ?? 7));
    }
  }, [data]);

  const decayNum = Number(decayDays);
  const decayValid = decayDays.trim() !== "" && Number.isInteger(decayNum) && decayNum >= 0;

  // 页面被 <Activity> 隐藏时清掉过期的保存提示，返回时不残留上次的成功/失败文案
  useLayoutEffect(
    () => () => {
      setSaveError("");
      setSaved(false);
    },
    []
  );

  const save = async () => {
    setSaving(true);
    setSaveError("");
    try {
      await api.putSettings({
        base_url: baseUrl,
        api_key: apiKey,
        model_strong: strong,
        model_flash: flash,
        model_vision: vision,
        routing_mode: routing,
        local_vlm_url: vlmUrl,
        local_vlm_model: vlmModel,
        local_text_model: textModel,
        deidentify: deid,
        decay_days: decayNum,
      });
      setApiKey("");
      setSaved(true);
      qc.invalidateQueries({ queryKey: ["settings"] });
      setTimeout(() => setSaved(false), 2000);
    } catch (e) {
      // 就地显示失败原因（含后端 detail），不弹阻断式弹窗
      setSaveError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    setTesting(true);
    setTestResult({});
    try {
      const r = await api.testSettings();
      setTestResult({ cloud: r.cloud.message, local: r.local.message });
    } catch (e) {
      setTestResult({ cloud: e instanceof Error ? e.message : String(e) });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar backHref="/" />
      <main className="mx-auto w-full max-w-2xl flex-1 space-y-6 p-6">
        <div>
          <h1 className="mb-1 text-xl font-semibold">设置</h1>
          <p className="text-sm text-muted">模型路由与按角色配置（GUI §十）</p>
        </div>

        {/* 三档路由 */}
        <section className="rounded-xl border border-line bg-surface p-5">
          <h2 className="mb-3 text-sm font-medium">模型路由</h2>
          <div className="space-y-2">
            {ROUTINGS.map((r) => (
              <label
                key={r.key}
                className={`flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm transition-colors ${
                  routing === r.key ? "border-brand bg-brand/5" : "border-line hover:border-brand/40"
                }`}
              >
                <input
                  type="radio"
                  name="routing"
                  className="mt-1"
                  checked={routing === r.key}
                  onChange={() => setRouting(r.key)}
                />
                <span>
                  <span className="font-medium">
                    {r.label}
                    {r.key === "hybrid" ? "（默认 · 医学课推荐）" : ""}
                  </span>
                  <span className="block text-xs text-muted">{r.desc}</span>
                </span>
              </label>
            ))}
          </div>
          <p className="mt-3 rounded bg-bg p-2 text-xs text-muted">
            ℹ 敏感 slide 本地兜底始终开启，不受此开关影响（预筛命中 → 不出本机 →
            本地 VLM → 文本降级 → 人工队列）
          </p>
        </section>

        {/* 云端模型 */}
        <section className="space-y-4 rounded-xl border border-line bg-surface p-5">
          <h2 className="text-sm font-medium">云端模型（OpenAI 兼容 · 默认智谱 GLM）</h2>
          <label className="flex flex-col gap-1 text-sm">
            API Base URL
            <input
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="https://open.bigmodel.cn/api/paas/v4"
              className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand"
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            API Key{data?.api_key_set ? "（已配置，留空保持不变）" : ""}
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={data?.api_key_set ? "********" : "sk-…"}
              className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand"
            />
          </label>
          <div className="grid grid-cols-3 gap-4">
            <label className="flex flex-col gap-1 text-sm">
              强模型
              <input value={strong} onChange={(e) => setStrong(e.target.value)} placeholder="glm-4.6"
                className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand" />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              Flash 模型
              <input value={flash} onChange={(e) => setFlash(e.target.value)} placeholder="glm-4.5-flash"
                className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand" />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              云端 VLM
              <input value={vision} onChange={(e) => setVision(e.target.value)} placeholder="glm-4.5v"
                className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand" />
            </label>
          </div>
        </section>

        {/* 本地模型（Ollama） */}
        <section className="space-y-4 rounded-xl border border-line bg-surface p-5">
          <h2 className="text-sm font-medium">本地模型（Ollama · 敏感兜底 / 混合与纯本地图像路由）</h2>
          <label className="flex flex-col gap-1 text-sm">
            Ollama 地址
            <input
              value={vlmUrl}
              onChange={(e) => setVlmUrl(e.target.value)}
              placeholder="http://127.0.0.1:11434"
              className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand"
            />
          </label>
          <div className="grid grid-cols-2 gap-4">
            <label className="flex flex-col gap-1 text-sm">
              本地 VLM（图像）
              <input value={vlmModel} onChange={(e) => setVlmModel(e.target.value)} placeholder="qwen2.5vl:7b"
                className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand" />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              本地文本（纯本地档）
              <input value={textModel} onChange={(e) => setTextModel(e.target.value)} placeholder="qwen2.5:7b"
                className="rounded border border-line px-2 py-1.5 outline-none focus:border-brand" />
            </label>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={deid} onChange={(e) => setDeid(e.target.checked)} />
            本地脱敏（预筛命中页：人脸打码 + 剥离元数据）
          </label>
          <p className="text-xs text-muted">
            建议量化版：Qwen2.5-VL-7B（INT4 ≈ 5.5GB，8G 显存可跑）；
            未运行 Ollama 时敏感页自动退至纯文本降级，流水线不中断。
          </p>
        </section>

        {/* 伴学设置：遗忘衰减 */}
        <section className="rounded-xl border border-line bg-surface p-5">
          <h2 className="mb-3 text-sm font-medium">伴学设置</h2>
          <label className="flex flex-col gap-1 text-sm">
            遗忘衰减天数
            <input
              type="number"
              min={0}
              step={1}
              inputMode="numeric"
              value={decayDays}
              onChange={(e) => setDecayDays(e.target.value)}
              aria-invalid={!decayValid}
              aria-describedby="decay-days-help"
              className="w-32 rounded border border-line px-2 py-1.5 outline-none focus:border-brand"
            />
          </label>
          <p
            id="decay-days-help"
            className={`mt-2 text-xs ${decayValid ? "text-muted" : "text-m-red"}`}
          >
            {decayValid
              ? decayNum > 0
                ? `已掌握节点超过 ${decayNum} 天未复习，自动降为待巩固`
                : "已关闭：已掌握节点不会因久未复习自动降级（0 = 关闭，默认 7）"
              : "请输入 0 或正整数（0 = 关闭，默认 7）"}
          </p>
        </section>

        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={save}
            disabled={saving || !decayValid}
            className="rounded bg-brand px-4 py-1.5 text-sm text-white hover:bg-brand-deep disabled:opacity-50"
          >
            {saving ? "保存中…" : "保存"}
          </button>
          <button
            type="button"
            onClick={test}
            disabled={testing}
            className="rounded border border-line px-4 py-1.5 text-sm hover:border-brand hover:text-brand disabled:opacity-50"
          >
            {testing ? "测试中…" : "测试连通（云端 + 本地）"}
          </button>
          {saved ? <span className="text-sm text-m-green">已保存 ✓</span> : null}
        </div>
        {saveError ? (
          <p role="alert" className="text-sm text-m-red">
            保存失败：{saveError}
          </p>
        ) : null}
        {testResult.cloud ? (
          <p className="text-sm text-muted">云端：{testResult.cloud}</p>
        ) : null}
        {testResult.local ? (
          <p className="text-sm text-muted">本地：{testResult.local}</p>
        ) : null}

        <p className="text-xs text-muted">
          隐私 · 仅限个人学习辅助使用 · 资料私有隔离 · 医学影像不出本机
        </p>
      </main>
    </div>
  );
}
