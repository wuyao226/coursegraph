"use client";

import type { AlignmentEvent, Stage } from "@/lib/api";

/** 建库进度流（GUI §4.2）：六阶段进度条 + 实时对齐流。 */
const STATUS_ICON: Record<string, string> = {
  pending: "░",
  running: "◐",
  done: "✓",
  error: "✗",
};

function Bar({ percent, status }: { percent: number; status: string }) {
  const color = status === "done" ? "bg-m-green" : status === "error" ? "bg-m-red" : "bg-brand";
  return (
    <div className="h-1.5 flex-1 overflow-hidden rounded bg-m-gray/20">
      <div className={`h-full rounded ${color} transition-all duration-500`} style={{ width: `${status === "done" ? 100 : percent}%` }} />
    </div>
  );
}

export function ProgressStream({
  stages,
  alignments,
  logs,
}: {
  stages: Stage[];
  alignments: AlignmentEvent[];
  logs: string[];
}) {
  return (
    <div className="flex flex-col gap-4">
      <ol className="flex flex-col gap-2" aria-label="建库六阶段">
        {stages.map((s, i) => (
          <li key={s.key} className="flex items-center gap-3 text-sm">
            <span className="w-4 text-center" aria-hidden>
              {STATUS_ICON[s.status] ?? "·"}
            </span>
            <span className="w-20 shrink-0">
              {i + 1} {s.label}
            </span>
            <Bar percent={s.percent} status={s.status} />
            <span className="w-44 shrink-0 text-right text-xs text-muted">{s.detail}</span>
          </li>
        ))}
      </ol>

      {alignments.length > 0 ? (
        <div>
          <h4 className="mb-1 text-sm font-medium">实时对齐</h4>
          <ul className="max-h-48 space-y-1 overflow-y-auto rounded border border-line bg-bg p-2 text-xs">
            {alignments.map((a, i) => (
              <li key={i} className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{a.section}</span>
                {a.ppt || a.textbook ? (
                  <span className="text-muted">
                    {a.ppt}
                    {a.ppt && a.textbook ? " ↔ " : ""}
                    {a.textbook}
                  </span>
                ) : null}
                <span
                  className={
                    a.status === "aligned"
                      ? "text-m-green"
                      : a.status === "repair"
                        ? "text-m-amber"
                        : a.status === "single"
                          ? "text-muted"
                          : "text-m-red"
                  }
                >
                  {a.status === "aligned"
                    ? "✓ 已对齐"
                    : a.status === "repair"
                      ? "⚠ 回炉修复"
                      : a.status === "single"
                        ? "✓ 单源模式"
                        : "✗ 待人工确认"}
                  {a.detail ? ` · ${a.detail}` : ""}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {logs.length > 0 ? (
        <ul className="space-y-0.5 text-xs text-muted" aria-label="日志">
          {logs.slice(-5).map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
