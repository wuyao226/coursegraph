"use client";

import { useRouter } from "next/navigation";
import { api, type CourseOut } from "@/lib/api";
import { MasteryDot } from "./MasteryBadge";
import { coursePath } from "@/lib/routes";

/** S1 课程卡：当前章节 + 掌握度条 + 四色计数（GUI §三）。样板课带标识，排在用户自己的课程之后。 */
export function CourseCard({ course }: { course: CourseOut }) {
  const router = useRouter();
  const c = course.stats.counts;
  const hasPoints = course.stats.total_points > 0;
  const items: [string, number][] = [
    ["🟢", c.mastered],
    ["🟡", c.reviewing],
    ["🔴", c.weak],
    ["⚪", c.unseen],
  ];
  const confirmText = course.is_sample
    ? `删除样板课「${course.name}」？（下次启动服务时会重新导入）`
    : `删除课程「${course.name}」及其全部数据？`;

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-line bg-surface p-4 shadow-sm">
      <div className="flex items-center justify-between gap-3">
        <h3 className="min-w-0 font-semibold">
          {course.name} {course.is_medical ? <span title="医学课">🩺</span> : null}
          {course.is_sample ? (
            <span
              title="样板课：随程序预置，建好库可直接学习"
              className="ml-2 rounded border border-brand/30 bg-brand/10 px-1.5 py-0.5 align-middle text-xs font-normal text-brand"
            >
              样板课
            </span>
          ) : null}
        </h3>
        <button
          type="button"
          aria-label={`删除 ${course.name}`}
          className="shrink-0 whitespace-nowrap text-xs text-muted hover:text-m-red"
          onClick={async () => {
            if (confirm(confirmText)) {
              await api.deleteCourse(course.id);
              router.refresh();
              location.reload();
            }
          }}
        >
          删除
        </button>
      </div>
      <p className="text-sm text-muted">{course.chapter || "尚未建库"}</p>
      <div>
        <div className="flex justify-between text-xs text-muted">
          <span>掌握度</span>
          <span>{course.stats.percent}%</span>
        </div>
        <div className="mt-1 h-2 overflow-hidden rounded bg-m-gray/20">
          <div className="h-full rounded bg-m-green transition-all" style={{ width: `${course.stats.percent}%` }} />
        </div>
      </div>
      <div className="flex gap-3 text-xs text-muted">
        {items.map(([icon, n]) => (
          <span key={icon}>{icon} {n}</span>
        ))}
      </div>
      <div className="mt-1 flex gap-2">
        <button
          type="button"
          className="rounded bg-brand px-3 py-1.5 text-sm text-white hover:bg-brand-deep"
          onClick={() =>
            router.push(hasPoints ? coursePath(course.id, "study") : coursePath(course.id, "ingest"))
          }
        >
          {hasPoints ? (course.is_sample ? "开始学习" : "继续学习") : "去建库"}
        </button>
        {hasPoints ? (
          <a
            href={api.exportUrl(course.id, "xmind")}
            className="rounded border border-line px-3 py-1.5 text-sm hover:border-brand hover:text-brand"
          >
            ⬇ XMind
          </a>
        ) : null}
      </div>
      {hasPoints ? (
        <p className="sr-only">
          最近学习状态：
          {c.mastered} 个已掌握<MasteryDot state="mastered" />
        </p>
      ) : null}
    </div>
  );
}
