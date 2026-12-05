"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { AuditLog, NodeOut } from "@/lib/api";
import { api, nodeLabel, textbookPagesOf } from "@/lib/api";
import { LatexText } from "./LatexText";
import { MasteryBadge, MasteryDot } from "./MasteryBadge";
import { SourceTag } from "./SourceTag";

/**
 * 中栏节点详情卡（GUI §5.3）：标题/下属节点按层次展开/原图/溯源/待确认。
 * 底部行动：[开始抽查] [标为重点|取消重点] [📎查看教材原文]。
 *
 * 下属节点显示成一棵紧凑的缩进大纲（分类标签 → 知识点 → 细节），和导图同一个形状：
 * 层次导图里一个节点只有一条很短的信息（「占 32 位」），每个都套一张带边框的卡片会把中栏拉得很长。
 * 类型不再作为小标题显示——标题本身已经说明内容。
 */

const EXAM_LABEL = "高频考点";

/**
 * 节点的正文里要另外显示的部分。层次导图的知识都写在节点上，多数节点没有正文；
 * 「课堂强调」这类节点正文和标题是同一句话（标题是正文的开头），不再重复显示一遍。
 */
function bodyText(node: NodeOut): string {
  const content = (node.content ?? "").trim();
  if (!content || content === node.title || node.title.includes(content)) return "";
  return content;
}

/**
 * 待人工确认的原因要说准（真实建库踩过）：闸门没过的节点，内容是回炉后仍不合格的那版；
 * 而审计改写被闸门撤回的节点，显示的是审计前的原内容——它本身是过了闸门的。
 */
function pendingHint(errors: string[]): string {
  if (errors.length === 0) return "待人工确认";
  if (errors.every((e) => e.startsWith("审计："))) {
    return "审计员认为这条内容有问题，但它给出的修改没通过校验、已撤回；这里显示的是审计前的内容，请对照溯源核对";
  }
  return "回炉后仍未通过校验，请对照溯源核对";
}

/** 大纲里的一行：标题 + 掌握度色点 + 考点标记 + 溯源；有下级时在下面缩进接出来。 */
function ChildBlock({
  node,
  courseId,
  onOpenSource,
}: {
  node: NodeOut;
  courseId?: string;
  /** 点击 📎 时用该节点自己的溯源打开教材原文。 */
  onOpenSource?: (n: NodeOut) => void;
}) {
  const gateErrors = node.gate_errors ?? [];
  const pending = node.pending_review ? [...gateErrors, pendingHint(gateErrors)] : [];
  return (
    <li className="relative py-0.5 pl-3 before:absolute before:left-0 before:top-[0.85em] before:h-px before:w-2.5 before:bg-line">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className="min-w-0 text-sm leading-relaxed">
          {node.kind === "figure" ? (
            <span aria-hidden className="mr-0.5">
              🖼
            </span>
          ) : null}
          {node.kind === "point" ? (
            <span className="mr-1 inline-flex align-middle">
              <MasteryDot state={node.mastery ?? "unseen"} size={7} />
            </span>
          ) : null}
          {/* 纯图子节点没有标题：显示「原图」，不留空行 */}
          <LatexText text={nodeLabel(node)} />
        </span>
        {node.priority === 1 ? (
          <span className="text-xs text-exam" title="高频考点">
            🏷 高频考点
          </span>
        ) : null}
        <SourceTag
          rendered={node.sources_rendered}
          onClick={onOpenSource ? () => onOpenSource(node) : undefined}
        />
      </div>
      {bodyText(node) ? (
        <p className="text-xs leading-relaxed text-muted">
          <LatexText text={bodyText(node)!} />
        </p>
      ) : null}
      {pending.length > 0 ? (
        <p className="text-xs leading-relaxed text-m-amber">⚠ {pending.join("。")}</p>
      ) : null}
      {node.kind === "figure" && node.image && courseId ? (
        <figure className="mb-1 mt-1">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={api.resourceUrl(courseId, node.image.src)}
            alt={nodeLabel(node)}
            className="max-h-72 w-auto rounded border border-line"
            loading="lazy"
          />
          <figcaption className="mt-0.5 text-xs text-muted">原图嵌入</figcaption>
        </figure>
      ) : null}
      {node.children.length > 0 ? (
        <ul className="ml-[3px] border-l border-line pl-3">
          {node.children.map((c) => (
            <ChildBlock key={c.id} node={c} courseId={courseId} onOpenSource={onOpenSource} />
          ))}
        </ul>
      ) : null}
    </li>
  );
}

const AUDIT_ACTION_LABEL: Record<string, string> = {
  rewrite: "改写",
  add: "补充遗漏点",
  delete: "删除",
};

