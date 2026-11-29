"use client";

/** 非阻断式反馈（GUI §十三）：骨架屏 + 就地错误条，不使用阻断式弹窗。 */

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={`animate-pulse rounded bg-m-gray/20 ${className ?? ""}`} />;
}

/** 列表空态（GUI §十三）：虚线框 + 引导文案，可选主行动。 */
export function EmptyHint({
  children,
  action,
}: {
  children: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed border-line px-4 py-10 text-center text-sm text-muted">
      {children}
      {action}
    </div>
  );
}

export function ErrorNotice({
  message,
  onRetry,
  className,
}: {
  message: string;
  /** 传入则显示「重试」按钮。 */
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div
      role="alert"
      className={`flex flex-wrap items-center gap-2 rounded border border-m-red/30 bg-m-red/10 px-3 py-2 text-sm text-m-red ${
        className ?? ""
      }`}
    >
      <span aria-hidden>⚠</span>
      <span className="min-w-0 flex-1">{message}</span>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="rounded border border-m-red/40 px-2 py-0.5 text-xs hover:bg-m-red/10"
        >
          重试
        </button>
      ) : null}
    </div>
  );
}
