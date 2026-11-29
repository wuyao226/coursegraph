"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  api,
  MASTERY_LABEL,
  type CramItem,
  type CramList,
  type CramState,
  type Mastery,
} from "@/lib/api";
import { CourseNav } from "@/components/CourseNav";
import { CoursePageShell } from "@/components/CoursePageShell";
import { EmptyHint, ErrorNotice, Skeleton } from "@/components/Feedback";
import { MasteryDot } from "@/components/MasteryBadge";
import { TopBar } from "@/components/TopBar";
import { coursePath } from "@/lib/routes";

/** S5 考前急救清单（GUI §八）：自动汇总所有非绿节点 + 筛选/排序 + 上次错因 + 导出。 */

type SortKey = "priority" | "recent";

/** 计数不受筛选影响（total = weak + reviewing），切换筛选时按钮数字保持稳定。 */
const FILTERS: { key: CramState; label: string; count: (d: CramList) => number }[] = [
  { key: "all", label: "全部", count: (d) => d.total },
  { key: "weak", label: "薄弱", count: (d) => d.weak },
  { key: "reviewing", label: "待巩固", count: (d) => d.reviewing },
];

/** 同为考点时，薄弱排在待巩固之前。 */
const STATE_RANK: Record<Mastery, number> = { weak: 0, reviewing: 1, mastered: 2, unseen: 3 };

function toTime(s: string | null): number {
  if (!s) return -1;
  // Python isoformat 可能带 6 位微秒且无时区：截到毫秒再比较，无法解析的排最后
  const t = Date.parse(s.replace(/(\.\d{3})\d+/, "$1"));
  return Number.isNaN(t) ? -1 : t;
}

/** 仅前端排序：考点优先级（高频先，同级薄弱先于待巩固）/ 最近作答（最近在前）。 */
function sortItems(items: CramItem[], sort: SortKey): CramItem[] {
  const out = [...items];
  if (sort === "recent") {
    out.sort((a, b) => toTime(b.updated_at) - toTime(a.updated_at) || b.priority - a.priority);
  } else {
    out.sort(
      (a, b) =>
        b.priority - a.priority ||
        STATE_RANK[a.state] - STATE_RANK[b.state] ||
        a.title.localeCompare(b.title, "zh")
    );
  }
  return out;
}

export default function CramPage() {
  return (
    <CoursePageShell>
      {(id) => <CramInner id={id} />}
    </CoursePageShell>
  );
}

