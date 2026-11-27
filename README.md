# PaperFlow

**PaperFlow** 是一款**纯本地独立桌面应用（Standalone Desktop App）**，面向 **Robotics & Embodied AI** 前沿论文与研究资讯聚合，原生适配 **macOS（Apple Silicon / Intel）** 与 **Linux Ubuntu**，同时提供 **CLI** 与 **FastMCP Server**。

> **架构说明**：本仓库已完全收口为**单机独立 App 形态——不再提供独立网页端服务或内网端口页面，当前版本暂不支持多设备互通**。桌面应用内置打包好的前端界面（通过私有 `app://paperflow` 协议离线加载），启动时自动拉起受随机 Token 保护的本机临时回环引擎（`127.0.0.1`），退出时自动回收；所有 SQLite 数据库、LanceDB 向量索引与文献归档默认存放在本机 `./data/`，CLI 与 MCP 直接共享同一份本地数据库。

---

## 核心特性

1. **纯本地独立桌面 App（适配 macOS & Linux Ubuntu）**
   - **macOS**：原生适配 Apple Silicon (`arm64`) 与 Intel (`x64`)，支持 `.dmg` / `.zip` 打包、Dock 常驻与 `Cmd+,` 快捷键、自动识别 Homebrew / `~/.local/bin` 中的 CLI 工具。
   - **Linux Ubuntu**：原生打包 `.AppImage` 与 `.deb`（含无 FUSE 环境的 unpacked 自动回退）、系统托盘常驻、桌面与应用菜单图标。
   - **零网页端口暴露**：内置 UI 通过 Electron 私有 `app://paperflow` 协议加载，本地引擎仅在随机回环端口接受带会话 Token 的内部请求，不提供浏览器网页服务。

2. **本地优先存储 + 用户自主选择 Google Drive 备份**
   - **默认纯本地**：SQLite WAL + FTS5（`./data/paperflow.db`）、LanceDB 本地向量库（`./data/lancedb`，默认离线 `fastembed` ONNX `BAAI/bge-small-en-v1.5`，零 API 费用）以及本地 PDF / 精读笔记 / SVG 图解归档（`./data/archive`）。
   - **可选云备份**：在应用内「偏好设置 -> 2. 存储与桌面」或 `.env` 中，用户可自由选择「仅存放在本地（默认）」或「本地 + Google Drive 备份（基于 `rclone`）」。

3. **多模型自由接入 & 一键自动验证登录（Multi-Provider AI & Auto-Auth）**
   自带任意 AI 账号或 API 即可运行，支持：
   - **本地 CLI 账号直连**：**Claude Code** (`claude`)、**OpenAI Codex CLI** (`codex`)、**Gemini CLI** (`gemini`)、**Antigravity CLI** (`agy`)
     - 自动跨平台探测本机工具链路径（兼容 macOS Homebrew / Linux / `nvm` / `fnm` / `volta` / `pnpm` / `bun` / `~/.local/bin`），并实时探测登录态（已登录 / 待登录 / 未安装）；
     - 选中未登录模型后**自动拉起浏览器 OAuth 验证界面**（支持回调自动收敛、Claude 授权码内联提交与 Codex 设备码回退），未安装 CLI 还支持应用内一键安装并衔接登录，无需手动切到终端敲命令。
   - **官方 API**：**OpenAI API**、**Anthropic API**、**Gemini API**（附直达官方 Key 控制台入口）
   - **OpenAI 兼容接口**：**Ollama**、**vLLM**、**DeepSeek**、**OpenRouter** 等任意兼容端点
   - 无网络/无 Key 时可退化为离线 `heuristic` 模式浏览与检索。

4. **首次启动 3 步引导向导**
   - **步骤 1**：自动检测本机 AI CLI 与登录状态，选中即拉起浏览器验证或填入 API Key；
   - **步骤 2**：选择存储模式（仅本地 / 可选 Google Drive 备份）与桌面研究小宠物开关；
   - **步骤 3**：可选开启 X (Twitter) 追踪（本机 Docker RSSHub 或官方 X API v2）。

5. **内容级语义准入审核 & 每周新兴方向雷达 (`topic-radar`)**
   - 所有 X 推文与实验室博客文章在写入本地数据库前均经 LLM 内容级语义审核，拦截记录可在 **Rejection Log** 中一键恢复；
   - 每周自动扫描前沿信号并向应用内推送新兴子方向、术语别名与反兴趣规则提案，供勾选确认。

6. **按需深度精读、16:9 SVG 方法架构图与跨文献混合检索**
   - 遵循 `skills/paper-summarizer/SKILL.md` 的 FOCUS 原文引证规范；
   - 支持 `paper-figure` / `sketchnote` 双风格 SVG 方法图解生成；
   - 支持一键导出至 **Obsidian** 与 **Notion**。

---

## 快速开始（macOS & Linux Ubuntu）

### 1. 安装本地 Python 引擎环境（需要 Python >= 3.11、Node.js >= 20）

```bash
git clone https://github.com/BradKKKKKang/PaperFlow.git paperflow
cd paperflow

# 方式 A：使用 uv（推荐）
uv sync

# 方式 B：使用标准 venv
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 初始化本地配置（默认纯本地存储 + 自动探测本机 AI CLI）
cp .env.example .env
```

### 2. 直接启动桌面 App（macOS / Ubuntu 通用）

```bash
cd desktop
npm install
npm start
```

