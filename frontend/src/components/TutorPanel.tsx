"use client";

import { useEffect, useRef, useState } from "react";
import { api, type NodeOut, type QuizAnswerOut } from "@/lib/api";
import { MasteryBadge } from "./MasteryBadge";
import { ScoreCard } from "./ScoreCard";

/** 右栏备考监督 Agent（GUI §六）：上下文卡 + 对话流 + 判分卡 + 输入区。 */

interface Msg {
  role: "assistant" | "user" | "judge" | "hint";
  content: string;
  judge?: QuizAnswerOut | null;
}

export function TutorPanel({
  node,
  onMasteryChanged,
}: {
  node: NodeOut | null;
  onMasteryChanged: () => void;
}) {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState<"" | "start" | "answer" | "hint">("");
  const [greenHint, setGreenHint] = useState("");
  const [error, setError] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    // 切换节点：重置会话
    setSessionId(null);
    setMsgs([]);
    setGreenHint("");
    setError("");
  }, [node?.id]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [msgs]);

  const start = async () => {
    if (!node) return;
    setBusy("start");
    setError("");
    try {
      const r = await api.quizStart(node.id);
      setSessionId(r.session_id);
      setMsgs([{ role: "assistant", content: r.question }]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy("");
    }
  };

  const submit = async () => {
    if (!sessionId || !input.trim() || busy) return;
    const text = input.trim();
    setInput("");
    setMsgs((m) => [...m, { role: "user", content: text }]);
    setBusy("answer");
    setError("");
    try {
      const r = await api.quizAnswer(sessionId, text);
      setMsgs((m) => [...m, { role: "judge", content: "", judge: r }]);
      if (r.judge.followup_question) {
        setMsgs((m) => [...m, { role: "assistant", content: r.judge.followup_question }]);
      }
      setGreenHint(r.green_hint);
      onMasteryChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy("");
    }
  };

  const hint = async () => {
    if (!sessionId || busy) return;
    setBusy("hint");
    setError("");
    try {
      const r = await api.quizHint(sessionId);
      setMsgs((m) => [...m, { role: "hint", content: r.hint }]);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy("");
    }
  };

  if (!node) {
    return (
      <div className="flex h-full items-center justify-center p-4 text-sm text-muted" id="tutor">
        选择知识点后发起抽查
      </div>
    );
  }

  // 可抽查的是知识点（point，以及旧课程里的 definition / steps / extension）；分类标签、图和结构层（章/节）不行
  const quizzable = node.kind !== "group" && node.kind !== "figure"
    && node.kind !== "section" && node.kind !== "chapter";

  return (
    <div className="flex h-full flex-col" id="tutor">
      {/* 当前节点上下文卡 */}
      <div className="border-b border-line px-3 py-2 text-sm">
        <div className="flex items-center gap-2">
          <span className="text-muted">当前节点</span>
          <span className="truncate font-medium">{node.title}</span>
          {node.mastery ? <MasteryBadge state={node.mastery} /> : null}
        </div>
        {node.priority === 1 ? <div className="text-xs text-exam">🏷 高频考点</div> : null}
        {greenHint ? <div className="text-xs text-muted">{greenHint}</div> : null}
      </div>

      {/* 对话流 */}
      <div className="flex-1 space-y-2 overflow-y-auto p-3 text-sm">
        {msgs.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 text-muted">
            {quizzable ? (
              <>
                <p className="text-center">备考监督 Agent 待命</p>
                <button
                  type="button"
                  onClick={start}
                  disabled={busy !== ""}
                  className="rounded bg-brand px-3 py-1.5 text-white hover:bg-brand-deep disabled:opacity-50"
                >
                  {busy === "start" ? "出题中…" : "开始抽查"}
                </button>
              </>
            ) : (
              // 分类标签只负责分组、图节点只是图：都不是可抽查的知识点（后端同样会拒绝）
              <p className="text-center">
                {node.kind === "figure" ? "图节点不抽查" : "分类标签不抽查"}
                <br />
                请在左侧选择它下面的一个知识点
              </p>
            )}
          </div>
        ) : null}
        {msgs.map((m, i) => {
          if (m.role === "judge" && m.judge) {
            return <ScoreCard key={i} judge={m.judge.judge} total={m.judge.total} />;
          }
          if (m.role === "hint") {
            return (
              <p key={i} className="rounded border border-m-amber/30 bg-m-amber/10 p-2 text-xs text-m-amber">
                {m.content}
              </p>
            );
          }
          const isUser = m.role === "user";
          return (
            <p
              key={i}
              className={`max-w-[92%] rounded-lg px-2.5 py-1.5 leading-relaxed ${
                isUser ? "ml-auto bg-brand text-white" : "bg-bg"
              }`}
            >
              <span className="mr-1" aria-hidden>
                {isUser ? "🧑" : "🤖"}
              </span>
              {m.content}
            </p>
          );
        })}
        {busy === "answer" ? <p className="text-xs text-muted">🤖 判分中…</p> : null}
        <div ref={bottomRef} />
      </div>

      {error ? (
        <p className="border-t border-m-red/30 bg-m-red/10 px-3 py-1 text-xs text-m-red">{error}</p>
      ) : null}

      {/* 输入区 */}
      <div className="border-t border-line p-2">
        <div className="flex items-end gap-2">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                submit();
              }
            }}
            placeholder={sessionId ? "输入回答…（Ctrl+Enter 提交）" : "先开始抽查"}
            disabled={!sessionId}
            rows={3}
            className="flex-1 resize-none rounded border border-line bg-surface px-2 py-1.5 text-sm outline-none focus:border-brand disabled:opacity-50"
          />
        </div>
        <div className="mt-1.5 flex gap-2">
          <button
            type="button"
            onClick={submit}
            disabled={!sessionId || !input.trim() || busy !== ""}
            className="rounded bg-brand px-3 py-1 text-sm text-white hover:bg-brand-deep disabled:opacity-50"
          >
            {busy === "answer" ? "判分中…" : "提交"}
          </button>
          <button
            type="button"
            onClick={hint}
            disabled={!sessionId || busy !== ""}
            className="rounded border border-line px-3 py-1 text-sm hover:border-brand hover:text-brand disabled:opacity-50"
          >
            💡 提示
          </button>
          <button
            type="button"
            onClick={start}
            disabled={busy !== ""}
            className="ml-auto rounded border border-line px-3 py-1 text-sm text-muted hover:border-brand hover:text-brand disabled:opacity-50"
          >
            再来一题
          </button>
        </div>
      </div>
    </div>
  );
}
