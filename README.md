# 知脉 CourseGraph

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB.svg)](https://www.python.org/)
[![Next.js](https://img.shields.io/badge/Next.js-16-black.svg)](https://nextjs.org/)

把一章「课件 + 教材」变成一张**页码可验证、原图可嵌入、还能盯着你学绿**的结构化知识导图。

知脉 CourseGraph 是一个课程知识对齐与备考伴学智能体：上传一章课件（PPT / PPTX / PDF）与教材 PDF，自动完成章节对齐、知识点抽取和层次化导图生成，并提供溯源、费曼抽查、掌握度追踪、考前急救清单与 XMind 导出。

## 功能

- **双源对齐**：以课件为骨架、教材为血肉。每个知识点带教材物理页码与 slide 页码，点开节点可回看教材原文和 slide 原图。
- **扫描版教材兜底**：PyMuPDF 读不到文字的页自动改用云端视觉模型逐页转录；本机装了 MinerU 则优先用 MinerU。
- **层次化导图**：章 → 节 → 方面 → 概念 → 事实 → 事实的取值，逐层细化；一个节点只写一条信息（分类标签 / 知识点 / 细节三种节点，不写正文段落）。
- **结构骨架**：节的层级由课件「目录」页与教材节名归并而成（规则优先 + 一次模型归类，带连续性校验），总结性的节下面才是小节，不再把小节平铺在章下。
- **层次感闸门**：每一节都按手做导图的参照数字量一遍（最深层数、深层节点占比、有下级的节点占比、哪些知识点一步到底），明显偏浅的带着指标回炉一轮；新版要过硬闸门且确实更深才采用，仍偏浅的如实记「已放行」。
- **双层质量闸门**：确定性校验（页码 / 引文 / 结构）+ 语义审计（错误内容直接改写，全部留审计日志）；入库后再做一遍全量终检（图文件、空标题节点、层数），能安全修的就地修，其余标待人工确认。
- **原图嵌入**：嵌入图直提 + 视觉模型定位裁剪。裁图先让视觉模型回看一眼（完整 / 干净 / 清晰），不合格重裁一次，仍不合格不嵌；图挂在它所解释的概念之下。逐页视觉理解逐页对账，因临时故障漏读的页补读一轮。
- **备考闭环**：费曼抽查（出题 / 追问 / 判分）、掌握度红黄绿、遗忘衰减、考前急救清单（清单 + PDF 手册）。
- **导出**：原生 `.xmind`（含原图和掌握度标记；可勾选**纯净版**——不带来源备注与标记、不含待确认节点）、Markdown、OPML。
- **模型自由**：任意 OpenAI 兼容端点；支持纯本地 Ollama，以及 `cloud_first` / `hybrid` / `local_only` 三档路由。
- **桌面版**：PyInstaller 单文件 exe，内置前端与样板课，不装 Python / Node 也能运行（Windows）。

## 工作流

```
课件 PPT/PPTX/PDF ─┐
                    ├─ 入库渲染 → 逐页提取 → 目录对齐 → 按节精读 → 质量闸门 → XMind 打包
教材 PDF ───────────┘        │                       │
                             └ 扫描页云端转录         └ 页码溯源 / 引文核验
```

## 技术栈

| 组成 | 技术 |
| :--- | :--- |
| 后端 | FastAPI · SQLAlchemy · SQLite · SSE 进度流 |
| 文档解析 | python-pptx · PyMuPDF ·（可选）MinerU |
| 前端 | Next.js · TypeScript |
| 模型 | OpenAI 兼容协议（默认智谱 GLM，另实测 DeepSeek）；Ollama 可选 |
| 打包 | PyInstaller（Windows 单文件 exe）· Docker Compose |

## 快速开始

**前置要求**：Python 3.11+（开发环境为 3.13）、Node.js 20+。可选：PowerPoint / WPS 或 LibreOffice（slide 渲染）、MinerU（扫描页精细解析）、Ollama（纯本地模型）。

### 1. 后端

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS / Linux: source .venv/bin/activate
pip install -r requirements.txt

cp ../.env.example .env      # Windows: copy ..\.env.example .env
# 编辑 .env，填入模型 API key
```

### 2. 前端

```bash
cd frontend
npm install
```

### 3. 一键启动

```bash
cd backend
python scripts/dev.py        # Windows venv: .venv\Scripts\python scripts/dev.py
```

浏览器打开 <http://localhost:3000>。后端从 8000 起自动顺延找可用端口，前端 `/api` 同源代理。

### Docker（编排已校验，未在 Linux 实机跑过）

```bash
cp docker.env.example docker.env    # 填 API key
WEB_PORT=3100 API_PORT=8100 docker compose up --build
```

## 配置

配置走环境变量或 `backend/.env`，界面「设置」里填写会覆盖前者。

| 变量 | 说明 | 默认 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 智谱 GLM 的 API key | — |
| `MODEL_STRONG` / `MODEL_FLASH` / `MODEL_VISION` | 强模型 / 快模型 / 视觉模型 | `glm-4.6` / `glm-4.5-flash` / `glm-4.5v` |
| `USE_CUSTOM_OPENAI` | 改用任意 OpenAI 兼容端点 | `false` |
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` | 自定义端点地址与 key | — |
| `OPENAI_MODEL_STRONG` / `_FLASH` / `_VISION` | 自定义端点上的三个模型名 | — |
| `STRONG_SUPPORTS_VISION` | 强模型能看图时，语义审计直接审原始 slide 图 | `false` |
| `LLM_JSON_MODE` | `auto`：优先 `response_format=json_object`，端点拒绝自动回退 | `auto` |
| `TEXTBOOK_OCR_MAX_PAGES` | 扫描版教材走云端转录的页数上限（0 = 不限） | `60` |
| `HIERARCHY_REPAIR_ROUNDS` | 层次感闸门：明显偏浅的节带着指标回炉的轮数（0 = 只报告、不回炉） | `1` |
| `FIGURE_REVIEW` | 裁图核验：裁完让视觉模型回看，不合格重裁一次、仍不合格不嵌（`false` = 裁了就用） | `true` |
| `OLLAMA_URL` / `LOCAL_VLM_MODEL` / `LOCAL_TEXT_MODEL` | 本地模型（未安装自动跳过） | `127.0.0.1:11434` / `qwen2.5vl:7b` / `qwen2.5:7b` |
| `DECAY_DAYS` | 已掌握节点超过 N 天未复习降为待巩固（0 = 关闭） | `7` |
| `DATABASE_URL` / `BACKEND_PORT` | 数据库与端口 | `sqlite:///./data/zhimai.db` / `8000` |
| `ASR_WHISPER_MODEL` | 课堂录音转写模型（需 `pip install -r requirements-asr.txt`） | `small` |

> `.env` 已被 `.gitignore` 忽略，请勿提交真实密钥。

## 使用流程

1. **新建课程** → 上传课件与/或教材 → 点「建库」，页面实时显示六个阶段的进度与日志。
2. **学习工作台**：左侧导图、中间节点详情、右侧教材原文抽屉；节点带页码溯源与原图。
3. **费曼抽查 / 复习**：答对掌握度变绿，答错转红；久未复习按 `DECAY_DAYS` 降级。
4. **备考**：考前急救清单（按考点优先级）、学情统计、XMind 导出。

## 项目结构

```
backend/
  app/
    api/         课程、建库、学习、复习、导出、设置等接口
    pipeline/    入库渲染 / 逐页提取 / 目录对齐 / 按节合成 / 质量闸门 / 视觉轨 / 扫描页转录
    services/    模型适配（三档路由）、伴学、掌握度、样板课导入
    export/      XMind / Markdown / OPML
  scripts/       开发启动、批量建库、样板课生成、桌面打包、评测工具
  samples/       自制示例课件、教材、课堂录音与样板课包
  tests/         pytest（离线 mock 跑通全流程）
frontend/        Next.js 界面（工作台 / 建库进度 / 学习三栏 / 学情 / 急救清单 / 设置）
docker-compose.yml
```

## 测试

```bash
cd backend
python -m pytest -q
```

测试默认不联网：模型调用被替换为桩实现，扫描页转录等路径用假视觉模型校验。

## 已知限制

- **单机单用户**：SQLite + 进程内后台任务，未做多用户并发与鉴权。
- **平台差异**：桌面版 exe 与托盘、PowerPoint/WPS COM 渲染只在 Windows 实测；Docker 编排未在 Linux 实机验证。
- **扫描页依赖模型**：云端转录需要配置视觉模型，且按页计费；几百页整本扫描书建议分章上传或安装 MinerU。
- **扫描版 PDF 作为课件**暂不支持自动转录（教材支持）。
- **导图偏细**：追求「课件骨架 + 教材血肉」的全覆盖，节点数比手写笔记多，暂无精简旋钮。
- **层次闸门的参照只有一份手做导图**：判定线取「参照 × 0.75」，阈值只在这一份样本上校准过；被判定偏浅的节会多一次合成调用。
- **裁图核验依赖视觉模型**：没有可用的视觉模型时不替你做决定，裁图按原样采用并注明没核验过。
- **本地小模型的核验等于盖章**：实测 3B 的本地视觉模型对每张裁图都判通过，挑不出有问题的图，也不会误丢；要真正起作用得用云端视觉模型。

## 许可证

[MIT](./LICENSE) © 2026 Liuzh
