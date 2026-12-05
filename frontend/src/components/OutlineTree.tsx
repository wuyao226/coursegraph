"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { Mastery, OutlineNode } from "@/lib/api";
import { nodeLabel } from "@/lib/api";
import { MasteryDot } from "./MasteryBadge";

/** 左栏章节大纲（GUI §5.2）：搜索 + 按掌握度筛选 + 可折叠树 + 图例。 */

const FILTERS: { key: string; label: string; match: (m: Mastery | null) => boolean }[] = [
  { key: "all", label: "全部", match: () => true },
  { key: "unseen", label: "⚪ 未学", match: (m) => m === "unseen" },
  { key: "weak", label: "🔴 薄弱", match: (m) => m === "weak" },
  { key: "reviewing", label: "🟡 待巩固", match: (m) => m === "reviewing" },
  { key: "mastered", label: "🟢 已掌握", match: (m) => m === "mastered" },
];

const MAX_VISIBLE = 12; // 单层防臃肿上限（PLAN §十.2）：超出折叠为「展开更多」
const PAST_EXAM_LABEL = "真题出现";

function filterTree(nodes: OutlineNode[], match: (m: Mastery | null) => boolean): OutlineNode[] {
  const out: OutlineNode[] = [];
  for (const n of nodes) {
    const children = filterTree(n.children, match);
    // 图节点是叶子（图注是细节，不进大纲），原先被当成「没有命中下级的结构层」整行丢掉，
    // 于是导图里的图在大纲上看不见、也点不开。它跟着上位概念走：上位在它就在，但自己不算命中，
    // 否则按掌握度筛选时，只挂着图的分支也会被带出来。
    const figure = n.kind === "figure";
    const hasMatchedChild = children.some((c) => c.kind !== "figure");
    // 结构层（章/节）在子树有命中时保留；知识点层按自身掌握度过滤
    if (figure || (n.kind === "point" ? match(n.mastery) : hasMatchedChild)) {
      out.push({ ...n, children });
    }
  }
  return out;
}

/** 从根到目标节点父级的祖先节点列表（末项为直接父级）；未找到返回 null。 */
function ancestorsOf(nodes: OutlineNode[], id: string): OutlineNode[] | null {
  for (const n of nodes) {
    if (n.id === id) return [];
    const hit = ancestorsOf(n.children, id);
    if (hit) return [n, ...hit];
  }
  return null;
}

/** 子树里的第一个知识点。分类标签（方面）可以一层套一层，要点进去找第一个能抽查的节点。 */
function firstPoint(nodes: OutlineNode[]): OutlineNode | null {
  for (const n of nodes) {
    if (n.kind === "point") return n;
    const hit = firstPoint(n.children);
    if (hit) return hit;
  }
  return null;
}

