"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { CourseCard } from "@/components/CourseCard";
import { TopBar } from "@/components/TopBar";
import { coursePath } from "@/lib/routes";

/** S1 课程工作台：课程列表 + 掌握度总览 + 新建（GUI §三）。 */
export default function CourseBoard() {
  const router = useRouter();
  const qc = useQueryClient();
  const { data: courses, isLoading } = useQuery({ queryKey: ["courses"], queryFn: api.listCourses });
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [chapter, setChapter] = useState("");
  const [isMedical, setIsMedical] = useState(false);

  const create = useMutation({
    mutationFn: () =>
      api.createCourse({ name, chapter: chapter || "第1章", is_medical: isMedical }),
    onSuccess: (course) => {
      qc.invalidateQueries({ queryKey: ["courses"] });
      setCreating(false);
      setName("");
      setChapter("");
      setIsMedical(false);
      router.push(coursePath(course.id, "ingest"));
    },
  });

  return (
    <div className="flex min-h-screen flex-col">
      <TopBar />
      <main className="mx-auto w-full max-w-5xl flex-1 p-6">
        <div className="mb-4 flex items-center justify-between">
          <h1 className="text-xl font-semibold">我的课程</h1>
          <button
            type="button"
            onClick={() => setCreating((v) => !v)}
            className="rounded bg-brand px-3 py-1.5 text-sm text-white hover:bg-brand-deep"
          >
            + 新建课程
          </button>
        </div>

        {creating ? (
          <form
            className="mb-6 flex flex-wrap items-end gap-3 rounded-lg border border-line bg-surface p-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (name.trim()) create.mutate();
            }}
          >
            <label className="flex flex-col gap-1 text-sm">
              课程名称
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="如：计算机网络"
                className="w-56 rounded border border-line px-2 py-1.5 outline-none focus:border-brand"
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              当前章节
              <input
                value={chapter}
                onChange={(e) => setChapter(e.target.value)}
                placeholder="如：第3章 传输层"
                className="w-56 rounded border border-line px-2 py-1.5 outline-none focus:border-brand"
              />
            </label>
            <label className="flex items-center gap-1.5 pb-2 text-sm">
              <input type="checkbox" checked={isMedical} onChange={(e) => setIsMedical(e.target.checked)} />
              医学课 🩺
            </label>
            <button
              type="submit"
              disabled={create.isPending}
              className="rounded bg-brand px-3 py-1.5 text-sm text-white hover:bg-brand-deep disabled:opacity-50"
            >
              {create.isPending ? "创建中…" : "创建并去上传"}
            </button>
          </form>
        ) : null}

        {isLoading ? (
          <p className="text-sm text-muted">加载中…</p>
        ) : courses && courses.length > 0 ? (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {courses.map((c) => (
              <CourseCard key={c.id} course={c} />
            ))}
          </div>
        ) : (
          <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed border-line py-16 text-center">
            <p className="text-4xl" aria-hidden>
              🗺️
            </p>
            <p className="text-muted">上传第一份课件，生成你的知识地图</p>
            <button
              type="button"
              onClick={() => setCreating(true)}
              className="rounded bg-brand px-4 py-2 text-sm text-white hover:bg-brand-deep"
            >
              上传课件开始
            </button>
          </div>
        )}
      </main>
    </div>
  );
}
