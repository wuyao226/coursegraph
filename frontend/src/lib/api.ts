/** 后端 API 封装（与 backend/app 对齐的类型与端点）。 */

/**
 * API 根地址。空串 = 同源相对路径（如 /api/courses）：请求由 next.config.ts 的
 * rewrites 代理到后端，浏览器不再直连后端端口。仅当显式设置 NEXT_PUBLIC_API_BASE 时才直连。
 */
export const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? "";

export type Mastery = "unseen" | "weak" | "reviewing" | "mastered";

export interface MasteryCounts {
  mastered: number;
  reviewing: number;
  weak: number;
  unseen: number;
}

export interface CourseOut {
  id: string;
  name: string;
  chapter: string;
  is_medical: boolean;
  /** 样板课：由程序预置的包导入（随程序自带、建好库可直接学习），在课程列表里排在最后。 */
  is_sample: boolean;
  bundle_key: string;
  created_at: string | null;
  stats: { counts: MasteryCounts; percent: number; total_points: number };
}

/** 结构化溯源（对齐后端 SourceRef）。 */
export interface SourceRefOut {
  type: "ppt" | "textbook" | "audio" | "exam";
  ppt_page?: number;
  chapter?: string | null;
  start_page?: number;
  end_page?: number | null;
  time?: string | null;
  label?: string | null;
}

export interface OutlineNode {
  id: string;
  title: string;
  /** group=分类标签（只负责分组）；point=知识点（可抽查）；extension=细节；figure=图；
   *  definition / steps 是旧课程的数据，新课程不再产生。 */
  kind: "chapter" | "section" | "group" | "point" | "definition" | "extension" | "figure" | "steps";
  priority: number;
  labels: string[];
  pending_review: boolean;
  /** /outline 目前不带该字段；后端补充后，大纲行 ⚠ 的悬浮提示即显示具体校验提示。 */
  gate_errors?: string[];
  mastery: Mastery | null;
  children: OutlineNode[];
}

export interface NodeOut {
  id: string;
  title: string;
  kind: OutlineNode["kind"];
  content: string;
  priority: number;
  labels: string[]; // 如 ["高频考点", "真题出现"]
  sources: SourceRefOut[]; // 结构化溯源
  exam_hints: string[]; // 考点提示（期末重点 / 真题匹配）
  pending_review: boolean;
  audited: boolean;
  gate_errors: string[];
  image: { src: string; width: number; height: number } | null;
  mastery: Mastery | null;
  streak: number;
  sources_rendered: string;
  child_count: number;
  children: NodeOut[];
}

/** 节点在大纲、详情卡里显示的名字。纯图子节点没有标题（图挂在它所解释的概念之下），显示「原图」，不留空行。 */
export function nodeLabel(node: Pick<NodeOut, "title" | "kind">): string {
  return node.title || (node.kind === "figure" ? "原图" : "");
}

export interface ReviewItem {
  id: number;
  course_id: string;
  page: number;
  reason: string;
  route_trace: { layer?: number; result: string; reason?: string; error?: string; ok?: boolean }[];
  extracted_text: string;
  has_thumb: boolean;
  thumb_url: string;
  status: "pending" | "resolved";
  resolution: string;
  created_at: string | null;
}

export interface AuditLog {
  id: number;
  action: "rewrite" | "add" | "delete";
  node_title: string;
  before_title: string;
  before_content: string;
  after_title: string;
  after_content: string;
  reason: string;
  evidence_pages: string;
  created_at: string | null;
}

export interface Stage {
  key: string;
  label: string;
  status: "pending" | "running" | "done" | "error";
  detail: string;
  percent: number;
}

export interface JobOut {
  id: string;
  course_id: string;
  chapter_name: string;
  status: "running" | "done" | "error" | "cancelled";
  stages: Stage[];
  total_pages: number;
  error: string;
  created_at?: string | null;
}

export interface JudgeCard {
  points: number;
  terms: number;
  logic: number;
  key_error: boolean;
  key_error_detail: string;
  hits: string[];
  misses: string[];
  verdict: "pass" | "partial" | "fail";
  reteach_example: string;
  reteach_analogy: string;
  followup_question: string;
}

