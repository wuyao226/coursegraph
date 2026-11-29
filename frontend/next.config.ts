import type { NextConfig } from "next";

/**
 * 构建目标（环境变量 ZHIMAI_TARGET）：
 * - server（默认）：dev 和 Docker 版。需要 Node 服务：浏览器只请求同源的 /api/*，由下面的 rewrites 代理到后端
 *   （后端地址在构建期确定：Docker 镜像里默认是 http://api:8000，本地开发默认 127.0.0.1:8000）。
 * - static：桌面版（单个 exe）。导出成纯静态文件（out/），由 Python 后端直接托管，运行时不需要 Node；
 *   浏览器的 /api/* 请求天然就是同源直达后端。课程 id 走查询参数（见 src/lib/routes.ts），因为没有动态路径段。
 */
const target = process.env.ZHIMAI_TARGET === "static" ? "static" : "server";
const backend = process.env.BACKEND_URL || "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  // Docker 镜像 / static 导出用：构建出只含运行所需文件的 .next/standalone（static 则导出到 out/）；
  // 对本地 npm run dev 没有影响
  output: target === "static" ? "export" : "standalone",
  // 这两项依赖 Node 服务（部分预渲染 / 预取）：Next 明确禁止在静态导出里开 PPR（实测报 Invariant: PPR cannot be enabled in export mode）
  cacheComponents: target === "server",
  partialPrefetching: target === "server",
  // 静态导出没有图片优化服务；项目里本来就用 <img>，这里只是把 next/image 的优化关掉以防万一
  images: target === "static" ? { unoptimized: true } : undefined,
  experimental: target === "server" ? {
    // 上传建库是一次 multipart：课件 + 教材（扫描版教材常见几十到几百 MB）。Next 的代理默认只透传
    // 10MB，超出会截断请求并以 socket hang up 收场——浏览器只看到 500、后端日志里连请求都没有
    // （实测：6.1MB .ppt + 37.5MB 教材）。dev 与 standalone（Docker）都吃这个限制，必须放宽。
    proxyClientMaxBodySize: "1024mb",
  } : undefined,
  ...(target === "server"
    ? {
        rewrites(): { source: string; destination: string }[] {
          return [{ source: "/api/:path*", destination: `${backend}/api/:path*` }];
        },
      }
    : {}),
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
