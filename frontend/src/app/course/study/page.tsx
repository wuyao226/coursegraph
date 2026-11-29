"use client";

import { useCallback, useEffect, useLayoutEffect, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type NodeOut } from "@/lib/api";
import { CoursePageShell } from "@/components/CoursePageShell";
import { ExportDialog } from "@/components/ExportDialog";
import { ErrorNotice } from "@/components/Feedback";
import { NodeDetailCard } from "@/components/NodeDetailCard";
import { OutlineTree } from "@/components/OutlineTree";
import { TextbookDrawer } from "@/components/TextbookDrawer";
import { TopBar } from "@/components/TopBar";
import { TutorPanel } from "@/components/TutorPanel";
import { coursePath } from "@/lib/routes";

/** S3 学习工作台（核心屏幕，GUI §五）：大纲 | 节点详情 | 备考 Agent 三栏。 */
export default function StudyPage() {
  return (
    <CoursePageShell>
      {(id) => <StudyInner id={id} />}
    </CoursePageShell>
  );
}

function StudyInner({ id }: { id: string }) {
  const qc = useQueryClient();
  // useSearchParams 必须处于 Suspense 内：StudyInner 经 CoursePageShell 渲染，已满足
  const searchParams = useSearchParams();
  const nodeParam = searchParams.get("node");
  // 初次进入即预选 ?node=<node_id> 指定的节点（惰性初始值）
  const [selectedId, setSelectedId] = useState<string | null>(nodeParam);
  const [outlineOpen, setOutlineOpen] = useState(true);
  const [tutorOpen, setTutorOpen] = useState(true);
  const [exportOpen, setExportOpen] = useState(false);
  /** 非 null 时打开「教材原文」抽屉（GUI §5.3：溯源点击跳原文） */
  const [textbookNode, setTextbookNode] = useState<NodeOut | null>(null);

  const { data: outline } = useQuery({
    queryKey: ["outline", id],
    queryFn: () => api.getOutline(id),
  });
  const nodeQuery = useQuery({
    queryKey: ["node", selectedId],
    queryFn: () => api.getNode(selectedId!),
    enabled: !!selectedId,
  });
  const { data: node } = nodeQuery;

  // 深链预选：/course/{id}/study?node=<node_id>（来自学情统计 / 急救清单的「去抽查」）。
  // 渲染期同步（非 effect）：页面被 <Activity> 保留状态后，再次带不同的 ?node= 进入也能重新定位。
  const [seenNodeParam, setSeenNodeParam] = useState(nodeParam);
  if (nodeParam !== seenNodeParam) {
    setSeenNodeParam(nodeParam);
    if (nodeParam) setSelectedId(nodeParam);
  }

  // 默认选中第一个知识点（点哪学哪）
  useEffect(() => {
    if (!selectedId && outline) {
      const firstPoint = (ns: typeof outline.nodes): string | null => {
        for (const n of ns) {
          if (n.kind === "point") return n.id;
          const hit = firstPoint(n.children);
          if (hit) return hit;
        }
        return null;
      };
      const hit = firstPoint(outline.nodes);
      if (hit) setSelectedId(hit);
    }
  }, [outline, selectedId]);

  // 手动改选其它节点时清掉 URL 里已失效的 ?node=
  // （原生 replaceState 会被 Next 路由同步到 useSearchParams，不触发导航）
  const selectNode = useCallback(
    (nid: string) => {
      setSelectedId(nid);
      if (nodeParam && nodeParam !== nid) {
        window.history.replaceState(null, "", coursePath(id, "study"));
      }
    },
    [nodeParam, id]
  );

  const closeTextbook = useCallback(() => setTextbookNode(null), []);
  // 页面被 <Activity> 隐藏时收起瞬态弹层，返回时不残留已打开的抽屉/对话框
  useLayoutEffect(
    () => () => {
      setTextbookNode(null);
      setExportOpen(false);
    },
    []
  );

  const refreshAll = () => {
    qc.invalidateQueries({ queryKey: ["outline", id] });
    qc.invalidateQueries({ queryKey: ["node", selectedId] });
    qc.invalidateQueries({ queryKey: ["courses"] });
  };

  const hasNodes = (outline?.nodes.length ?? 0) > 0;

  return (
    <div className="flex h-screen flex-col">
      <TopBar courseId={id} backHref="/" />
      <nav className="flex items-center gap-3 border-b border-line bg-surface px-4 py-2 text-sm">
        <Link href={coursePath(id, "ingest")} className="text-muted hover:text-brand">
          重新建库
        </Link>
        <span className="text-muted">|</span>
        <Link href={coursePath(id, "insights")} className="text-muted hover:text-brand">
          学情统计
        </Link>
        <span className="text-muted">|</span>
        <Link href={coursePath(id, "cram")} className="text-muted hover:text-brand">
          急救清单
        </Link>
        <div className="ml-auto flex gap-2">
          <button
            type="button"
            onClick={() => setExportOpen(true)}
            className="rounded border border-line px-2.5 py-1 hover:border-brand hover:text-brand"
          >
            ⬇ 生成 XMind
          </button>
        </div>
      </nav>

      <div className="flex min-h-0 flex-1">
        {hasNodes ? (
          <>
            <aside
              className={`${outlineOpen ? "w-64" : "w-9"} shrink-0 border-r border-line bg-surface transition-all`}
              aria-label="章节大纲"
            >
              {outlineOpen ? (
                <div className="flex h-full flex-col">
                  <button
                    type="button"
                    aria-label="折叠大纲"
                    className="self-end px-2 py-1 text-xs text-muted hover:text-brand"
                    onClick={() => setOutlineOpen(false)}
                  >
                    [«]
                  </button>
                  <div className="min-h-0 flex-1">
                    <OutlineTree
                      nodes={outline!.nodes}
                      selectedId={selectedId}
                      onSelect={selectNode}
                    />
                  </div>
                </div>
              ) : (
                <button
                  type="button"
                  aria-label="展开大纲"
                  className="flex h-full w-full items-center justify-center text-muted hover:text-brand"
                  onClick={() => setOutlineOpen(true)}
                >
                  »
                </button>
              )}
            </aside>

            <main className="flex min-w-0 flex-1 flex-col bg-bg">
              {/* 深链失效 / 节点加载失败：就地提示，不弹阻断式弹窗 */}
              {nodeQuery.isError ? (
                <ErrorNotice
                  className="m-3 mb-0 shrink-0"
                  message={`节点加载失败：${nodeQuery.error.message}`}
                  onRetry={() => nodeQuery.refetch()}
                />
              ) : null}
              <div className="min-h-0 flex-1">
                <NodeDetailCard
                  node={node ?? null}
                  courseId={id}
                  onQuiz={() => setTutorOpen(true)}
                  onOpenTextbook={setTextbookNode}
                />
              </div>
            </main>

            <aside
              className={`${tutorOpen ? "w-80" : "w-9"} shrink-0 border-l border-line bg-surface transition-all`}
              aria-label="备考监督 Agent"
            >
              {tutorOpen ? (
                <div className="flex h-full flex-col">
                  <button
                    type="button"
                    aria-label="折叠备考面板"
                    className="self-start px-2 py-1 text-xs text-muted hover:text-brand"
                    onClick={() => setTutorOpen(false)}
                  >
                    [»]
                  </button>
                  <div className="min-h-0 flex-1">
                    <TutorPanel node={node ?? null} onMasteryChanged={refreshAll} />
                  </div>
                </div>
              ) : (
                <button
                  type="button"
                  aria-label="展开备考面板"
                  className="flex h-full w-full items-center justify-center text-muted hover:text-brand"
                  onClick={() => setTutorOpen(true)}
                >
                  «
                </button>
              )}
            </aside>
          </>
        ) : (
          <div className="flex flex-1 flex-col items-center justify-center gap-3 text-muted">
            <p>本课程还没有知识地图</p>
            <Link
              href={coursePath(id, "ingest")}
              className="rounded bg-brand px-4 py-2 text-sm text-white hover:bg-brand-deep"
            >
              去上传课件建库
            </Link>
          </div>
        )}
      </div>

      <ExportDialog courseId={id} open={exportOpen} onClose={() => setExportOpen(false)} />
      <TextbookDrawer courseId={id} node={textbookNode} onClose={closeTextbook} />
    </div>
  );
}
