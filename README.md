# PaperFlow

**PaperFlow** 是一个本地优先（Local-first）的前沿 **Robotics & Embodied AI** 研究情报平台，聚合 **arXiv**、**Hugging Face Daily Papers**、**前沿实验室与公司博客**、**GitHub Releases** 以及可选的 **X (Twitter)** 实时动态，提供 **Apple Frosted Glass Web/PWA 界面**、**Linux Electron 桌面客户端** 与 **FastMCP Server**。

---

## 核心特性

1. **多模型自由接入（Multi-Provider AI Support）**
   自带任意 AI 账号或 API 即可运行，支持：
   - **本地 CLI 账号直连**：**Claude Code** (`claude`)、**OpenAI Codex CLI** (`codex`)、**Gemini CLI** (`gemini`)、**Antigravity CLI** (`agy`)
   - **官方 API**：**OpenAI API**、**Anthropic API**、**Gemini API**
   - **OpenAI 兼容接口**：**Ollama**、**vLLM**、**DeepSeek**、**OpenRouter** 等任意兼容端点
   - 无网络/无 Key 时可退化为离线 `heuristic` 模式浏览与检索。

2. **首次启动 3 步引导向导（First-Run Onboarding Wizard）**
   首次打开 Web / 桌面端自动弹出 3 步设置向导：
   - **步骤 1**：检测并连接你偏好的 AI 模型 / CLI / API Key；
   - **步骤 2**：按需开启或隐藏交互式桌面伴侣小宠物（Desktop Companion Pet）；
   - **步骤 3**：可选开启 X (Twitter) 追踪，支持本地 RSSHub 连接检测与 Cookie `auth_token` 导入指引。

3. **内容级语义准入审核（Content-Based Semantic Screening）**
   所有 X 推文与实验室博客文章在写入数据库前，都会基于你的 **Focus Directions（核心研究方向）** 与 **Anti-Interest Rules（反兴趣过滤规则）** 进行内容级 LLM 语义审核——拒绝仅靠关键词匹配引入的游戏促销、公关融资、网站导航页或水贴噪音；被拦截条目完整记录在 **Rejection Log（拦截审计日志）** 中，支持随时查看并一键恢复（Rescue）。

4. **每周新兴方向雷达（Weekly Emerging Topic Radar · `topic-radar`）**
   每周自动扫描近期 arXiv、Hugging Face、博客、X 信号与拦截日志，挖掘真正新兴的子方向、术语缩写与反复出现的噪音规则，推送至前端供多选审批（Human-in-the-Loop）；批准后自动同步更新 **arXiv 检索词**、**Blog/X 语义过滤规则** 与 **X 主题追踪列表**。

5. **按需深度精读、方法架构图与混合检索（Deep Reading, Diagrams & Hybrid RAG）**
   - **本地双引擎检索**：SQLite WAL + FTS5 全文检索 + LanceDB 本地向量混合检索（默认 `fastembed` ONNX `BAAI/bge-small-en-v1.5`，零 API 费用、离线可用）；
   - **高保真精读卡片**：遵循 `skills/paper-summarizer/SKILL.md` 的原文引证（FOCUS）规范，杜绝幻觉编造；
   - **16:9 SVG 方法图解**：支持 `paper-figure`（论文框架图）与 `sketchnote`（笔记手绘风）双风格按需生成；
   - **笔记导出**：支持一键导出到 **Obsidian** 与 **Notion**。

---

## 快速开始

### 1. 安装依赖（推荐 `uv`，亦支持标准 `venv`）

```bash
git clone <your-paperflow-repo-url> paperflow
cd paperflow

# 方式 A：使用 uv（推荐）
uv sync

# 方式 B：使用 Python 标准 venv（需要 Python >= 3.11）
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. 初始化环境配置

```bash
cp .env.example .env
```

按需编辑 `.env`：
- 若本机已登录 `claude`、`codex`、`gemini` 或 `agy` CLI，保持默认的 `PAPERFLOW_LLM_PROVIDER=auto` 即可自动识别；
- 或填入 `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY`，亦可配置 `OPENAI_BASE_URL` 接入 Ollama / OpenRouter / DeepSeek。

### 3. 构建前端（若尚未生成 `web/dist`）

```bash
cd web
npm install
npm run build
cd ..
```

### 4. 启动服务并完成首次向导

```bash
.venv/bin/paperflow serve
```

在浏览器打开 `http://127.0.0.1:8765`，按照内置的 **首次启动 3 步引导向导** 完成模型、桌面小宠物与可选 X 源配置，即可点击左下角「同步」或运行 `.venv/bin/paperflow ingest` 开始首次抓取。

> 如需局域网内其他设备访问，可在 `.env` 中设置 `PAPERFLOW_HOST=0.0.0.0` 或启动时传入 `--host 0.0.0.0`。

---

## 可选：通过自建本地 RSSHub 追踪 X (Twitter)

PaperFlow 支持通过官方 X API v2（`X_BEARER_TOKEN`）或**本机自托管 Docker RSSHub**（推荐，仅绑定 `127.0.0.1:1200`）追踪前沿机器人学者与实验室账号及主题。

1. 在 `.env` 中启用本地 RSSHub 地址：
   ```env
   RSSHUB_BASE_URL=http://127.0.0.1:1200
   ```
2. 启动本地 RSSHub + Redis 容器：
   ```bash
   cd deploy/rsshub
   docker compose up -d
   ```
3. 写入你的 X Cookie `auth_token`（建议使用独立小号；在浏览器登录 `x.com` -> F12 -> Application -> Cookies -> 复制 `auth_token` 值）：
   ```bash
   ./deploy/rsshub/set-x-token.sh <YOUR_X_AUTH_TOKEN>
   # 若容器访问 x.com 需要走本机代理，可附加第二个参数：
   # ./deploy/rsshub/set-x-token.sh <YOUR_X_AUTH_TOKEN> http://host.docker.internal:7890
   ```