export interface QuizAnswerOut {
  judge: JudgeCard;
  total: number;
  mastery_state: Mastery;
  streak: number;
  green_hint: string;
  history: { role: string; content: string; result: JudgeCard | null }[];
}

export interface AlignmentEvent {
  section: string;
  ppt?: string;
  textbook?: string;
  /** single = 单源模式（只有课件或只有教材），没有做跨文档对齐 */
  status: "aligned" | "repair" | "pending" | "single";
  detail?: string;
}

// ---------- S7 设置 ----------

export type RoutingMode = "cloud_first" | "hybrid" | "local_only";

export interface SettingsOut {
  base_url: string;
  api_key_set: boolean;
  model_strong: string;
  model_flash: string;
  model_vision: string;
  routing_mode: RoutingMode;
  local_vlm_url: string;
  local_vlm_model: string;
  local_text_model: string;
  deidentify: boolean;
  decay_days: number; // 遗忘衰减天数：0 = 关闭；默认 7
  effective: {
    base_url: string;
    model_strong: string;
    model_flash: string;
    model_vision: string;
    local_vlm_url: string;
    local_vlm_model: string;
    local_text_model: string;
  };
}

export interface SettingsIn {
  base_url: string;
  api_key: string;
  model_strong: string;
  model_flash: string;
  model_vision: string;
  routing_mode: string;
  local_vlm_url: string;
  local_vlm_model: string;
  local_text_model: string;
  deidentify: boolean;
  decay_days: number; // 0 = 关闭
}

// ---------- 路由状态（降级提示条） ----------

/** /api/settings/routing-status：进程内状态，重启后清零。 */
export interface RoutingStatus {
  routing_mode: RoutingMode;
  /** 最近 10 分钟内「云端不可达 → 改走本地文本模型」的次数与最后一次详情。 */
  fallback: {
    recent: number;
    last: { seq: number; at: number; role: string; reason: string; model: string } | null;
  };
  /** 云端熔断：打开期间混合档的调用直接走本地，不再逐次等云端超时。 */
  cloud: { break_open: boolean; break_seconds_left: number; consecutive_failures: number };
}

// ---------- S4 学情统计 ----------

export interface SectionStat {
  id: string;
  title: string;
  chapter: string;
  total: number;
  counts: MasteryCounts;
  percent: number;
}

export interface WeakTopItem {
  node_id: string;
  title: string;
  state: Mastery;
  priority: number;
  section_title: string;
  sources_rendered: string;
  updated_at: string | null;
}

export interface CurvePoint {
  date: string;
  mastered: number;
  reviewing: number;
  weak: number;
  percent: number;
  quizzes: number;
}

export interface Insights {
  course_id: string;
  total_points: number;
  counts: MasteryCounts;
  mastery_percent: number; // 0~100
  streak_days: number;
  week_quizzes: number;
  total_quizzes: number;
  sections: SectionStat[]; // 按节
  weak_top: WeakTopItem[]; // 最多 10 条
  curve: CurvePoint[]; // 按日升序，可能为空
}

// ---------- S5 考前急救清单 ----------

export type CramState = "all" | "weak" | "reviewing";

export interface CramItem {
  node_id: string;
  title: string;
  state: Mastery;
  priority: number;
  labels: string[];
  sources_rendered: string;
  section_title: string;
  chapter: string;
  streak: number;
  updated_at: string | null;
  last_question: string;
  last_misses: string[];
  key_error_detail: string;
  exam_hints: string[];
}

export interface CramList {
  total: number; // = weak + reviewing，不受筛选影响
  weak: number;
  reviewing: number;
  items: CramItem[];
}

// ---------- 教材原文 ----------

export interface TextbookPage {
  page: number;
  text: string;
}

/** 单次最多查看的教材页数（与后端 textbook/pages 的上限一致）。 */
export const TEXTBOOK_PAGE_LIMIT = 12;

/**
 * 汇总节点教材溯源涉及的页码：区间展开、升序去重，最多 TEXTBOOK_PAGE_LIMIT 页。
 * 请求时传显式页码列表（214,215,216）而非区间（214-216），保证区间中间页也能取到。
 */