/** 审计修订对比（GUI §11.3）：前后对比 + 理由 + 证据页码。 */
function AuditTrail({ logs }: { logs: AuditLog[] }) {
  const [open, setOpen] = useState(false);
  if (logs.length === 0) return null;
  return (
    <section className="rounded-lg border border-line bg-surface p-3 text-sm">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between text-left"
      >
        <span className="font-medium text-brand">
          ✎ 已由审计修订（{logs.length}）
        </span>
        <span className="text-xs text-muted">{open ? "收起 ▴" : "查看差异 ▾"}</span>
      </button>
      {open ? (
        <div className="mt-2 space-y-3">
          {logs.map((lg) => (
            <div key={lg.id} className="rounded border border-line p-2 text-xs">
              <p className="mb-1 text-muted">
                {AUDIT_ACTION_LABEL[lg.action] ?? lg.action} · 证据页 P{lg.evidence_pages || "—"}
              </p>
              {lg.action === "rewrite" ? (
                <div className="grid gap-2 sm:grid-cols-2">
                  <div className="rounded bg-m-red/5 p-2">
                    <p className="mb-0.5 text-m-red">改写前</p>
                    <p className="font-medium">{lg.before_title}</p>
                    <p className="text-muted">{lg.before_content}</p>
                  </div>
                  <div className="rounded bg-m-green/5 p-2">
                    <p className="mb-0.5 text-m-green">改写后</p>
                    <p className="font-medium">{lg.after_title}</p>
                    <p className="text-muted">{lg.after_content}</p>
                  </div>
                </div>
              ) : lg.action === "delete" ? (
                <div className="rounded bg-m-red/5 p-2">
                  <p className="mb-0.5 text-m-red">已删除（无证据支持，对学习无价值）</p>
                  <p className="font-medium">{lg.before_title}</p>
                  <p className="text-muted">{lg.before_content}</p>
                </div>
              ) : (
                <p>
                  <span className="font-medium">{lg.after_title}</span>
                  <span className="text-muted"> — {lg.after_content}</span>
                </p>
              )}
              {lg.reason ? <p className="mt-1 text-muted">理由：{lg.reason}</p> : null}
            </div>
          ))}
        </div>
      ) : null}
    </section>
  );
}

