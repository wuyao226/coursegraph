"use client";

import { useState } from "react";

/**
 * 📎 溯源标签：默认收起为一个图钉，hover/点击展开纯来源（红线3）。
 * 传入 onClick 时，点击在原有展开/收起之外同时触发回调（如打开「教材原文」）。
 */
export function SourceTag({ rendered, onClick }: { rendered: string; onClick?: () => void }) {
  const [open, setOpen] = useState(false);
  if (!rendered) return null;
  return (
    <span className="inline-flex items-center gap-1">
      <button
        type="button"
        onMouseEnter={() => setOpen(true)}
        onMouseLeave={() => setOpen(false)}
        onClick={() => {
          setOpen((v) => !v);
          onClick?.();
        }}
        aria-expanded={open}
        title={onClick ? `${rendered}（点击查看教材原文）` : rendered}
        className="rounded border border-line px-1.5 py-0.5 text-xs text-muted transition-colors hover:border-brand hover:text-brand"
      >
        📎 {open ? rendered : "溯源"}
      </button>
    </span>
  );
}
