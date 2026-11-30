"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api, startIngest } from "@/lib/api";
import { CoursePageShell } from "@/components/CoursePageShell";
import { ProgressStream } from "@/components/ProgressStream";
import { TopBar } from "@/components/TopBar";
import { useIngestStream } from "@/lib/sse";
import { coursePath } from "@/lib/routes";

/** S2 资料上传与建库（GUI §四）：必选校验 → SSE 六阶段 + 实时对齐流。 */
export default function IngestPage() {
  return (
    <CoursePageShell>
      {(id) => <IngestInner id={id} />}
    </CoursePageShell>
  );
}

function IngestInner({ id }: { id: string }) {
  const { data: courses } = useQuery({ queryKey: ["courses"], queryFn: api.listCourses });
  const course = courses?.find((c) => c.id === id);

  const [pptx, setPptx] = useState<File | null>(null);
  const [pdf, setPdf] = useState<File | null>(null);
  // 可选增强（无则跳过）：课堂录音（单选）/ 期末重点·真题（多选）
  const [audio, setAudio] = useState<File | null>(null);
  const [focusFiles, setFocusFiles] = useState<File[]>([]);
  const [chapter, setChapter] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [uploading, setUploading] = useState(false);

  // 离开建库页再回来：job_id 原先只存在组件状态里，切页就丢，表单又会回到「没传文件」的样子。
  // 查一下这门课最近一次任务：还在跑就接上（SSE 从 last_id=0 重放，进度和日志都会补回来）。
  const { data: currentJob } = useQuery({
    queryKey: ["currentJob", id],
    queryFn: () => api.getCurrentJob(id),
    enabled: !jobId,
  });
  useEffect(() => {
    const j = currentJob?.job;
    if (!jobId && j && j.status === "running") {
      setChapter((prev) => prev || j.chapter_name || "");
      setJobId(j.id);
    }
  }, [currentJob, jobId]);

  const reset = () => {
    setJobId(null);
    setError("");
    setPptx(null);
    setPdf(null);
    setAudio(null);
    setFocusFiles([]);
  };

  const { stages: initialStages } = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api.getJob(jobId!),
    enabled: !!jobId,
  }).data ?? { stages: [] };

  const stream = useIngestStream(jobId, initialStages);
  const ready = stream.done && stream.status === "done";
  const chapterName = chapter || course?.chapter || "本章";

  const begin = async () => {
    if (!pptx && !pdf) {
      setError("至少上传教学课件或课程教材之一；两者都有时效果最好（课件骨架 + 教材血肉）");
      return;
    }
    setError("");
    setUploading(true);
    try {
      // 可选增强字段有才追加：audio_file / focus_files
      const r = await startIngest(id, chapterName, pptx, pdf, {
        audioFile: audio,
        focusFiles,
      });
      setJobId(r.job_id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar courseId={id} backHref={coursePath(id, "study")} />
      <main className="mx-auto w-full max-w-3xl flex-1 p-6">
        <nav className="mb-2 text-sm text-muted">
          <Link href="/" className="hover:text-brand">
            {course?.name ?? "课程"}
          </Link>{" "}
          › 上传资料与建库
        </nav>

        {!jobId ? (
          <section className="rounded-xl border border-line bg-surface p-5">
            <div className="mb-4 flex flex-wrap items-end gap-3">
              <label className="flex flex-col gap-1 text-sm">
                本章名称
                <input
                  value={chapter}
                  onChange={(e) => setChapter(e.target.value)}
                  placeholder={course?.chapter || "如：第3章 传输层"}
                  className="w-64 rounded border border-line px-2 py-1.5 outline-none focus:border-brand"
                />
              </label>
            </div>

            <h3 className="mb-1 text-sm font-medium text-muted">建库资料（至少上传一项）</h3>
            <p className="mb-2 text-xs text-muted">
              两者都有时效果最好：课件提供章节骨架，教材补充细节与页码溯源；只有课件或只有教材也能建库，
              单源模式的页码溯源只用存在的那一种。
            </p>
            <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <FileDrop
                icon="📊"
                title="教学课件 (PPT / PDF)"
                hint="一章一个文件：.pptx / .pdf（文字可复制）；.ppt 自动转换"
                file={pptx}
                accept=".pptx,.pdf,.ppt"
                onPick={setPptx}
              />
              <FileDrop
                icon="📕"
                title="课程教材 (PDF)"
                hint="电子文字版最佳；只有教材时按教材目录分节；扫描版需本机装有 MinerU"
                file={pdf}
                accept=".pdf"
                onPick={setPdf}
              />
            </div>

            <h3 className="mb-2 text-sm font-medium text-muted">可选增强</h3>
            <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <EnhancePick
                icon="🎙"
                title="课堂录音"
                hint="音频本地转写；也支持已有转写 txt/srt/vtt"
                accept=".mp3,.m4a,.wav,.flac,.ogg,.txt,.srt,.vtt,.json"
                files={audio ? [audio] : []}
                multiple={false}
                onPick={(fs) => setAudio(fs[0] ?? null)}
                onRemove={() => setAudio(null)}
              />
              <EnhancePick
                icon="🎯"
                title="期末重点/真题"
                hint="PDF / Word / TXT / MD，可多选"
                accept=".pdf,.docx,.txt,.md"
                files={focusFiles}
                multiple
                onPick={setFocusFiles}
                onRemove={(i) => setFocusFiles((fs) => fs.filter((_, idx) => idx !== i))}
              />
            </div>

            <p className="mb-4 text-xs text-muted">
              ⚠ 仅限个人学习辅助使用 · 资料私有隔离
            </p>
            {error ? (
              <p role="alert" className="mb-3 text-sm text-m-red">
                {error}
              </p>
            ) : null}
            <button
              type="button"
              onClick={begin}
              disabled={uploading}
              className="rounded bg-brand px-4 py-2 text-sm text-white hover:bg-brand-deep disabled:opacity-50"
            >
              {uploading ? "上传中…" : "开始建库 →"}
            </button>
          </section>
        ) : (
          <section className="rounded-xl border border-line bg-surface p-5">
            <h2 className="mb-4 font-semibold">
              正在建库 · {course?.name} · {chapterName}
              {stream.stages.length === 0 ? "（连接进度流…）" : ""}
            </h2>
            <ProgressStream
              stages={stream.stages}
              alignments={stream.alignments}
              logs={stream.logs}
            />
            {stream.status === "error" ? (
              <p className="mt-4 rounded bg-m-red/10 p-3 text-sm text-m-red">
                建库出错：{stream.error}
              </p>
            ) : null}
            {stream.status === "cancelled" ? (
              <p className="mt-4 text-sm text-muted">已取消</p>
            ) : null}
            <div className="mt-5 flex flex-wrap gap-2">
              {ready ? (
                <>
                  <Link
                    href={coursePath(id, "study")}
                    className="rounded bg-brand px-4 py-2 text-sm text-white hover:bg-brand-deep"
                  >
                    进入学习 →
                  </Link>
                  <a
                    href={api.exportUrl(id, "xmind")}
                    className="rounded border border-line px-4 py-2 text-sm hover:border-brand hover:text-brand"
                  >
                    ⬇ 下载 .xmind
                  </a>
                </>
              ) : stream.done ? (
                <button
                  type="button"
                  onClick={reset}
                  className="rounded border border-line px-4 py-2 text-sm hover:border-brand hover:text-brand"
                >
                  {stream.status === "done" ? "建下一章 / 重新建库" : "重新上传建库"}
                </button>
              ) : (
                <button
                  type="button"
                  onClick={async () => {
                    await api.cancelJob(jobId);
                  }}
                  className="rounded border border-line px-4 py-2 text-sm text-muted hover:border-m-red hover:text-m-red"
                >
                  取消
                </button>
              )}
            </div>
          </section>
        )}
      </main>
    </div>
  );
}

function FileDrop({
  icon,
  title,
  hint,
  file,
  accept,
  onPick,
}: {
  icon: string;
  title: string;
  hint: string;
  file: File | null;
  accept: string;
  onPick: (f: File | null) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div>
      <button
        type="button"
        onClick={() => inputRef.current?.click()}
        className="flex w-full flex-col items-center gap-1 rounded-lg border border-dashed border-line p-4 text-center hover:border-brand"
      >
        <span className="text-xl" aria-hidden>
          {icon}
        </span>
        <span className="text-sm font-medium">{title}</span>
        <span className="text-xs text-muted">{hint}</span>
        {file ? (
          <span className="mt-1 rounded bg-m-green/10 px-2 py-0.5 text-xs text-m-green">
            ✓ {file.name}（{(file.size / 1024 / 1024).toFixed(1)}MB）
          </span>
        ) : null}
      </button>
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        hidden
        onChange={(e) => onPick(e.target.files?.[0] ?? null)}
      />
    </div>
  );
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)}KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)}MB`;
}

/** 可选增强上传（GUI §4.1）：点击选择文件；选中后以 chip 展示「名称 + 大小 + ✕ 移除」。 */
function EnhancePick({
  icon,
  title,
  hint,
  accept,
  multiple,
  files,
  onPick,
  onRemove,
}: {
  icon: string;
  title: string;
  hint: string;
  accept: string;
  multiple: boolean;
  files: File[];
  onPick: (files: File[]) => void;
  onRemove: (index: number) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  return (
    <div className="rounded-lg border border-dashed border-line p-3">
      <button
        type="button"
        onClick={() => inputRef.current?.click()}
        aria-label={`${title}：选择文件`}
        className="flex w-full flex-col items-center gap-1 rounded p-2 text-center hover:bg-brand/5"
      >
        <span className="text-xl" aria-hidden>
          {icon}
        </span>
        <span className="text-sm font-medium">{title}</span>
        <span className="text-xs text-muted">{hint}</span>
      </button>
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        multiple={multiple}
        hidden
        onChange={(e) => {
          onPick(Array.from(e.target.files ?? []));
          e.target.value = ""; // 允许再次选择同名文件触发 onChange
        }}
      />
      {files.length > 0 ? (
        <ul className="mt-2 space-y-1" aria-label={`${title}已选文件`}>
          {files.map((f, i) => (
            <li
              key={`${f.name}-${f.size}-${i}`}
              className="flex items-center gap-2 rounded bg-bg px-2 py-1 text-xs"
            >
              <span className="min-w-0 flex-1 truncate" title={f.name}>
                {f.name}
              </span>
              <span className="shrink-0 text-muted">{formatSize(f.size)}</span>
              <button
                type="button"
                aria-label={`移除 ${f.name}`}
                onClick={() => onRemove(i)}
                className="shrink-0 rounded px-1 text-muted hover:bg-m-red/10 hover:text-m-red"
              >
                ✕
              </button>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
