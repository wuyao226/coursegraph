"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { coursePath } from "@/lib/routes";

/** 本标签页访问过的路径（按顺序），用来判断「上一屏」是不是本应用内的页面。 */
const VISITED_KEY = "zhimai:visited-paths";

/** 全局顶栏（GUI §2.2）：品牌 · 课程切换 · 路由档位 · 🔔 待确认 · 设置。 */
const ROUTING_LABEL: Record<string, { text: string; cls: string }> = {
  cloud_first: { text: "云端优先", cls: "bg-blue-500" },
  hybrid: { text: "混合", cls: "bg-brand" },
  local_only: { text: "纯本地", cls: "bg-m-green" },
};
// 与后端未设置时的默认档位一致
const DEFAULT_ROUTING = "hybrid";

/** 降级事件里的角色名（后端内部键）→ 界面文案。 */
const ROLE_LABEL: Record<string, string> = {
  toc_extract: "目录提取",
  coarse_align: "目录对齐",
  section_synth: "按节合成",
  audit: "语义审计",
  audio_align: "录音对齐",
  exam_extract: "考点提炼",
  exam_match: "考点匹配",
  feynman_tutor: "出题",
  quiz_judge: "判分",
};

export function TopBar({ courseId, backHref }: { courseId?: string; backHref?: string }) {
  const router = useRouter();
  const pathname = usePathname();
  const visited = useRef<string[]>([]);
  const { data: courses } = useQuery({ queryKey: ["courses"], queryFn: api.listCourses });
  const { data: settings } = useQuery({ queryKey: ["settings"], queryFn: api.getSettings });
  const { data: badge } = useQuery({
    queryKey: ["review-count"],
    queryFn: api.reviewPendingCount,
    refetchInterval: 15000,
  });
  // 降级提示条（GUI §十三）：混合档下云端不可达、文本推理改走本地时出现。
  // 用独立的查询键，不与设置页共用的 ["settings"] 混用——那个查询一旦定时刷新，会把用户正在填的表单冲掉。
  const { data: routingStatus } = useQuery({
    queryKey: ["routing-status"],
    queryFn: api.routingStatus,
    refetchInterval: 15000,
  });
  const current = courses?.find((c) => c.id === courseId);
  const routing =
    ROUTING_LABEL[settings?.routing_mode ?? DEFAULT_ROUTING] ?? ROUTING_LABEL[DEFAULT_ROUTING];
  const last = routingStatus?.fallback.last;
  const degraded =
    routingStatus?.routing_mode === "hybrid" && (routingStatus.fallback.recent ?? 0) > 0;

  // 左上角返回键。不能无脑 history.back()：直接打开深链时上一屏是空白页（实测退到 about:blank）。
  // 只有本标签页内确实访问过上一屏（visited 里当前地址之前还有一条）才走历史返回；
  // 否则回到该页的父级：backHref（页面显式给）→ 本课程学习页 → 首页。
  // 记的是「路径 + 查询参数」：课程页的课程 id 在查询参数里，只看路径分不清是不是换了地方。
  const isHome = pathname === "/";
  useEffect(() => {
    try {
      const here = window.location.pathname + window.location.search;
      const arr: string[] = JSON.parse(sessionStorage.getItem(VISITED_KEY) || "[]");
      if (arr[arr.length - 1] !== here) arr.push(here);
      const trimmed = arr.slice(-50);
      sessionStorage.setItem(VISITED_KEY, JSON.stringify(trimmed));
      visited.current = trimmed;
    } catch {
      visited.current = [pathname];   // 隐私模式等读不到 sessionStorage：当作首次访问
    }
  }, [pathname]);

  const goBack = () => {
    if (visited.current.length >= 2) {
      router.back();
      return;
    }
    router.push(backHref ?? (courseId ? coursePath(courseId, "study") : "/"));
  };

  return (
    <>
      <header className="sticky top-0 z-20 flex h-12 items-center gap-3 border-b border-line bg-surface px-4">
        {isHome ? null : (
          <button
            type="button"
            onClick={goBack}
            aria-label="返回上一页"
            title="返回上一页"
            className="-ml-1 shrink-0 rounded px-1.5 py-0.5 text-sm text-muted hover:bg-bg hover:text-brand"
          >
            <span aria-hidden>←</span> 返回
          </button>
        )}
        <Link href="/" className="flex shrink-0 items-center gap-2 font-semibold text-brand">
          <span aria-hidden>◉</span> 知脉
        </Link>
        {current ? (
          <nav className="min-w-0 truncate text-sm text-muted" aria-label="课程">
            <Link href="/" className="hover:text-brand">
              [{current.name} ▾]
            </Link>
            <span className="mx-2">·</span>
            <span>{current.chapter || "未建库"}</span>
          </nav>
        ) : null}
        <div className="ml-auto flex items-center gap-3 text-sm">
          <Link
            href="/settings"
            className="hidden sm:inline-flex items-center gap-1 text-muted hover:text-brand"
            title="模型路由（点击直达设置）"
          >
            路由: {routing.text} <span className={`inline-block h-2 w-2 rounded-full ${routing.cls}`} />
          </Link>
          {current && (badge?.count ?? 0) > 0 ? (
            <Link
              href={coursePath(current.id, "review")}
              aria-label={`${badge!.count} 条待人工确认`}
              title={`${badge!.count} 条待人工确认`}
              className="relative rounded px-1.5 py-0.5 hover:bg-bg"
            >
              🔔
              <span className="absolute -right-1 -top-1 rounded-full bg-m-red px-1 text-[10px] leading-4 text-white">
                {badge!.count}
              </span>
            </Link>
          ) : (
            <span className="text-muted" title="无待人工确认">
              🔔
            </span>
          )}
          <Link href="/settings" aria-label="设置" className="rounded px-2 py-1 hover:bg-bg">
            ⚙ 设置
          </Link>
        </div>
      </header>
      {degraded ? (
        <p
          role="status"
          className="flex items-start gap-2 border-b border-m-amber/30 bg-m-amber/10 px-4 py-1.5 text-xs text-m-amber"
        >
          <span aria-hidden>⚠</span>
          <span>
            云端模型不可达，已切换本地文本模型（核心功能不受影响，生成质量可能下降）。
            {last ? (
              <>
                {" "}
                最近一次：{ROLE_LABEL[last.role] ?? last.role}
                {last.reason ? ` · ${last.reason}` : ""}
              </>
            ) : null}
          </span>
        </p>
      ) : null}
    </>
  );
}
