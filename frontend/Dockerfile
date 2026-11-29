# 知脉 CourseGraph · 前端镜像（P6 · 6.2）：多阶段构建，运行镜像里只带 standalone 产物。
#
#   docker build -t zhimai-frontend frontend/
#   （一般直接用仓库根目录的 docker compose up --build）
#
# 浏览器只请求同源 /api，由 Next 的 rewrites 转发给后端服务。后端地址是在构建期写进产物的，
# 要换地址就带 ARG 重新构建：docker compose build --build-arg BACKEND_URL=http://别处:8000

FROM node:24-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:24-alpine AS builder
ARG BACKEND_URL=http://api:8000
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1 \
    BACKEND_URL=$BACKEND_URL
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:24-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0
RUN addgroup --system --gid 1001 nodejs \
    && adduser --system --uid 1001 nextjs

# standalone 产物默认不带 public 与 .next/static，要手动拷进来 server.js 才会提供它们
COPY --from=builder /app/public ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

USER nextjs
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:3000/"]
CMD ["node", "server.js"]