export function textbookPagesOf(sources: SourceRefOut[] | null | undefined): number[] {
  const nums = new Set<number>();
  for (const s of sources ?? []) {
    if (s.type !== "textbook") continue;
    const start = Number(s.start_page);
    if (!Number.isInteger(start) || start < 1) continue;
    let end = Number(s.end_page);
    if (!Number.isInteger(end) || end < start) end = start;
    for (let p = start; p <= end && p < start + TEXTBOOK_PAGE_LIMIT; p++) nums.add(p);
  }
  return [...nums].sort((a, b) => a - b).slice(0, TEXTBOOK_PAGE_LIMIT);
}

/** 把后端错误响应归一成可读文本（不弹阻断式弹窗，交由调用方就地展示）。 */
async function errorDetail(resp: Response): Promise<string> {
  try {
    const body = await resp.json();
    const d = body?.detail ?? body?.message;
    if (typeof d === "string" && d.trim()) return d;
    if (Array.isArray(d) && d.length > 0) {
      // FastAPI 校验错误（422）：[{ loc: ["body", "字段名"], msg, type }]
      return d
        .map((e: { loc?: unknown; msg?: unknown }) => {
          if (typeof e?.msg !== "string") return "";
          const field = Array.isArray(e.loc) ? e.loc[e.loc.length - 1] : "";
          return field ? `${field}：${e.msg}` : e.msg;
        })
        .filter(Boolean)
        .join("；");
    }
  } catch {
    /* 非 JSON 响应体（如代理返回的 HTML 错误页） */
  }
  if (resp.status >= 500) return `后端服务不可用（HTTP ${resp.status}）。若是上传建库失败，也可能是前端代理中断了大文件请求——看后端日志里有没有对应请求`;
  return `请求失败（HTTP ${resp.status}）`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!resp.ok) throw new Error(await errorDetail(resp));
  return resp.json();
}

