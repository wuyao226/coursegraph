"use client";

import { Suspense } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";

/**
 * 课程页外壳：Suspense 边界承接 useSearchParams（静态渲染的要求）。
 * 课程 id 来自查询参数 `?id=`（见 lib/routes.ts）——前端可以静态导出，桌面版 exe 里由后端直接托管。
 */
export function CoursePageShell({
  children,
}: {
  children: (id: string) => React.ReactNode;
}) {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-screen items-center justify-center text-sm text-muted">
          加载中…
        </div>
      }
    >
      <Inner>{children}</Inner>
    </Suspense>
  );
}

function Inner({ children }: { children: (id: string) => React.ReactNode }) {
  const id = useSearchParams().get("id") ?? "";
  if (!id) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-3 text-sm text-muted">
        <p>没有指定课程</p>
        <Link href="/" className="rounded bg-brand px-4 py-2 text-white hover:bg-brand-deep">
          返回课程列表
        </Link>
      </div>
    );
  }
  return <>{children(id)}</>;
}
