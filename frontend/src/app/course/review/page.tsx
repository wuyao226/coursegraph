"use client";

import { useState } from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ReviewItem } from "@/lib/api";
import { CoursePageShell } from "@/components/CoursePageShell";
import { TopBar } from "@/components/TopBar";
import { coursePath } from "@/lib/routes";

/** S6 敏感内容确认队列（GUI §九）：脱敏缩略图 + 失败原因 + 已提取文本 + 处理动作。 */
export default function ReviewPage() {
  return (
    <CoursePageShell>
      {(id) => <ReviewInner id={id} />}
    </CoursePageShell>
  );
}

function ReviewInner({ id }: { id: string }) {
  const qc = useQueryClient();
  const { data: items, isLoading } = useQuery({
    queryKey: ["review", id],
    queryFn: () => api.listReview(id),
  });
  const [captionDraft, setCaptionDraft] = useState<Record<number, string>>({});
  const [msg, setMsg] = useState("");

  const resolve = useMutation({
    mutationFn: (v: { sid: number; action: "caption" | "text_fallback" | "ignore"; caption?: string }) =>
      api.resolveReview(v.sid, v.action, v.caption ?? ""),
    onSuccess: (r, v) => {
      qc.invalidateQueries({ queryKey: ["review", id] });
      qc.invalidateQueries({ queryKey: ["review-count"] });
      qc.invalidateQueries({ queryKey: ["outline", id] });
      setMsg(
        v.action === "caption"
          ? `图注已写入 ${r.touched_nodes} 个节点`
          : v.action === "text_fallback"
            ? `已采用文本降级（清除 ${r.touched_nodes} 个待确认标记）`
            : "已忽略"
      );
      setTimeout(() => setMsg(""), 3000);
    },
  });

  const pending = (items ?? []).filter((i) => i.status === "pending");
  const resolved = (items ?? []).filter((i) => i.status === "resolved");

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar courseId={id} backHref={coursePath(id, "study")} />
      <main className="mx-auto w-full max-w-4xl flex-1 p-6">
        <nav className="mb-2 text-sm text-muted">
          <Link href={coursePath(id, "study")} className="hover:text-brand">
            学习工作台
          </Link>{" "}
          › 敏感内容确认队列
        </nav>
        <h1 className="mb-1 flex items-center gap-3 text-xl font-semibold">
          待人工确认 <span className="text-muted">({pending.length})</span>
          <span className="text-xs font-normal text-muted">🔒 影像仅本机显示，已脱敏 · 不出本机</span>
        </h1>
        {msg ? <p className="mb-3 text-sm text-m-green">{msg}</p> : null}

        {isLoading ? (
          <p className="text-sm text-muted">加载中…</p>
        ) : pending.length === 0 ? (
          <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed border-line py-12 text-muted">
            <p className="text-3xl" aria-hidden>✅</p>
            <p>没有待人工确认的敏感内容</p>
          </div>
        ) : (
          <ul className="space-y-4">
            {pending.map((s) => (
              <ReviewCard key={s.id} s={s} draft={captionDraft[s.id] ?? ""} setDraft={(v) => setCaptionDraft((d) => ({ ...d, [s.id]: v }))} onResolve={(action, caption) => resolve.mutate({ sid: s.id, action, caption })} busy={resolve.isPending} />
            ))}
          </ul>
        )}

        {resolved.length > 0 ? (
          <section className="mt-8">
            <h2 className="mb-2 text-sm font-medium text-muted">已处理（{resolved.length}）</h2>
            <ul className="space-y-1 text-sm text-muted">
              {resolved.map((s) => (
                <li key={s.id}>
                  P{s.page} · {s.resolution || "已处理"}
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </main>
    </div>
  );
}

function ReviewCard({
  s,
  draft,
  setDraft,
  onResolve,
  busy,
}: {
  s: ReviewItem;
  draft: string;
  setDraft: (v: string) => void;
  onResolve: (action: "caption" | "text_fallback" | "ignore", caption?: string) => void;
  busy: boolean;
}) {
  return (
    <li className="flex flex-col gap-3 rounded-xl border border-line bg-surface p-4 sm:flex-row">
      {s.has_thumb ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={s.thumb_url}
          alt={`第 ${s.page} 页脱敏缩略图`}
          className="h-40 w-56 shrink-0 rounded border border-line object-contain"
        />
      ) : (
        <div className="flex h-40 w-56 shrink-0 items-center justify-center rounded border border-dashed border-line text-xs text-muted">
          无缩略图（文本轨）
        </div>
      )}
      <div className="min-w-0 flex-1">
        <h3 className="mb-1 font-medium">PPT P{s.page}</h3>
        <p className="mb-1 text-xs text-m-amber">原因：{s.reason || "多通路失败"}</p>
        <p className="mb-2 line-clamp-3 text-xs text-muted">
          已提取文本：{s.extracted_text || "（无）"}
        </p>
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <input
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="手动补图注…"
            className="flex-1 rounded border border-line px-2 py-1 text-sm outline-none focus:border-brand"
          />
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy || !draft.trim()}
              onClick={() => onResolve("caption", draft.trim())}
              className="rounded bg-brand px-3 py-1 text-sm text-white hover:bg-brand-deep disabled:opacity-50"
            >
              补图注
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onResolve("text_fallback")}
              className="rounded border border-line px-3 py-1 text-sm hover:border-brand hover:text-brand disabled:opacity-50"
            >
              采用文本降级
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onResolve("ignore")}
              className="rounded border border-line px-3 py-1 text-sm text-muted hover:border-m-red hover:text-m-red disabled:opacity-50"
            >
              忽略
            </button>
          </div>
        </div>
        {s.route_trace.length > 0 ? (
          <details className="mt-2 text-xs text-muted">
            <summary className="cursor-pointer">路由轨迹（五层分流）</summary>
            <ul className="mt-1 space-y-0.5">
              {s.route_trace.map((t, i) => (
                <li key={i}>
                  L{t.layer ?? "-"} · {t.result}
                  {t.reason ? ` · ${t.reason}` : ""}
                  {t.error ? ` · ${t.error}` : ""}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </div>
    </li>
  );
}