function CramInner({ id }: { id: string }) {
  const [state, setState] = useState<CramState>("all");
  const [sort, setSort] = useState<SortKey>("priority");

  const { data: courses } = useQuery({ queryKey: ["courses"], queryFn: api.listCourses });
  const { data, isLoading, isError, error, refetch, isPlaceholderData } = useQuery({
    queryKey: ["cram", id, state],
    queryFn: () => api.cram(id, state),
    refetchInterval: 15000,
    // 切换筛选时先保留上一份列表（置灰），避免整屏闪回骨架
    placeholderData: keepPreviousData,
  });
  const course = courses?.find((c) => c.id === id);

  const items = useMemo(() => sortItems(data?.items ?? [], sort), [data, sort]);
  const exportable = !!data && (state === "all" ? data.total : data[state]) > 0;
  const noPoints = !!course && course.stats.total_points === 0;
  // 清单只收抽查过的薄弱（红）与待巩固（黄）节点；未学的（灰）不在其中，空态文案要把这件事说清楚
  const unseen = course?.stats.counts.unseen ?? 0;

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar courseId={id} backHref={coursePath(id, "study")} />
      <main className="mx-auto w-full max-w-4xl flex-1 p-4 sm:p-6">
        <CourseNav courseId={id} current="cram" />
        <h1 className="mb-4 text-xl font-semibold">
          考前急救清单 · 薄弱与待巩固节点 ({data?.total ?? "…"})
        </h1>

        {isLoading ? (
          <div className="space-y-3" aria-busy aria-label="急救清单加载中">
            <span className="sr-only">加载中…</span>
            <Skeleton className="h-9 w-80 max-w-full" />
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-36 rounded-xl" />
            ))}
          </div>
        ) : !data ? (
          <ErrorNotice message={`急救清单加载失败：${error?.message ?? "未知错误"}`} onRetry={() => refetch()} />
        ) : (
          <>
            {isError ? <p className="mb-3 text-xs text-muted">⚠ 自动刷新失败，当前显示的是上次数据</p> : null}

            <div className="mb-4 flex flex-wrap items-center gap-3">
              <div role="group" aria-label="按状态筛选" className="flex flex-wrap gap-1.5">
                {FILTERS.map((f) => {
                  const active = state === f.key;
                  return (
                    <button
                      key={f.key}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setState(f.key)}
                      className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 text-sm transition-colors ${
                        active
                          ? "border-brand bg-brand/10 font-medium text-brand-deep"
                          : "border-line text-muted hover:border-brand hover:text-brand"
                      }`}
                    >
                      {f.key !== "all" ? <MasteryDot state={f.key} decorative /> : null}
                      {f.label} {f.count(data)}
                    </button>
                  );
                })}
              </div>
              <label className="ml-auto flex items-center gap-1.5 text-sm text-muted">
                排序:
                <select
                  aria-label="排序方式"
                  value={sort}
                  onChange={(e) => setSort(e.target.value as SortKey)}
                  className="rounded border border-line bg-surface px-2 py-1 text-sm outline-none focus:border-brand"
                >
                  <option value="priority">考点优先级</option>
                  <option value="recent">最近作答</option>
                </select>
              </label>
            </div>

            {items.length === 0 ? (
              <EmptyHint>
                {noPoints ? (
                  <>
                    <p className="text-4xl" aria-hidden>
                      🚑
                    </p>
                    <p>本课程还没有知识点，先上传课件建库</p>
                    <Link
                      href={coursePath(id, "ingest")}
                      className="rounded bg-brand px-4 py-2 text-sm text-white hover:bg-brand-deep"
                    >
                      去上传课件建库
                    </Link>
                  </>
                ) : state === "all" && unseen > 0 ? (
                  // 列表为空不等于全部掌握：还有没抽查过的知识点
                  <>
                    <p className="text-4xl" aria-hidden>
                      📖
                    </p>
                    <p>没有薄弱或待巩固节点</p>
                    <p className="text-xs">
                      还有 {unseen} 个未学知识点尚未抽查。急救清单只收抽查过的薄弱与待巩固节点，
                      先去学习工作台完成第一轮抽查
                    </p>
                    <Link
                      href={coursePath(id, "study")}
                      className="rounded bg-brand px-4 py-2 text-sm text-white hover:bg-brand-deep"
                    >
                      去学习工作台
                    </Link>
                  </>
                ) : (
                  <>
                    <p className="text-4xl" aria-hidden>
                      🎉
                    </p>
                    <p>
                      {state === "weak"
                        ? "没有薄弱节点 🎉"
                        : state === "reviewing"
                          ? "没有待巩固节点 🎉"
                          : "全部已掌握 🎉"}
                    </p>
                    <p className="text-xs">没有需要急救的薄弱或待巩固节点，保持节奏继续巩固即可</p>
                  </>
                )}
              </EmptyHint>
            ) : (
              <ul className={`space-y-3 ${isPlaceholderData ? "opacity-60" : ""}`} aria-busy={isPlaceholderData}>
                {items.map((it) => (
                  <CramCard key={it.node_id} item={it} courseId={id} />
                ))}
              </ul>
            )}

            {data.total > 0 ? (
              <div className="mt-6 flex flex-wrap items-center gap-2 border-t border-line pt-4 text-sm">
                <span className="text-muted">导出：</span>
                {(["xmind", "pdf"] as const).map((fmt) =>
                  exportable ? (
                    <a
                      key={fmt}
                      href={api.cramExportUrl(id, fmt, state)}
                      className="rounded border border-line px-3 py-1.5 transition-colors hover:border-brand hover:text-brand"
                    >
                      {fmt === "xmind" ? ".xmind 精简导图" : "PDF 手册"}
                    </a>
                  ) : (
                    <span
                      key={fmt}
                      aria-disabled
                      title="当前筛选下没有可导出的节点"
                      className="cursor-not-allowed rounded border border-line px-3 py-1.5 text-muted opacity-50"
                    >
                      {fmt === "xmind" ? ".xmind 精简导图" : "PDF 手册"}
                    </span>
                  )
                )}
                {!exportable ? <span className="text-xs text-muted">当前筛选下没有可导出的节点</span> : null}
              </div>
            ) : null}
          </>
        )}
      </main>
    </div>
  );
}

function CramCard({ item, courseId }: { item: CramItem; courseId: string }) {
  const misses = (item.last_misses ?? []).slice(0, 2); // 只取前两条
  const hints = item.exam_hints ?? [];
  const hasError = misses.length > 0 || !!item.key_error_detail;

  return (
    <li className="rounded-xl border border-line bg-surface p-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <span className="inline-flex items-center gap-1.5 text-sm">
          <MasteryDot state={item.state} decorative />
          {MASTERY_LABEL[item.state]}
        </span>
        <h2 className="min-w-0 flex-1 basis-48 break-words font-medium">{item.title}</h2>
        {item.priority === 1 ? (
          <span className="rounded border border-exam/40 bg-exam/10 px-1.5 py-0.5 text-xs text-exam">
            🏷 高频考点
          </span>
        ) : null}
        <Link
          href={coursePath(courseId, "study", { node: item.node_id })}
          className="rounded bg-brand px-3 py-1 text-sm text-white hover:bg-brand-deep"
        >
          抽查
        </Link>
      </div>

      <p className="mt-1.5 text-xs text-muted">📎 {item.sources_rendered || "无溯源"}</p>
      <p className="mt-0.5 text-xs text-muted">
        所属：{item.chapter} › {item.section_title}
      </p>

      {item.last_question ? (
        <p className="mt-2 text-xs text-muted line-clamp-2">上次抽查：{item.last_question}</p>
      ) : null}

      {/* 上次错因：缺失要点（前两条）+ 关键错误（红色） */}
      <div className="mt-2 text-xs">
        <span className="text-muted">上次错因：</span>
        {!hasError ? (
          <span className="text-muted">
            {item.last_question ? "上次抽查未记录缺失要点" : "尚未抽查过，首次抽查后生成"}
          </span>
        ) : null}
        {misses.length > 0 ? (
          <ul className="mt-0.5 space-y-0.5">
            {misses.map((m, i) => (
              <li key={i}>✗ {m}</li>
            ))}
          </ul>
        ) : null}
        {item.key_error_detail ? (
          <p className="mt-0.5 text-m-red">✗ 关键错误：{item.key_error_detail}</p>
        ) : null}
      </div>

      {hints.length > 0 ? (
        <div className="mt-2 text-xs">
          <span className="text-muted">🎯 考点提示：</span>
          <ul className="mt-0.5 space-y-0.5">
            {hints.map((h, i) => (
              <li key={i}>· {h}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </li>
  );
}