export function NodeDetailCard({
  node,
  courseId,
  onQuiz,
  onOpenTextbook,
  highlighted,
}: {
  node: NodeOut | null;
  courseId?: string;
  onQuiz: (node: NodeOut) => void;
  /** 打开「教材原文」抽屉（未传则 📎 仅保留 hover 展开）。 */
  onOpenTextbook?: (node: NodeOut) => void;
  highlighted?: boolean;
}) {
  const qc = useQueryClient();
  const { data: logs } = useQuery({
    queryKey: ["audit-logs", courseId],
    queryFn: () => api.auditLogs(courseId!),
    enabled: !!courseId,
  });

  // 标为重点 / 取消重点：成功后让 outline / node / courses 失效以同步考点图标与统计
  const {
    mutate: mutatePriority,
    reset: resetPriority,
    isPending: priorityPending,
    isError: priorityIsError,
    error: priorityError,
  } = useMutation({
    mutationFn: (v: { nodeId: string; priority: 0 | 1 }) => api.setPriority(v.nodeId, v.priority),
    onSuccess: (r, v) => {
      qc.setQueryData<NodeOut>(["node", v.nodeId], (old) =>
        old ? { ...old, priority: r.priority } : old
      );
      qc.invalidateQueries({ queryKey: ["outline"] });
      qc.invalidateQueries({ queryKey: ["node", v.nodeId] });
      qc.invalidateQueries({ queryKey: ["courses"] });
    },
  });

  // 切换节点时清掉上一个节点的失败提示
  const nodeId = node?.id;
  useEffect(() => {
    resetPriority();
  }, [nodeId, resetPriority]);

  if (!node) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-muted">
        从左侧大纲选择一个知识点开始学习
      </div>
    );
  }

  const nodeLogs = (logs ?? []).filter(
    (lg) => lg.after_title === node.title || lg.node_title === node.title
  );
  const labels: string[] = [...new Set(node.labels ?? [])]; // 去重，避免重复标签产生重复 key
  const isExam = node.priority === 1 || labels.includes(EXAM_LABEL);
  const examHints: string[] = node.exam_hints ?? [];
  const hasTextbook = textbookPagesOf(node.sources).length > 0;
  // 可抽查的是知识点（point，以及旧课程里的 definition / steps / extension）；分类标签、图和结构层（章/节）不行
  const quizzable = node.kind !== "group" && node.kind !== "figure"
    && node.kind !== "section" && node.kind !== "chapter";

  return (
    <article className={`flex h-full flex-col gap-3 overflow-y-auto p-4 ${highlighted ? "animate-pulse" : ""}`}>
      <header>
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-lg font-semibold">
            {node.kind === "figure" ? "🖼 " : ""}
            {nodeLabel(node)}
          </h2>
          {node.mastery ? <MasteryBadge state={node.mastery} /> : null}
          {isExam ? (
            <span className="rounded border border-exam/40 bg-exam/10 px-1.5 py-0.5 text-xs text-exam">
              🏷 {EXAM_LABEL}
            </span>
          ) : null}
          {labels
            .filter((l) => l !== EXAM_LABEL)
            .map((l) => (
              <span
                key={l}
                className="rounded border border-exam/40 bg-exam/10 px-1.5 py-0.5 text-xs text-exam"
              >
                {l}
              </span>
            ))}
          {node.audited && !node.pending_review ? (
            <span
              className="rounded border border-brand/30 bg-brand/10 px-1.5 py-0.5 text-xs text-brand"
              title="已通过语义审计（对齐忠实度/定义准确性/完整性）"
            >
              ✓ 已审计
            </span>
          ) : null}
          {nodeLogs.length > 0 ? (
            <span className="rounded border border-brand/30 bg-brand/10 px-1.5 py-0.5 text-xs text-brand">
              ✎ 审计修订
            </span>
          ) : null}
          <SourceTag
            rendered={node.sources_rendered}
            onClick={onOpenTextbook ? () => onOpenTextbook(node) : undefined}
          />
        </div>
        {node.gate_errors.length > 0 ? (
          <p className="mt-1 text-xs text-m-amber">
            ⚠ 闸门校验提示：{node.gate_errors.join("；")}
          </p>
        ) : null}
        {node.pending_review ? (
          <p className="mt-1 text-xs text-m-amber">⚠ {pendingHint(node.gate_errors)}</p>
        ) : null}
      </header>

      <AuditTrail logs={nodeLogs} />

      {/* 被选中的节点自己带图时（纯图子节点、或图名节点）：图显示在标题下。原先只有「下属节点」里的图会显示 */}
      {node.kind === "figure" && node.image && courseId ? (
        <figure className="rounded-lg border border-line bg-surface p-3">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            src={api.resourceUrl(courseId, node.image.src)}
            alt={nodeLabel(node)}
            className="mx-auto max-h-96 w-auto rounded"
          />
          <figcaption className="mt-1 text-center text-xs text-muted">原图嵌入</figcaption>
        </figure>
      ) : null}

      {bodyText(node) ? (
        <section className="rounded-lg border border-line bg-surface p-3 text-sm leading-relaxed">
          <LatexText text={bodyText(node)} />
        </section>
      ) : null}

      {node.children.length > 0 ? (
        <section
          className="rounded-lg border border-line bg-surface p-3"
          aria-label="下属节点"
        >
          <h3 className="mb-1 text-xs font-medium text-muted">下属节点</h3>
          <ul className="ml-1 border-l border-line pl-3">
            {node.children.map((c) => (
              <ChildBlock key={c.id} node={c} courseId={courseId} onOpenSource={onOpenTextbook} />
            ))}
          </ul>
        </section>
      ) : null}

      {examHints.length > 0 ? (
        <section className="rounded-lg border border-line bg-surface p-3 text-sm">
          <h3 className="mb-1 text-xs font-medium text-exam">🎯 考点提示</h3>
          <ul className="space-y-0.5">
            {examHints.map((h, i) => (
              <li key={i}>{h}</li>
            ))}
          </ul>
        </section>
      ) : null}

      <footer className="mt-auto space-y-2 pt-2">
        {priorityIsError ? (
          <p role="alert" className="text-xs text-m-red">
            标记失败：{priorityError.message}
          </p>
        ) : null}
        <div className="flex flex-wrap items-center gap-2">
          {quizzable ? (
            <button
              type="button"
              onClick={() => onQuiz(node)}
              className="rounded bg-brand px-3 py-1.5 text-sm text-white hover:bg-brand-deep"
            >
              开始抽查
            </button>
          ) : (
            // 分类标签只负责分组、图节点只是图：不抽查（后端同样会拒绝）
            <span className="text-xs text-muted">
              {node.kind === "figure" ? "图节点不抽查" : "分类标签不抽查"}：请选择它下面的一个知识点
            </span>
          )}
          <button
            type="button"
            onClick={() =>
              mutatePriority({ nodeId: node.id, priority: node.priority === 1 ? 0 : 1 })
            }
            disabled={priorityPending}
            aria-pressed={node.priority === 1}
            className={`rounded border px-3 py-1.5 text-sm disabled:opacity-50 ${
              node.priority === 1
                ? "border-exam/50 bg-exam/10 text-exam hover:bg-exam/20"
                : "border-line text-muted hover:border-exam hover:text-exam"
            }`}
          >
            {priorityPending ? "保存中…" : node.priority === 1 ? "取消重点" : "标为重点"}
          </button>
          <button
            type="button"
            onClick={() => onOpenTextbook?.(node)}
            disabled={!hasTextbook}
            title={hasTextbook ? "打开教材原文" : "该节点无教材溯源"}
            className="rounded border border-line px-3 py-1.5 text-sm text-muted hover:border-brand hover:text-brand disabled:cursor-not-allowed disabled:opacity-50"
          >
            📎 查看教材原文
          </button>
          {/* 禁用按钮在部分浏览器不显示 title，这里再给一行可见提示 */}
          {!hasTextbook ? <span className="text-xs text-muted">该节点无教材溯源</span> : null}
        </div>
      </footer>
    </article>
  );
}