function Row({
  node,
  depth,
  selectedId,
  onSelect,
  expanded,
  toggle,
}: {
  node: OutlineNode;
  depth: number;
  selectedId: string | null;
  onSelect: (id: string) => void;
  expanded: Set<string>;
  toggle: (id: string) => void;
}) {
  const isBranch = node.children.length > 0;
  const isOpen = expanded.has(node.id);
  const showAll = expanded.has(`${node.id}__more`); // 「展开更多」是否已点开
  const shown = isOpen ? (showAll ? node.children : node.children.slice(0, MAX_VISIBLE)) : [];
  const hidden = showAll ? 0 : Math.max(node.children.length - MAX_VISIBLE, 0);
  const isSelected = selectedId === node.id;
  const rowRef = useRef<HTMLDivElement>(null);

  // 待人工确认 ⚠：悬浮显示该节点的闸门校验提示（/outline 未带 gate_errors 时退回通用提示）
  const gateErrors = node.gate_errors ?? [];
  const warnTitle =
    gateErrors.length > 0 ? `闸门校验提示：${gateErrors.join("；")}` : "待人工确认";
  const labels = node.labels ?? [];

  // 选中行滚动到可见（?node= 预选 / 从学情、急救清单跳入时定位到该节点）
  useEffect(() => {
    if (isSelected) rowRef.current?.scrollIntoView({ block: "nearest" });
  }, [isSelected]);

  return (
    <li>
      <div
        ref={rowRef}
        className={`flex items-center gap-1.5 rounded px-1.5 py-1 text-sm cursor-pointer hover:bg-bg ${
          isSelected ? "bg-brand/10 text-brand" : ""
        }`}
        style={{ paddingLeft: depth * 14 + 6 }}
        role="treeitem"
        aria-selected={isSelected}
        tabIndex={0}
        onClick={() => {
          if (isBranch) toggle(node.id);
          if (node.kind === "point" || node.kind === "figure") onSelect(node.id);
          else {
            // 分类标签：展开它，并选中子树里的第一个知识点（层次导图里标签可以一层套一层）
            const hit = firstPoint(node.children);
            if (hit) onSelect(hit.id);
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (node.kind === "point" || node.kind === "figure")) onSelect(node.id);
        }}
      >
        {isBranch ? (
          <span aria-hidden className="w-3 text-center text-xs text-muted">
            {isOpen ? "▾" : "▸"}
          </span>
        ) : (
          <span className="w-3" />
        )}
        {node.kind === "point" ? <MasteryDot state={node.mastery ?? "unseen"} /> : null}
        {/* 纯图子节点没有标题（图挂在它所解释的概念之下）：图标 +「原图」占位，不留空行（见 nodeLabel） */}
        {node.kind === "figure" ? (
          <span aria-hidden className="shrink-0 text-xs text-muted">
            🖼
          </span>
        ) : null}
        <span className="truncate">{nodeLabel(node)}</span>
        {node.priority === 1 ? (
          <span className="text-exam text-xs" title="高频考点">
            🏷
          </span>
        ) : null}
        {labels.includes(PAST_EXAM_LABEL) ? (
          <span className="shrink-0 rounded bg-exam/10 px-1 text-xs leading-4 text-exam">
            {PAST_EXAM_LABEL}
          </span>
        ) : null}
        {node.pending_review ? (
          <span
            role="img"
            aria-label={warnTitle}
            title={warnTitle}
            className="text-xs text-m-amber"
          >
            ⚠
          </span>
        ) : null}
      </div>
      {isOpen && shown.length > 0 ? (
        <ul role="group">
          {shown.map((c) => (
            <Row
              key={c.id}
              node={c}
              depth={depth + 1}
              selectedId={selectedId}
              onSelect={onSelect}
              expanded={expanded}
              toggle={toggle}
            />
          ))}
          {hidden > 0 || showAll ? (
            <li>
              <button
                type="button"
                aria-expanded={showAll}
                className="px-1.5 py-1 text-xs text-muted hover:text-brand"
                style={{ paddingLeft: (depth + 1) * 14 + 6 }}
                onClick={() => toggle(`${node.id}__more`)}
              >
                {showAll ? "收起 ▴" : `展开更多 (${hidden})`}
              </button>
            </li>
          ) : null}
        </ul>
      ) : null}
    </li>
  );
}

