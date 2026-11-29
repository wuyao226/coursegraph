"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import {
  api,
  MASTERY_BG,
  MASTERY_LABEL,
  type Mastery,
  type MasteryCounts,
  type SectionStat,
} from "@/lib/api";
import { CourseNav } from "@/components/CourseNav";
import { CoursePageShell } from "@/components/CoursePageShell";
import { EmptyHint, ErrorNotice, Skeleton } from "@/components/Feedback";
import { MasteryDot } from "@/components/MasteryBadge";
import { MasteryCurve } from "@/components/MasteryCurve";
import { TopBar } from "@/components/TopBar";
import { coursePath } from "@/lib/routes";

/** S4 学情统计（GUI §七）：指标卡 + 章节热力图（按节）+ 薄弱节点 Top + 掌握度曲线。 */

/** 四色堆叠顺序：绿 / 黄 / 红 / 灰 */
const BAR_ORDER: Mastery[] = ["mastered", "reviewing", "weak", "unseen"];

function ariaCounts(c: MasteryCounts): string {
  return BAR_ORDER.map((k) => `${MASTERY_LABEL[k]} ${c[k]}`).join("，");
}

export default function InsightsPage() {
  return (
    <CoursePageShell>
      {(id) => <InsightsInner id={id} />}
    </CoursePageShell>
  );
}

