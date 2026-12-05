"use client";

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

/** 导出弹窗（GUI §5.4）：校验摘要 + 待确认节点处置 + XMind 使用引导。Esc / 关闭 / 点击遮罩关闭。 */
export function ExportDialog({
  courseId,
  open,
  onClose,
}: {
  courseId: string;
  open: boolean;
  onClose: () => void;
}) {
  // 纯净版：不带来源备注和掌握度标记，和手做的导图一个样子（页码溯源仍在 Web 里，不丢）
  const [clean, setClean] = useState(false);
  const { data: summary } = useQuery({
    queryKey: ["export-summary", courseId],
    queryFn: () => api.exportSummary(courseId),
    enabled: open,
  });
  const { data: courses } = useQuery({ queryKey: ["courses"], queryFn: api.listCourses });
  const course = courses?.find((c) => c.id === courseId);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;
  const hasPending = (summary?.pending ?? 0) > 0;

  return (
    <div
      className="fixed inset-0 z-30 flex items-center justify-center bg-black/40 p-4"
      role="dialog"
      aria-modal="true"
      aria-label="导出校验摘要"
      onClick={onClose}
    >
      <div
        className="w-full max-w-md rounded-xl border border-line bg-surface p-5 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <h3 className="mb-3 text-base font-semibold">导出校验摘要</h3>
        <ul className="mb-4 space-y-1 text-sm">
          <li>✓ 通过质量闸门：{summary?.passed ?? "…"} 个知识点</li>
          <li className={hasPending ? "text-m-amber" : ""}>
            ⚠ 待人工确认：{summary?.pending ?? "…"} 个
          </li>
        </ul>
        <label className="mb-4 flex items-start gap-2 text-sm">
          <input
            type="checkbox"
            checked={clean}
            onChange={(e) => setClean(e.target.checked)}
            className="mt-0.5"
          />
          <span>
            纯净版
            <span className="block text-xs text-muted">
              不带来源备注和掌握度标记，和手做的导图一个样子；待确认的节点不导出
            </span>
          </span>
        </label>
        {hasPending ? (
          <div className="mb-4 flex flex-col gap-2">
            {clean ? null : (
              <a
                href={api.exportUrl(courseId, "xmind", true)}
                className="rounded bg-brand px-3 py-2 text-center text-sm text-white hover:bg-brand-deep"
              >
                导出（待确认节点标 ⚠）
              </a>
            )}
            <a
              href={api.exportUrl(courseId, "xmind", false, clean)}
              className="rounded border border-line px-3 py-2 text-center text-sm hover:border-brand hover:text-brand"
            >
              导出（排除待确认节点）
            </a>
          </div>
        ) : (
          <a
            href={api.exportUrl(courseId, "xmind", true, clean)}
            className="mb-4 block rounded bg-brand px-3 py-2 text-center text-sm text-white hover:bg-brand-deep"
          >
            {clean ? "⬇ 下载纯净版 .xmind" : "⬇ 下载 .xmind"}
          </a>
        )}
        <div className="mb-4 flex gap-2 text-sm">
          <a
            href={api.exportUrl(courseId, "markdown")}
            className="flex-1 rounded border border-line px-3 py-1.5 text-center hover:border-brand hover:text-brand"
          >
            .md
          </a>
          <a
            href={api.exportUrl(courseId, "opml")}
            className="flex-1 rounded border border-line px-3 py-1.5 text-center hover:border-brand hover:text-brand"
          >
            .opml
          </a>
        </div>
        <p className="rounded bg-bg p-2.5 text-xs leading-relaxed text-muted">
          已下载「{course?.name ?? "课程"}」快照。用 XMind 打开即可浏览/标注；
          {clean
            ? "纯净版不带来源备注与掌握度标记；页码和掌握度仍在网页里，随时可以再导出带标记的版本。"
            : "掌握度以 Web 为准（红黄绿已烘焙为标记），复习后重新导出可刷新导图颜色。"}
        </p>
        <button
          type="button"
          onClick={onClose}
          className="mt-3 w-full rounded border border-line px-3 py-1.5 text-sm text-muted hover:border-brand hover:text-brand"
        >
          关闭
        </button>
      </div>
    </div>
  );
}