export function OutlineTree({
  nodes,
  selectedId,
  onSelect,
}: {
  nodes: OutlineNode[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const visible = useMemo(() => {
    const match = FILTERS.find((f) => f.key === filter)!.match;
    let tree = filterTree(nodes, match);
    if (query.trim()) {
      const q = query.trim().toLowerCase();
      const search = (ns: OutlineNode[]): OutlineNode[] =>
        ns
          .map((n) => ({ ...n, children: search(n.children) }))
          .filter((n) => nodeLabel(n).toLowerCase().includes(q) || n.children.length > 0);
      tree = search(tree);
    }
    return tree;
  }, [nodes, query, filter]);

  // 默认展开到第二层：章 → 节 → 主题（结构骨架是嵌套的，只展开一层会把子节藏在折叠里）
  const sectionIds = useMemo(
    () => nodes.flatMap((ch) => ch.children.flatMap((s) => [s.id, ...s.children.map((x) => x.id)])),
    [nodes]
  );

  const toggle = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (id.endsWith("__more")) {
        next.add(id.replace("__more", "")); // 父节点保持展开
        if (next.has(id)) next.delete(id);
        else next.add(id); // 标记已展开更多
        return next;
      }
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  // 默认展开到「节」（设计取舍2）；__more 节点也视为展开开关
  const effectiveExpanded = useMemo(() => {
    const s = new Set(expanded);
    if (expanded.size === 0 && sectionIds.length > 0) {
      sectionIds.forEach((id) => s.add(id));
    }
    return s;
  }, [expanded, sectionIds]);

  // 选中节点（含 ?node= 深链预选）时自动展开其祖先，保证选中行在大纲中可见；
  // 若选中行折叠在父级的「展开更多」之后，一并点开。
  // 只在「选中项变化」或「大纲首次到达」时执行：之后用户手动折叠不会被轮询刷新反复展开。
  const latestNodes = useRef(nodes);
  useEffect(() => {
    latestNodes.current = nodes;
  }, [nodes]);
  const hasNodes = nodes.length > 0;
  useEffect(() => {
    if (!selectedId || !hasNodes) return;
    const anc = ancestorsOf(latestNodes.current, selectedId);
    if (!anc || anc.length === 0) return;
    const parent = anc[anc.length - 1];
    const need = anc.map((n) => n.id);
    if (parent.children.length > MAX_VISIBLE) need.push(`${parent.id}__more`);
    setExpanded((prev) => {
      if (need.every((id) => prev.has(id))) return prev;
      const next = new Set(prev);
      need.forEach((id) => next.add(id));
      return next;
    });
  }, [selectedId, hasNodes]);

  const chapterPercent = useMemo(() => {
    const points: (Mastery | null)[] = [];
    const walk = (ns: OutlineNode[]) =>
      ns.forEach((n) => {
        if (n.kind === "point") points.push(n.mastery);
        walk(n.children);
      });
    walk(nodes);
    const green = points.filter((m) => m === "mastered").length;
    const yellow = points.filter((m) => m === "reviewing").length;
    const total = points.length || 1;
    return Math.round(((green + 0.5 * yellow) / total) * 100);
  }, [nodes]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between px-2 pb-1">
        <h2 className="text-sm font-semibold">章节大纲</h2>
        <span className="text-xs text-muted">[«]</span>
      </div>
      <div className="px-2 pb-2">
        <input
          type="search"
          placeholder="🔍 搜索节点"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="搜索节点"
          className="w-full rounded border border-line bg-surface px-2 py-1 text-sm outline-none focus:border-brand"
        />
        <select
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          className="mt-1.5 w-full rounded border border-line bg-surface px-2 py-1 text-sm outline-none focus:border-brand"
          aria-label="按掌握度筛选"
        >
          {FILTERS.map((f) => (
            <option key={f.key} value={f.key}>
              筛选: {f.label}
            </option>
          ))}
        </select>
      </div>
      <ul role="tree" className="flex-1 overflow-y-auto px-1" aria-label="章节大纲">
        {visible.map((n) => (
          <Row
            key={n.id}
            node={n}
            depth={0}
            selectedId={selectedId}
            onSelect={onSelect}
            expanded={effectiveExpanded}
            toggle={toggle}
          />
        ))}
        {visible.length === 0 ? <li className="p-4 text-sm text-muted">无匹配节点</li> : null}
      </ul>
      <div className="border-t border-line px-2 py-2 text-xs text-muted">
        <div className="mb-1 flex flex-wrap gap-2">
          <span><MasteryDot state="mastered" decorative /> 已掌握</span>
          <span><MasteryDot state="reviewing" decorative /> 待巩固</span>
          <span><MasteryDot state="weak" decorative /> 薄弱</span>
          <span><MasteryDot state="unseen" decorative /> 未学</span>
        </div>
        <div className="flex justify-between">
          <span>本章掌握 {chapterPercent}%</span>
        </div>
        <div className="mt-1 h-1.5 overflow-hidden rounded bg-m-gray/20">
          <div className="h-full bg-m-green transition-all" style={{ width: `${chapterPercent}%` }} />
        </div>
      </div>
    </div>
  );
}
