/** 课程页地址。
 *
 * 桌面版（单个 exe）里前端是静态导出的，没有 Node 服务；静态导出不支持 `/course/[id]/study` 这样的动态路径段，
 * 所以课程 id 走查询参数：`/course/study?id=<课程 id>`。dev、Docker 版和桌面版用同一套地址。
 */
export type CourseView = "study" | "ingest" | "insights" | "cram" | "review";

export function coursePath(
  id: string,
  view: CourseView,
  query: Record<string, string | undefined> = {}
): string {
  const params = new URLSearchParams();
  params.set("id", id);
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined) {
      params.set(key, value);
    }
  }
  return `/course/${view}?${params.toString()}`;
}