`npm start` 会自动构建并同步前端界面至 `desktop/renderer/`，随后启动原生 Electron 窗口并自动托管本机回环引擎。

---

## 打包安装为系统独立应用

### macOS（Apple Silicon `arm64` / Intel `x64`）

```bash
# 打包当前 Mac 架构的 .dmg 与 .zip（产物位于 desktop/dist/）
bash desktop/scripts/build_mac.sh

# 如需同时打包 arm64 + x64，或直接安装到 /Applications/PaperFlow.app：
bash desktop/scripts/build_mac.sh all
INSTALL_APP=1 bash desktop/scripts/build_mac.sh
```

> 若通过双击 `.dmg` 安装到 `/Applications/PaperFlow.app`，首次启动时如未自动定位到你克隆的代码目录，可在引导页点击「选择项目目录...」一键绑定。

### Linux Ubuntu（`.AppImage` + `.deb`）

```bash
# 一键构建前端、打包 Ubuntu AppImage + .deb 并安装桌面/应用菜单图标
bash desktop/scripts/build_ubuntu.sh
```

也可以直接通过 `dpkg` 安装生成的 `.deb` 包：

```bash
sudo apt install ./desktop/dist/paperflow_*_ubuntu_*.deb
```

---

## 可选：开启 Google Drive 归档备份（rclone）

PaperFlow 默认仅将数据存放在本机 `./data/`。如果你希望额外单向备份本地数据库快照与归档到自己的 Google Drive：

1. 安装 [rclone](https://rclone.org/install/) 并运行 `rclone config` 绑定你的 Google Drive（例如命名为 `gdrive`）；
2. 在桌面 App 内按 `Cmd+,`（macOS）或 `Ctrl+,`（Ubuntu）打开「偏好设置 -> 2. 存储与桌面」，选择 **「本地 + Google Drive 备份」** 并填写远端路径（如 `gdrive:PaperFlow`）；
3. 可直接在应用内点击「预检测试 / 立即备份」，或运行 CLI：
   ```bash
   .venv/bin/paperflow sync-drive --dry-run
   .venv/bin/paperflow sync-drive
   ```

---

## 可选：通过本机自建 RSSHub 追踪 X (Twitter)

PaperFlow 支持官方 X API v2（`X_BEARER_TOKEN`）或**本机自托管 Docker RSSHub**（仅绑定 `127.0.0.1:1200`）：

```bash
cd deploy/rsshub
docker compose up -d
./set-x-token.sh <YOUR_X_AUTH_TOKEN>
# 若需要本机代理可附加第二个参数：
# ./set-x-token.sh <YOUR_X_AUTH_TOKEN> http://host.docker.internal:7890
```

也可在桌面 App 首次引导第 3 步中直接粘贴 `auth_token` 并勾选一键启动本地容器。

---

## CLI 与 FastMCP Server（共享同一本地数据库）

```bash
paperflow ingest                                 # 抓取已启用数据源、语义过滤并评分入库
paperflow ingest --sources arxiv,blogs           # 仅抓取指定来源（arxiv,huggingface,blogs,social）
paperflow add-url https://arxiv.org/abs/...      # 手动收录论文或博客（可加 --deep-read）
paperflow deep-read <item_id>                    # 生成结构化深度精读卡片
paperflow diagram <item_id> --style paper-figure # 生成 16:9 SVG 方法图解（paper-figure | sketchnote）
paperflow search "bimanual VLA"                  # 本地 LanceDB + FTS5 混合检索
paperflow ask "最近 VLA 在高频推理上有哪些做法？"   # 跨论文 RAG 问答
paperflow focus-profile                          # 查看核心方向与反兴趣过滤规则
paperflow discover-topics                        # 手动运行每周新兴方向雷达（topic-radar）
paperflow evolve-watchlist --dry-run             # 预览信息源演进评估
paperflow audit-db --dry-run                     # 审计存量条目语义过滤（加 --apply 生效）
paperflow export-note <item_id> --target obsidian
paperflow export-note <item_id> --target notion
paperflow sync-drive --dry-run                   # 预览可选 Google Drive 备份
paperflow stats                                  # 查看本地库统计与当前 LLM Provider
paperflow mcp                                    # 以 stdio 模式启动 FastMCP Server
```

### 挂载 FastMCP Server（Claude Code / Codex / Antigravity / Cursor）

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

## 内置开源方法论 Skills 与致谢

- [`skills/paper-scoring/SKILL.md`](skills/paper-scoring/SKILL.md) — 防通胀 0–10 多维评分、红旗硬顶与自动精读路由标准
- [`skills/paper-summarizer/SKILL.md`](skills/paper-summarizer/SKILL.md) — 基于 FOCUS 原文引证的深度精读结构化模板
- [`skills/research-radar/SKILL.md`](skills/research-radar/SKILL.md) — 每日多源内容级语义准入审核与自演进信息源评估闭环
- [`skills/topic-radar/SKILL.md`](skills/topic-radar/SKILL.md) — 每周新兴研究方向、术语缩写与反兴趣噪音发现雷达

致谢：**[RSSHub](https://github.com/DIYgod/RSSHub)** · **[open-mascot-studio](https://github.com/open-mascot-studio)** · **[paper-craft-skills](https://github.com/zsyggg/paper-craft-skills)** · **[ui-skills](https://github.com/ibelick/ui-skills)**