> **安全提示**：`set-x-token.sh` 会自动以 `chmod 600` 权限将凭据写入 `deploy/rsshub/.env`，且 `.gitignore` 已强制忽略所有 `.env` 文件。请勿提交或分享任何 `.env` 文件。

---

## 可选：Linux Electron 桌面客户端

PaperFlow 提供独立的 Linux Electron 桌面壳（支持系统托盘、AppImage / `.deb` 打包、离线重连与快捷服务器切换）。

```bash
# 构建 Linux AppImage + .deb 安装包（产物位于 desktop/dist/）
bash desktop/scripts/build_linux.sh

# 可选：安装桌面快捷方式、图标与本地入口
bash desktop/scripts/install_remote_host.sh
```

- 默认连接本机 `http://127.0.0.1:8765`；
- 随时在应用内按 `Ctrl+,`（或右键系统托盘 ->「服务器设置」）切换至局域网内的 PaperFlow 后端地址（如 `http://<LAN-IP>:8765`）。

---

## 常用 CLI 命令与 MCP Server

### CLI 命令

```bash
paperflow serve                                  # 启动 Web/PWA 服务 + 内置每日定时抓取
paperflow ingest                                 # 抓取所有已启用数据源、语义过滤并评分入库
paperflow ingest --sources arxiv,blogs           # 仅抓取指定来源（arxiv,huggingface,blogs,social）
paperflow add-url https://arxiv.org/abs/...      # 手动收录指定论文或博客（可加 --deep-read）
paperflow deep-read <item_id>                    # 生成结构化深度精读卡片（遵循 paper-summarizer）
paperflow diagram <item_id> --style paper-figure # 生成 16:9 SVG 方法图解（paper-figure | sketchnote）
paperflow search "bimanual VLA"                  # 本地 LanceDB + FTS5 混合检索
paperflow ask "最近 VLA 在高频推理上有哪些做法？"   # 基于本地文献库的跨论文 RAG 问答
paperflow focus-profile                          # 查看当前核心方向与反兴趣过滤规则
paperflow discover-topics                        # 手动触发一次新兴研究方向雷达（topic-radar）
paperflow evolve-watchlist --dry-run             # 预览信息源生命周期演进评估
paperflow audit-db --dry-run                     # 对存量条目执行语义过滤审计（加 --apply 生效）
paperflow export-note <item_id> --target obsidian
paperflow export-note <item_id> --target notion
paperflow sync-drive --dry-run                   # 预览通过 rclone 同步数据库快照与本地归档
paperflow stats                                  # 查看本地库统计信息与当前 LLM Provider
paperflow mcp                                    # 以 stdio 模式启动 FastMCP Server
```

### 挂载 FastMCP Server（Claude Code / Codex / Antigravity / Cursor）

在你的 AI 客户端 MCP 配置中加入（请将路径替换为实际安装路径）：

```json
{
  "mcpServers": {
    "paperflow": {
      "command": "/path/to/paperflow/.venv/bin/paperflow",
      "args": ["mcp"]
    }
  }
}
```

---

## 常驻后台服务（systemd user services）

仓库提供了开箱即用的便携 `systemd --user` 单元文件（使用 `%h/paperflow` 与 `%t`，无需硬编码用户名）：

```bash
mkdir -p ~/.config/systemd/user
cp deploy/paperflow.service ~/.config/systemd/user/
cp deploy/systemd/paperflow-topic-radar.service ~/.config/systemd/user/
cp deploy/systemd/paperflow-topic-radar.timer ~/.config/systemd/user/

systemctl --user daemon-reload
systemctl --user enable --now paperflow.service
systemctl --user enable --now paperflow-topic-radar.timer
systemctl --user status paperflow.service paperflow-topic-radar.timer
```

> 默认假定仓库位于 `~/paperflow`；若克隆至其他路径，请相应修改 unit 文件中的 `WorkingDirectory` 与 `ExecStart`。

---

## 内置开源方法论 Skills 与致谢

本仓库 `skills/` 目录内置 4 套与模型无关（Model-Agnostic）的开源方法论技能，可直接被 PaperFlow 后端或 Claude Code / Codex / Gemini CLI / Antigravity / Cursor 复用：

- [`skills/paper-scoring/SKILL.md`](skills/paper-scoring/SKILL.md) — 防通胀 0–10 多维评分、红旗硬顶与自动精读路由标准
- [`skills/paper-summarizer/SKILL.md`](skills/paper-summarizer/SKILL.md) — 基于 FOCUS 原文引证的深度精读结构化模板
- [`skills/research-radar/SKILL.md`](skills/research-radar/SKILL.md) — 每日多源内容级语义准入审核与自演进信息源评估闭环
- [`skills/topic-radar/SKILL.md`](skills/topic-radar/SKILL.md) — 每周新兴研究方向、术语缩写与反兴趣噪音发现雷达

### 开源致谢

PaperFlow 的设计、交互组件与工作流受益于以下优秀开源项目：

- **[RSSHub](https://github.com/DIYgod/RSSHub)** — 本地自托管 RSS 桥接引擎
- **[open-mascot-studio](https://github.com/open-mascot-studio)** — 交互式 2D 桌面伴侣小宠物灵感与规范
- **[paper-craft-skills](https://github.com/zsyggg/paper-craft-skills)** — 论文方法架构图与手绘笔记风格 SVG 图解技能
- **[ui-skills](https://github.com/ibelick/ui-skills)** — 克制、高质感界面排版与动效规范