function InsightsInner({ id }: { id: string }) {
  const { data: courses } = useQuery({ queryKey: ["courses"], queryFn: api.listCourses });
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["insights", id],
    queryFn: () => api.insights(id),
    refetchInterval: 15000,
  });
  const course = courses?.find((c) => c.id === id);
  // 列表字段做空值保护：后端某项缺失时降级为空列表，而不是整页报错
  const sections = data?.sections ?? [];
  const weakTop = data?.weak_top ?? [];
  const curve = data?.curve ?? [];

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar courseId={id} backHref={coursePath(id, "study")} />
      <main className="mx-auto w-full max-w-4xl flex-1 p-4 sm:p-6">
        <CourseNav courseId={id} current="insights" />
        <h1 className="mb-4 text-xl font-semibold">学情统计 · {course?.name ?? "…"}</h1>

        {isLoading ? (
          <div className="space-y-4" aria-busy aria-label="学情统计加载中">
            <span className="sr-only">加载中…</span>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-[104px] rounded-xl" />
              ))}
            </div>
            <Skeleton className="h-48 rounded-xl" />
            <Skeleton className="h-32 rounded-xl" />
            <Skeleton className="h-64 rounded-xl" />
          </div>
        ) : !data ? (
          // 首次加载失败：就地提示 + 重试（不弹阻断式弹窗）
          <ErrorNotice message={`学情统计加载失败：${error?.message ?? "未知错误"}`} onRetry={() => refetch()} />
        ) : data.total_points === 0 ? (
          <EmptyHint
            action={
              <Link
                href={coursePath(id, "ingest")}
                className="rounded bg-brand px-4 py-2 text-sm text-white hover:bg-brand-deep"
              >
                去上传课件建库
              </Link>
            }
          >
            <p className="text-4xl" aria-hidden>
              📊
            </p>
            <p>本课程还没有知识点，先上传课件建库，学情统计才会生成</p>
          </EmptyHint>
        ) : (
          <div className="space-y-4">
            {/* 已有数据但后台刷新失败：保留旧数据并轻提示 */}
            {isError ? <p className="text-xs text-muted">⚠ 自动刷新失败，当前显示的是上次数据</p> : null}

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Metric
                label="总掌握度"
                value={data.mastery_percent}
                unit="%"
                sub={`已掌握 ${data.counts.mastered} / ${data.total_points} 个知识点`}
              />
              <Metric
                label="学习连续"
                value={data.streak_days}
                unit="天"
                sub={data.streak_days > 0 ? "保持节奏，今天也抽查一次吧" : "今天抽查一次即可开始连续记录"}
              />
              <Metric
                label="本周抽查"
                value={data.week_quizzes}
                unit="次"
                sub={`累计抽查 ${data.total_quizzes} 次`}
              />
            </div>

            <section className="rounded-xl border border-line bg-surface p-4 sm:p-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-medium">章节掌握度热力图（按节）</h2>
                <CountChips counts={null} />
              </div>
              <Heatmap sections={sections} />
            </section>

            <section className="rounded-xl border border-line bg-surface p-4 sm:p-5">
              <h2 className="mb-3 text-sm font-medium">薄弱节点 Top</h2>
              {weakTop.length === 0 ? (
                <EmptyHint>
                  {data.total_quizzes === 0
                    ? "还没有抽查记录，去学习工作台完成第一次抽查"
                    : "暂无非绿节点，全部已掌握 🎉"}
                </EmptyHint>
              ) : (
                <ul className="space-y-2">
                  {weakTop.map((w, i) => (
                    <li
                      key={w.node_id}
                      className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-lg border border-line bg-surface p-3"
                    >
                      <span className="w-5 text-right text-xs text-muted tabular-nums">{i + 1}</span>
                      <span className="inline-flex items-center gap-1.5 text-sm">
                        <MasteryDot state={w.state} decorative />
                        {MASTERY_LABEL[w.state]}
                      </span>
                      <span className="font-medium">{w.title}</span>
                      {w.priority === 1 ? (
                        <span className="rounded border border-exam/40 bg-exam/10 px-1.5 py-0.5 text-xs text-exam">
                          🏷 高频考点
                        </span>
                      ) : null}
                      <span className="text-xs text-muted">📎 {w.sources_rendered || "无溯源"}</span>
                      <span className="text-xs text-muted">{w.section_title}</span>
                      <Link
                        href={coursePath(id, "study", { node: w.node_id })}
                        className="ml-auto rounded border border-brand px-2.5 py-1 text-xs text-brand transition-colors hover:bg-brand hover:text-white"
                      >
                        去抽查
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className="rounded-xl border border-line bg-surface p-4 sm:p-5">
              <h2 className="mb-3 text-sm font-medium">掌握度曲线</h2>
              {curve.length === 0 ? (
                <EmptyHint>完成第一次抽查后生成曲线</EmptyHint>
              ) : (
                <MasteryCurve curve={curve} />
              )}
            </section>
          </div>
        )}
      </main>
    </div>
  );
}

function Metric({ label, value, unit, sub }: { label: string; value: number; unit: string; sub: string }) {
  return (
    <div className="rounded-xl border border-line bg-surface p-4">
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums">
        {value}
        <span className="ml-1 text-sm font-normal text-muted">{unit}</span>
      </p>
      <p className="mt-1 text-xs text-muted">{sub}</p>
    </div>
  );
}

/** 四色计数（传 null 时作图例，只显示色点 + 文字，保证色盲可辨）。 */
function CountChips({ counts, className }: { counts: MasteryCounts | null; className?: string }) {
  return (
    <span className={`flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted ${className ?? ""}`}>
      {BAR_ORDER.map((k) => (
        <span key={k} className="inline-flex items-center gap-1 whitespace-nowrap">
          <MasteryDot state={k} size={7} decorative />
          {MASTERY_LABEL[k]}
          {counts ? ` ${counts[k]}` : ""}
        </span>
      ))}
    </span>
  );
}

function StackedBar({ counts, total, title }: { counts: MasteryCounts; total: number; title: string }) {
  const parts = total > 0 ? BAR_ORDER.filter((k) => counts[k] > 0) : [];
  return (
    <div
      className={`flex h-2.5 w-full overflow-hidden rounded ${total > 0 ? "bg-m-gray/20" : "bg-m-gray/30"}`}
      role="img"
      aria-label={total > 0 ? `${title}：${ariaCounts(counts)}` : `${title}：暂无知识点`}
    >
      {parts.map((k) => (
        <span
          key={k}
          className={`h-full transition-all duration-500 ${MASTERY_BG[k]}`}
          style={{ width: `${(counts[k] / total) * 100}%` }}
        />
      ))}
    </div>
  );
}

function Heatmap({ sections }: { sections: SectionStat[] }) {
  if (sections.length === 0) return <EmptyHint>暂无章节数据</EmptyHint>;

  // 按章分组（sections 已按目录顺序返回，相邻同章归为一组）
  const groups: { chapter: string; rows: SectionStat[] }[] = [];
  for (const s of sections) {
    const g = groups[groups.length - 1];
    if (g && g.chapter === s.chapter) g.rows.push(s);
    else groups.push({ chapter: s.chapter, rows: [s] });
  }

  return (
    <div>
      {groups.map((g, gi) => (
        <div key={`${g.chapter}-${gi}`} className="mb-3 last:mb-0">
          <h3 className="mb-1 text-xs font-medium text-muted">{g.chapter || "未分章"}</h3>
          <ul>
            {g.rows.map((s) => (
              <li
                key={s.id}
                className="border-b border-line py-2.5 last:border-b-0 sm:grid sm:grid-cols-[9rem_minmax(0,1fr)_auto] sm:items-center sm:gap-3"
              >
                <div className="truncate text-sm" title={s.title}>
                  {s.title}
                </div>
                <div className="mt-1.5 flex items-center gap-2 sm:mt-0">
                  <StackedBar counts={s.counts} total={s.total} title={s.title} />
                  <span className="w-10 shrink-0 text-right text-sm text-muted tabular-nums">
                    {s.total > 0 ? `${s.percent}%` : "—"}
                  </span>
                </div>
                <CountChips counts={s.counts} className="mt-1.5 sm:mt-0 sm:justify-end" />
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}
