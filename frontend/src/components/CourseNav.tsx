"use client";

import Link from "next/link";
import { coursePath } from "@/lib/routes";

/** 课程内页签（S3 学习 / S4 学情 / S5 急救）：当前页高亮，供学情与急救页复用。 */
const TABS = [
  { key: "study", label: "学习工作台", path: "study" },
  { key: "insights", label: "学情统计", path: "insights" },
  { key: "cram", label: "急救清单", path: "cram" },
] as const;

export function CourseNav({
  courseId,
  current,
}: {
  courseId: string;
  current: (typeof TABS)[number]["key"];
}) {
  return (
    <nav aria-label="课程页面" className="mb-4 flex flex-wrap gap-1 border-b border-line text-sm">
      {TABS.map((t) => {
        const active = t.key === current;
        return (
          <Link
            key={t.key}
            href={coursePath(courseId, t.path)}
            aria-current={active ? "page" : undefined}
            className={`-mb-px border-b-2 px-3 py-1.5 transition-colors ${
              active
                ? "border-brand font-medium text-brand"
                : "border-transparent text-muted hover:border-brand/40 hover:text-brand"
            }`}
          >
            {t.label}
          </Link>
        );
      })}
    </nav>
  );
}