export const api = {
  listCourses: () => request<CourseOut[]>("/api/courses"),
  createCourse: (body: { name: string; chapter?: string; is_medical?: boolean }) =>
    request<CourseOut>("/api/courses", { method: "POST", body: JSON.stringify(body) }),
  deleteCourse: (id: string) => request<{ ok: boolean }>(`/api/courses/${id}`, { method: "DELETE" }),
  getOutline: (courseId: string) =>
    request<{ course_id: string; chapter: string; nodes: OutlineNode[] }>(
      `/api/courses/${courseId}/outline`
    ),
  getNode: (nodeId: string) => request<NodeOut>(`/api/nodes/${nodeId}`),
  /** 标为重点（1）/ 取消重点（0）。 */
  setPriority: (nodeId: string, priority: 0 | 1) =>
    request<{ ok: true; priority: number }>(`/api/nodes/${encodeURIComponent(nodeId)}/priority`, {
      method: "POST",
      body: JSON.stringify({ priority }),
    }),
  /** 教材原文：pages 为显式页码列表，如 "214,215,216"（见 textbookPagesOf）。 */
  textbookPages: (courseId: string, pages: string) =>
    request<{ pages: TextbookPage[] }>(
      `/api/courses/${encodeURIComponent(courseId)}/textbook/pages?pages=${encodeURIComponent(pages)}`
    ),
  insights: (courseId: string) =>
    request<Insights>(`/api/courses/${encodeURIComponent(courseId)}/insights`),
  cram: (courseId: string, state: CramState = "all") =>
    request<CramList>(`/api/courses/${encodeURIComponent(courseId)}/cram?state=${state}`),
  /** 急救清单导出下载地址（带上当前筛选 state）。 */
  cramExportUrl: (courseId: string, fmt: "xmind" | "pdf", state: CramState = "all") =>
    `${API_BASE}/api/courses/${encodeURIComponent(courseId)}/cram/export/${fmt}?state=${state}`,
  auditLogs: (courseId: string) => request<AuditLog[]>(`/api/courses/${courseId}/audit-logs`),
  getJob: (jobId: string) => request<JobOut>(`/api/ingest/${jobId}`),
  /** 这门课最近一次建库任务：建库页离开再回来时用它接上还在跑的进度。 */
  getCurrentJob: (courseId: string) =>
    request<{ job: JobOut | null }>(`/api/courses/${encodeURIComponent(courseId)}/ingest/current`),
  cancelJob: (jobId: string) =>
    request<{ ok: boolean }>(`/api/ingest/${jobId}/cancel`, { method: "POST" }),
  quizStart: (nodeId: string) =>
    request<{ session_id: string; question: string }>(`/api/nodes/${nodeId}/quiz/start`, {
      method: "POST",
    }),
  quizAnswer: (sessionId: string, text: string) =>
    request<QuizAnswerOut>(`/api/quiz/${sessionId}/answer`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  quizHint: (sessionId: string) =>
    request<{ level: number; hint: string }>(`/api/quiz/${sessionId}/hint`, { method: "POST" }),
  exportSummary: (courseId: string) =>
    request<{ total: number; passed: number; pending: number }>(
      `/api/courses/${courseId}/export/summary`
    ),
  /** clean：纯净版 .xmind——不带来源备注和掌握度标记，排除待确认节点（只对 xmind 有意义）。 */
  exportUrl: (
    courseId: string,
    fmt: "xmind" | "markdown" | "opml",
    includePending = true,
    clean = false
  ) =>
    `${API_BASE}/api/courses/${courseId}/export/${fmt}?include_pending=${includePending}${
      clean ? "&clean=true" : ""
    }`,
  getSettings: () => request<SettingsOut>("/api/settings"),
  putSettings: (body: SettingsIn) =>
    request<SettingsOut>("/api/settings", { method: "PUT", body: JSON.stringify(body) }),
  routingStatus: () => request<RoutingStatus>("/api/settings/routing-status"),
  resourceUrl: (courseId: string, src: string) =>
    `${API_BASE}/api/courses/${courseId}/resources/${src.split("/").pop()}`,
  listReview: (courseId: string) =>
    request<ReviewItem[]>(`/api/courses/${courseId}/review`),
  reviewPendingCount: () =>
    request<{ count: number }>("/api/review/pending-count"),
  resolveReview: (slideId: number, action: "caption" | "text_fallback" | "ignore", caption = "") =>
    request<{ ok: boolean; touched_nodes: number }>(`/api/review/${slideId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ action, caption }),
    }),
  testSettings: () =>
    request<{
      cloud: { ok: boolean; message: string };
      local: { ok: boolean; message: string };
    }>("/api/settings/test", { method: "POST" }),
};

/** 上传建库（multipart）。课件与教材至少一项；可选增强：课堂录音 audio_file、期末重点/真题 focus_files。 */
export async function startIngest(
  courseId: string,
  chapterName: string,
  pptx: File | null,
  pdf: File | null,
  extra: { audioFile?: File | null; focusFiles?: File[] } = {}
): Promise<{ job_id: string }> {
  if (!pptx && !pdf) throw new Error("至少上传教学课件或课程教材之一");
  const form = new FormData();
  form.append("chapter_name", chapterName);
  if (pptx) form.append("pptx_file", pptx);
  if (pdf) form.append("pdf_file", pdf);
  if (extra.audioFile) form.append("audio_file", extra.audioFile);
  for (const f of extra.focusFiles ?? []) form.append("focus_files", f);
  const resp = await fetch(`${API_BASE}/api/courses/${courseId}/ingest`, {
    method: "POST",
    body: form,
  });
  if (!resp.ok) throw new Error(await errorDetail(resp));
  return resp.json();
}

export const MASTERY_LABEL: Record<Mastery, string> = {
  unseen: "未学",
  weak: "薄弱",
  reviewing: "待巩固",
  mastered: "已掌握",
};

export const MASTERY_COLOR: Record<Mastery, string> = {
  unseen: "text-m-gray",
  weak: "text-m-red",
  reviewing: "text-m-amber",
  mastered: "text-m-green",
};

export const MASTERY_BG: Record<Mastery, string> = {
  unseen: "bg-m-gray",
  weak: "bg-m-red",
  reviewing: "bg-m-amber",
  mastered: "bg-m-green",
};
