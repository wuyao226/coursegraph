"use client";

import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  api,
  TEXTBOOK_PAGE_LIMIT,
  textbookPagesOf,
  type NodeOut,
  type SourceRefOut,
} from "@/lib/api";
import { ErrorNotice, Skeleton } from "./Feedback";

/** 教材来源之外的来源，在抽屉顶部用一行说明（如「来源：PPT P5」）。 */
function otherSourcesLine(sources: SourceRefOut[]): string {
  const parts: string[] = [];
  for (const s of sources ?? []) {
    if (s.type === "ppt" && s.ppt_page) parts.push(`PPT P${s.ppt_page}`);
    else if (s.type === "audio") parts.push(`录音 ${s.time ?? ""}`.trim());
    else if (s.type === "exam") parts.push(s.label ?? "期末重点");
  }
  return parts.join(" | ");
}

const FOCUSABLE =
  'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * 「教材原文」右侧抽屉（GUI §5.3 红线3：溯源点击跳原文）。
 * 取节点 sources 中 textbook 的页码范围，逐页显示「教材 P214」小标题与正文；Esc / ✕ / 点击遮罩关闭。
 */
export function TextbookDrawer({
  courseId,
  node,
  onClose,
}: {
  courseId: string;
  /** 为 null 时关闭。 */
  node: NodeOut | null;
  onClose: () => void;
}) {
  const open = node !== null;
  const pages = textbookPagesOf(node?.sources);
  const pagesKey = pages.join(",");
  const closeRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLElement>(null);

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["textbook-pages", courseId, pagesKey],
    queryFn: () => api.textbookPages(courseId, pagesKey),
    enabled: open && pages.length > 0,
  });

  // 打开时聚焦关闭按钮；Esc 关闭；Tab 在抽屉内循环；关闭后焦点还给触发元素
  useEffect(() => {
    if (!open) return;
    const prev = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeRef.current?.focus();
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      if (e.key !== "Tab" || !panelRef.current) return;
      const items = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (el) => el.offsetParent !== null
      );
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || !panelRef.current.contains(active))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !panelRef.current.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      prev?.focus();
    };
  }, [open, onClose]);

  if (!node) return null;

  const others = otherSourcesLine(node.sources ?? []);

  return (
    <div
      className="fixed inset-0 z-30 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-labelledby="textbook-drawer-title"
    >
      {/* 遮罩：鼠标点击关闭（键盘用户用 Esc / 关闭按钮） */}
      <div className="absolute inset-0 bg-black/40" onClick={onClose} aria-hidden />
      <aside
        ref={panelRef}
        className="relative flex h-full w-full max-w-lg flex-col border-l border-line bg-surface shadow-xl"
      >
        <header className="flex items-start gap-3 border-b border-line px-4 py-3">
          <div className="min-w-0 flex-1">
            <h2 id="textbook-drawer-title" className="text-base font-semibold">
              教材原文
            </h2>
            <p className="truncate text-xs text-muted" title={node.title}>
              {node.title}
            </p>
          </div>
          <button
            ref={closeRef}
            type="button"
            onClick={onClose}
            className="shrink-0 rounded border border-line px-2.5 py-1 text-sm text-muted hover:border-brand hover:text-brand"
          >
            ✕ 关闭
          </button>
        </header>

        <div className="flex-1 overflow-y-auto px-4 py-3">
          {others ? <p className="mb-3 text-xs text-muted">来源：{others}</p> : null}

          {pages.length === 0 ? (
            <p className="rounded bg-bg p-3 text-sm text-muted">📎 该节点无教材溯源</p>
          ) : isLoading ? (
            <div className="space-y-4" aria-busy aria-label="教材原文加载中">
              <span className="sr-only">加载中…</span>
              {pages.map((p) => (
                <div key={p} className="space-y-2">
                  <Skeleton className="h-4 w-20" />
                  <Skeleton className="h-4 w-full" />
                  <Skeleton className="h-4 w-11/12" />
                  <Skeleton className="h-4 w-full" />
                  <Skeleton className="h-4 w-4/5" />
                </div>
              ))}
            </div>
          ) : isError ? (
            <ErrorNotice
              message={`教材原文加载失败：${error.message}`}
              onRetry={() => refetch()}
            />
          ) : (
            <>
              {pages.length >= TEXTBOOK_PAGE_LIMIT ? (
                <p className="mb-3 text-xs text-muted">
                  页码区间较大，仅显示前 {TEXTBOOK_PAGE_LIMIT} 页
                </p>
              ) : null}
              {(data?.pages ?? []).map((p) => (
                <section key={p.page} className="mb-5">
                  <h3 className="mb-1 text-xs font-medium text-brand">教材 P{p.page}</h3>
                  {/* 等宽行距，保留教材换行 */}
                  <p className="whitespace-pre-wrap text-sm leading-7 text-ink">
                    {p.text || "（本页暂无文本）"}
                  </p>
                </section>
              ))}
              {(data?.pages ?? []).length === 0 ? (
                <p className="rounded bg-bg p-3 text-sm text-muted">未找到对应页的教材文本</p>
              ) : null}
            </>
          )}
        </div>
      </aside>
    </div>
  );
}
