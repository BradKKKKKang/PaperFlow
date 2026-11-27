<div align="center">

<img src="web/public/icon.svg" width="88" height="88" alt="PaperFlow Icon" />

# PaperFlow

**面向 Robotics & Embodied AI 与前沿 AI 研究的纯本地独立桌面应用**

聚合多源论文与研究动态 · 内容级 LLM 语义过滤 · 0–10 防通胀评分 · 按需深度精读 · 16:9 方法架构图 · 本地混合检索与跨论文问答

[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Ubuntu%20Linux-18181B?style=flat-square)](https://github.com/BradKKKKKang/PaperFlow)
[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Node.js](https://img.shields.io/badge/Node.js-%E2%89%A520-339933?style=flat-square&logo=nodedotjs&logoColor=white)](desktop/package.json)
[![Electron](https://img.shields.io/badge/Desktop-Electron%2031-47848F?style=flat-square&logo=electron&logoColor=white)](desktop/package.json)
[![Local-First](https://img.shields.io/badge/Storage-Local--First%20(SQLite%20%2B%20LanceDB)-0A84FF?style=flat-square)](#storage)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](desktop/package.json)

[核心能力](#features) · [下载与安装教程](#install) · [首次启动向导](#onboarding) · [可选进阶配置](#optional) · [快捷键](#shortcuts) · [CLI 与 MCP](#cli-mcp) · [常见问题](#faq)

</div>

---

> [!NOTE]
> **纯本地独立桌面 App 架构（Local-First Standalone App）**
> PaperFlow 是一款**单机独立桌面应用**，原生适配 **macOS（Apple Silicon / Intel）** 与 **Linux Ubuntu**，同时内置 **CLI** 与 **FastMCP Server**。
> - **零网页端口暴露**：前端界面完整打包在桌面客户端内，通过 Electron 私有 `app://paperflow` 协议离线加载；应用启动时自动拉起受随机 Token 保护的本机临时回环引擎（`127.0.0.1`），退出时自动回收。
> - **零云数据库成本**：所有 SQLite 元数据、LanceDB 向量索引、本地 PDF 与精读图解均默认保存在本机 `./data/` 目录，也支持按需开启 Google Drive 备份。

---

<a id="features"></a>
## ✨ 核心能力

### 1. 全源研究雷达与 6 大频道聚合

PaperFlow 围绕 **Robotics & Embodied AI**（默认涵盖 `Robotics`、`Real2Sim`、`Sim2Real`、`VLA`、`WAM`、`Agentic Manipulation`、`Robotics Hand`、`RSI`、`Physics Simulation & Robot RL`、`Egocentric Data` 等核心方向，支持完全自定义）构建每日自动化研究情报流，内置 **99 个前沿精选关注源种子**：

| 频道分组 | 覆盖来源示例 | 能力亮点 |
| --- | --- | --- |
| **arXiv** | `cs.RO`、`cs.AI`、`cs.CV`、`cs.LG` + 自定义关注方向动态检索 | 每日定时拉取，结合 Focus Profile 自动扩展检索词 |
| **Hugging Face** | Hugging Face Daily Papers | 自动跟踪社区高热度论文与 Upvotes 排序 |
| **GitHub** | `openpi`、`Isaac-GR00T`、`cosmos`、`lerobot`、`IsaacLab`、`Genesis`、`mujoco` 等 | 自动捕捉前沿机器人开源框架与模型 Release 动态 |
| **Blog / Newsletter** | DeepMind、Google Research、NVIDIA、Physical Intelligence、Figure AI、Skild AI、1X、BAIR、SAIL、TRI 等 | 同时支持标准 RSS 与无 RSS 官网页面抓取 |
| **X (Twitter)** | 40+ 前沿实验室/学者账号 + 6 大领域主题词（可选开启） | 支持本机 Docker RSSHub 零费用追踪或官方 X API v2 |
| **手动收录（Else）** | 任意 arXiv 论文链接或技术博客 URL | 在应用内一键粘贴 URL 立即解析入库并可选触发精读 |

应用侧边栏提供 **6 大智能视图**（全部文献、今日精选、强烈推荐、已完成精读、星标收藏、未读）与 **6 大订阅频道**，支持按 **AI 相关度评分 / 真实发布时间 / 社区热度** 灵活排序。

---

### 2. 内容级语义审核、防通胀评分与动态研究方向

- **LLM 内容级语义准入过滤（`SemanticContentFilter`）**：所有 X 推文与实验室博客在写入数据库前均经过内容级语义审核，自动拦截消费硬件促销、融资/人事 PR、网站空壳导航页、无技术含量的社交水帖及非具身领域内容；被拦截条目保留在 **Rejection Log** 中，支持随时查看拦截理由并一键恢复（Rescue）。
- **防通胀 0–10 多维初筛评分**：遵循内置 [`paper-scoring`](skills/paper-scoring/SKILL.md) 评审标准，输出严格防通胀的 0–10 分相关度评分、推荐等级与中文速览（TL;DR）。
- **AI 关注方向自动优化（Focus Topic Optimizer）**：在「关注方向」中新增或编辑研究兴趣（哪怕只输入简短中文词组）时，AI 会自动补全中英文语义边界、标准术语别名、arXiv 学术检索词与 X 社区检索词，并一键同步生效至全源抓取范围。
- **每周前沿雷达（TopicRadar）与自演进关注列表（Watchlist Evolver）**：每周自动扫描前沿信号，向应用内推送「新兴子方向 / 扩展词库 / 屏蔽规则」提案，经你审阅勾选后动态扩展追踪边界；同时定期评估信息源信噪比，辅助清理失效或低质源。

---

### 3. 按需深度精读与 16:9 交互式方法架构图解

- **按需 Tier-2 深度精读**：点击「AI 精读」按需触发（支持内置控速排队与失败重试），遵循 [`paper-summarizer`](skills/paper-summarizer/SKILL.md) 的 FOCUS 原文引证规范，完整保留关键实验指标、对比基线、局限性标注与 **KaTeX 数学公式渲染**。
- **双风格 16:9 SVG 方法架构图**：基于 `paper-craft-skills` 规范，一键为论文生成清晰可读的矢量方法架构图，支持自由切换两种风格：
  - **学术论文框架图（`paper-figure`）**：严谨清晰的模块与数据流架构图；
  - **温暖手绘笔记风（`sketchnote`）**：直观易懂的视觉笔记图解。
- **专业看图体验**：内置深色模式 WCAG 对比度自适应、**QuickLook 全屏灯箱**（支持触控板捏合缩放与键盘快捷控制）以及一键导出下载。

---

### 4. 本地混合检索、跨文献 RAG 问答与笔记联动

- **零 API 费用混合检索**：底层采用 **SQLite WAL + FTS5** 与 **LanceDB 向量检索**双引擎融合，默认使用离线 `fastembed` ONNX 模型（`BAAI/bge-small-en-v1.5`），无需配置任何 Embedding API Key 即可毫秒级检索全库。
- **浮动 Ask AI 研究助手**：随时按 `Cmd/Ctrl + J` 呼出，支持在 **「整库跨论文问答」**（跨文献综述对比）与 **「当前文献问答」**（针对单篇论文追问细节）之间一键切换。
- **速记与知识库导出**：每篇文献支持本地速记（`Cmd/Ctrl + S` 保存）、阅读状态管理，并支持一键导出结构化 Markdown 精读卡片至 **Obsidian** 与 **Notion**。

---

### 5. 多模型自由接入 & 应用内一键 OAuth 自动登录（BYO AI）

PaperFlow 不绑定单一模型厂商，自带任意主流 AI 账号、API Key 或本地模型即可运行：

| 接入方式 | 支持列表 | 亮点特性 |
| --- | --- | --- |
| **本地 AI CLI 账号直连** | **Claude Code** (`claude`) · **OpenAI Codex CLI** (`codex`) · **Gemini CLI** (`gemini`) · **Antigravity CLI** (`agy`) | 自动跨平台探测本机工具链（兼容 macOS Homebrew / Linux / `nvm` / `fnm` / `volta` / `pnpm` / `bun` / `~/.local/bin`），实时探测登录状态；未登录时点击即可**自动拉起浏览器 OAuth 授权**（支持回调自动收敛、授权码提交与设备码回退）；未安装 CLI 支持应用内一键安装 |
| **官方 API** | **OpenAI API** · **Anthropic API** · **Google Gemini API** | 应用内直接填写 Key、内置推荐模型预设并支持连通性测试 |
| **OpenAI 兼容端点** | **Ollama** · **vLLM** · **DeepSeek** · **OpenRouter** 等 | 填写自定义 Base URL、Key 与模型名即可无缝接入本地或第三方大模型 |
| **离线降级模式** | `heuristic` 离线模式 | 无网络或暂未配置 AI 模型时，依然可流畅浏览、检索与管理本地文献库 |

---

### 6. 原生桌面质感、研究小宠物与数据主权

- **Apple 毛玻璃质感原生体验**：原生深浅色模式切换、自动记住窗口位置与缩放比例、单实例窗口聚焦；macOS 支持原生菜单栏与 Dock 常驻，Ubuntu 支持系统托盘常驻与桌面/应用菜单集成。
- **桌面研究陪伴小宠物（Research Mascot）**：内置基于 `open-mascot` 的可拖拽矢量小宠物，支持鼠标视线追踪，并根据同步、深度精读、画图与问答状态实时呈现情绪动画；点击顶部笑脸图标可打开 **Companion Studio** 切换 `Projected 3D` / `Rigged 2D`、7 种造型与 5 套配色（也可在偏好设置中随时关闭）。
- <a id="storage"></a>**数据主权与可选云备份**：数据默认 100% 保留在本机 `./data/`，不会写入任何第三方托管数据库；如需跨设备容灾，可在偏好设置中按需开启基于 `rclone` 的 **Google Drive 单向归档备份**。

---

<a id="install"></a>
## 📦 下载与安装教程

> PaperFlow 原生支持 **macOS（Apple Silicon `arm64` / Intel `x64`）** 与 **Linux Ubuntu（20.04 / 22.04 / 24.04 `x86_64`）**。

### 环境准备（Prerequisites）

| 依赖项 | 版本要求 | 说明 |
| --- | --- | --- |
| **Git** | 任意现代版本 | 用于拉取代码仓库 |
| **Python** | `>= 3.11` | 运行本地数据检索与 AI 引擎（推荐搭配 [`uv`](https://docs.astral.sh/uv/) 管理虚拟环境） |
| **Node.js & npm** | `>= 20` | 构建前端界面与 Electron 桌面应用 |
| **AI 账号或 API**（可选） | 任选其一 | Claude Code / Codex / Gemini / Antigravity CLI，或 OpenAI / Anthropic / Gemini / Ollama API |
| **Docker**（可选） | Docker Compose v2 | 仅当你希望通过本机 RSSHub 免费追踪 X (Twitter) 时需要 |
| **rclone**（可选） | 最新版 | 仅当你希望开启 Google Drive 归档备份时需要 |

---

### 第一步：下载源码并安装本地 Python 引擎（macOS & Ubuntu 通用）

```bash
# 1. 克隆仓库到本地
git clone https://github.com/BradKKKKKang/PaperFlow.git paperflow
cd paperflow

# 2. 创建虚拟环境并安装 Python 依赖
# 方式 A：使用 uv（推荐，速度最快）
uv sync

# 方式 B：使用 Python 标准 venv
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# 3. 初始化本地配置文件（默认纯本地存储 + 自动探测本机 AI CLI）
cp .env.example .env
```

---

### 第二步：启动或打包安装为系统桌面应用

根据你的操作系统与使用习惯，选择以下任意一种方式即可：

#### 方式 A：快速直接启动（macOS & Ubuntu 通用，最省事）

适合想立即体验或在源码目录下直接运行的用户：

```bash
cd desktop
npm install
npm start
```

> `npm start` 会自动安装并构建前端界面至 `desktop/renderer/`，随后弹出原生 Electron 桌面窗口并自动拉起本机回环引擎。

---

#### 方式 B：macOS 打包并安装为独立桌面 App（`.dmg` / `.app`）

在仓库根目录下执行：

```bash
# 1. 打包当前芯片架构（自动识别 Apple Silicon arm64 或 Intel x64）的 .dmg 与 .zip
bash desktop/scripts/build_mac.sh

# （可选）打包并直接安装到 /Applications/PaperFlow.app
INSTALL_APP=1 bash desktop/scripts/build_mac.sh

# （可选）同时构建 arm64 + x64 双架构安装包
bash desktop/scripts/build_mac.sh all
```

打包完成后，产物位于 `desktop/dist/`：
- `PaperFlow-1.0.0-mac-arm64.dmg` / `PaperFlow-1.0.0-mac-arm64.zip`（Apple Silicon M1/M2/M3/M4）
- `PaperFlow-1.0.0-mac-x64.dmg` / `PaperFlow-1.0.0-mac-x64.zip`（Intel Mac）

**安装使用**：
1. 若使用了 `INSTALL_APP=1`，可直接从「应用程序」或 Spotlight 启动 **PaperFlow**；
2. 否则双击生成的 `.dmg` 文件，将 **PaperFlow** 图标拖入 `Applications` 文件夹即可；
3. 若从 `.dmg` 独立安装且首次启动未自动识别本地仓库位置，点击界面中的 **「选择项目目录...」** 指向刚才克隆的 `paperflow` 目录即可完成绑定。

---

#### 方式 C：Linux Ubuntu 打包并安装（`.AppImage` / `.deb` / 应用菜单集成）

在仓库根目录下执行一键构建与安装脚本：

```bash
# 一键构建前端、打包 Ubuntu .AppImage 与 .deb，并自动注册应用菜单、桌面图标及 ~/.local/bin/paperflow
bash desktop/scripts/build_ubuntu.sh
```

脚本执行完毕后，你将获得：
- 打包产物：`desktop/dist/PaperFlow-1.0.0-ubuntu-x86_64.AppImage` 与 `desktop/dist/paperflow_1.0.0_ubuntu_amd64.deb`；
- 已自动配置好的 **应用菜单入口**、**桌面图标** 与命令行启动软链 `~/.local/bin/paperflow`（脚本会自动检测系统是否具备 `libfuse2` / `/dev/fuse`，若无 FUSE 环境将自动部署零 FUSE 的 `~/Applications/PaperFlow-runtime`，开箱即用）。

**如果你更偏好使用 `.deb` 或便携 `.AppImage` 手动安装**：

```bash
# 选项 1：通过 apt 安装 .deb 安装包（自动注册系统菜单与图标）
sudo apt install ./desktop/dist/paperflow_1.0.0_ubuntu_amd64.deb

# 选项 2：直接运行便携 .AppImage（需系统已安装 libfuse2）
chmod +x ./desktop/dist/PaperFlow-1.0.0-ubuntu-x86_64.AppImage
./desktop/dist/PaperFlow-1.0.0-ubuntu-x86_64.AppImage
```

---

### 更新升级到最新版本

```bash
cd paperflow
git pull
uv sync   # 若使用标准 venv 则运行: .venv/bin/pip install -e .

# macOS 重新打包并覆盖安装：
INSTALL_APP=1 bash desktop/scripts/build_mac.sh

# Ubuntu 一键重新构建、清理缓存并重启桌面应用：
bash desktop/scripts/refresh_desktop.sh
```

---

<a id="onboarding"></a>
## 🚀 首次启动 3 步引导向导

首次打开 PaperFlow 桌面应用时，会自动弹出 **3 步初始化向导**（后续随时可按 `Cmd+,` 或 `Ctrl+,` 重新打开「偏好设置」修改）：

1. **步骤 1 · 接入你的 AI 模型**
   - 自动检测本机已安装的 **Claude Code / Codex CLI / Gemini CLI / Antigravity CLI** 及登录态；
   - 选中任意 CLI 点击 **「验证登录」** 即可自动拉起浏览器完成 OAuth 授权，未安装也可在应用内一键安装；
   - 或切换至 API 标签页填入 **OpenAI / Anthropic / Gemini / Ollama / DeepSeek / OpenRouter** API Key 并一键测试连接。
2. **步骤 2 · 存储与桌面偏好**
   - 选择 **「仅存放在本地（默认）」** 或 **「本地 + Google Drive 备份」**；
   - 自由开关桌面研究小宠物（Research Mascot）。
3. **步骤 3 · 可选开启 X (Twitter) 追踪**
   - 保持关闭（仅追踪 arXiv / Hugging Face / GitHub / 前沿博客），或直接填写本机 Docker RSSHub `auth_token` 一键拉起容器，或填入官方 X API v2 Bearer Token。

完成向导后点击顶部 **「同步」**（或按 `Cmd/Ctrl + Shift + S`），PaperFlow 即开始拉取最新论文与前沿动态并完成自动语义审核与评分。

---

<a id="optional"></a>
## ⚙️ 可选进阶配置

<details>
<summary><b>1. 通过本机 Docker RSSHub 免费追踪 X (Twitter)</b></summary>

PaperFlow 支持官方 X API v2（在 `.env` 中配置 `X_BEARER_TOKEN`），也支持通过**本机自托管 Docker RSSHub**（仅监听 `127.0.0.1:1200`，内置 Redis 缓存）零费用追踪 X 账号与领域关键词：

```bash
cd deploy/rsshub
docker compose up -d

# 写入浏览器中 X 账号的 auth_token（仅保存在 gitignored 的 deploy/rsshub/.env，权限自动设为 600）
./set-x-token.sh <YOUR_X_AUTH_TOKEN>

# 如果你的网络环境需要本机代理，可附加第二个参数：
./set-x-token.sh <YOUR_X_AUTH_TOKEN> http://host.docker.internal:7890
```

> 也可以跳过手动命令，直接在桌面 App「偏好设置 -> 3. X 追踪」中粘贴 `auth_token` 并一键启动本地容器。

</details>

<details>
<summary><b>2. 开启可选 Google Drive 归档备份（rclone）</b></summary>

PaperFlow 默认仅将数据存放在本机 `./data/`。若希望单向备份 SQLite 快照与归档文件至 Google Drive：

1. 安装 [rclone](https://rclone.org/install/) 并执行 `rclone config` 绑定 Google Drive（例如命名为 `gdrive`）；
2. 在桌面 App 按 `Cmd+,` / `Ctrl+,` 打开「偏好设置 -> 2. 存储与桌面」，选择 **「本地 + Google Drive 备份」** 并填写远端路径（如 `gdrive:PaperFlow`）；
3. 直接在应用内点击 **「预检测试 / 立即备份」**，或通过命令行运行：

```bash
.venv/bin/paperflow sync-drive --dry-run
.venv/bin/paperflow sync-drive
```

</details>

<details>
<summary><b>3. 配置 Obsidian 与 Notion 一键导出</b></summary>

在项目根目录 `.env` 中填写以下对应配置后重启本地引擎即可在文献详情页一键导出精读卡片：

```dotenv
# Obsidian 本地库路径（支持直写 Vault 或 Local REST API）
OBSIDIAN_VAULT_PATH=~/Obsidian Vault
OBSIDIAN_SUBFOLDER=PaperFlow

# Notion Integration（需将对应 Database 共享给你的 Integration）
NOTION_API_KEY=secret_xxx
NOTION_DATABASE_ID=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

</details>

---

<a id="shortcuts"></a>
## ⌨️ 常用快捷键

| 功能 | macOS | Linux Ubuntu |
| --- | --- | --- |
| 聚焦混合搜索框 | `Cmd + K` | `Ctrl + K` |
| 打开 / 收起 Ask AI 跨论文问答 | `Cmd + J` | `Ctrl + J` |
| 保存当前文献速记 | `Cmd + S` | `Ctrl + S` |
| 打开偏好设置（AI / 存储 / X） | `Cmd + ,` | `Ctrl + ,` |
| 立即同步论文与资讯源 | `Cmd + Shift + S` | `Ctrl + Shift + S` |
| 重新加载 / 强制无缓存刷新 | `Cmd + R` / `Cmd + Shift + R` | `Ctrl + R` / `Ctrl + Shift + R` |
| 放大 / 缩小 / 重置界面缩放 | `Cmd + =` / `Cmd + -` / `Cmd + 0` | `Ctrl + =` / `Ctrl + -` / `Ctrl + 0` |
| 关闭当前弹窗或抽屉 | `Esc` | `Esc` |
| 彻底退出（同时回收本地引擎） | `Cmd + Q` | `Ctrl + Q` |

---

<a id="cli-mcp"></a>
## 🧩 CLI 与 FastMCP Server

CLI 与 MCP Server 与桌面应用共享同一份本地数据库（`./data/paperflow.db` 与 `./data/lancedb`），方便你在终端脚本或 AI 编程助手中直接调用文献库。

### 常用 CLI 命令

```bash
# 数据抓取与手动收录
paperflow ingest                                 # 抓取所有已启用数据源、语义审核并评分入库
paperflow ingest --sources arxiv,blogs           # 仅抓取指定来源（arxiv,huggingface,blogs,social）
paperflow add-url https://arxiv.org/abs/...      # 手动收录论文或博客（加 --deep-read 立即精读）

# 精读、图解、检索与跨文献问答
paperflow deep-read <item_id>                    # 生成 FOCUS 原文引证深度精读卡片（可加 --heavy）
paperflow diagram <item_id> --style paper-figure # 生成 16:9 SVG 方法图解（paper-figure | sketchnote）
paperflow search "bimanual VLA"                  # 本地 LanceDB + FTS5 混合检索
paperflow ask "最近 VLA 在高频推理上有哪些做法？"   # 跨论文 RAG 问答

# 关注方向、语义过滤与前沿雷达
paperflow focus-profile                          # 查看当前关注方向与反兴趣屏蔽规则
paperflow add-topic "触觉灵巧操作" --dry-run       # AI 自动优化中英文术语、arXiv 与 X 查询（去掉 --dry-run 保存）
paperflow optimize-topic <topic_id>              # 重新优化已有关注方向的语义边界与检索词
paperflow discover-topics                        # 手动运行每周新兴方向雷达（TopicRadar）
paperflow evolve-watchlist --dry-run             # 预览自演进关注列表健康评估
paperflow audit-db --dry-run                     # 审计存量数据语义过滤（加 --apply 生效，自动先备份）

# 导出、备份、诊断与 MCP
paperflow export-note <item_id> --target obsidian
paperflow export-note <item_id> --target notion
paperflow sync-drive --dry-run                   # 预览可选 Google Drive 备份
paperflow setup-status                           # 检查 AI Provider、本机 CLI 与环境状态
paperflow stats                                  # 查看本地库统计信息
paperflow mcp                                    # 以 stdio 模式启动 FastMCP Server
```

### 挂载 FastMCP Server（Claude Code / Codex / Antigravity / Cursor）

在你的 AI 客户端 MCP 配置中添加：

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

内置暴露 **14 个 MCP 工具**：`search_papers`、`get_daily_digest`、`get_paper_detail`、`trigger_deep_summary`、`generate_paper_diagram`、`ask_paper_library`、`ingest_url`、`export_to_note`、`list_watchlist`、`evolve_watchlist`、`get_focus_profile`、`discover_weekly_topics`、`add_focus_topic`、`optimize_focus_topic`。

---

<a id="faq"></a>
## ❓ 常见问题

<details>
<summary><b>macOS 首次打开本地打包的 PaperFlow.app 提示“已损坏”或“无法验证开发者”？</b></summary>

本地自编译打包的应用未经过 Apple Developer 商业公证，如遇 Gatekeeper 拦截，在终端执行一次隔离属性移除即可：

```bash
xattr -dr com.apple.quarantine /Applications/PaperFlow.app
```

</details>

<details>
<summary><b>Ubuntu 22.04 / 24.04 直接运行 .AppImage 报错 <code>dlopen(): error loading libfuse.so.2</code>？</b></summary>

有两种解决方式：
1. **推荐**：使用 `bash desktop/scripts/build_ubuntu.sh` 安装（自动识别无 FUSE 环境并回退为零 FUSE 运行时），或直接安装生成的 `.deb` 包：`sudo apt install ./desktop/dist/paperflow_1.0.0_ubuntu_amd64.deb`；
2. 若希望直接运行 `.AppImage`，安装系统 FUSE2 库即可（Ubuntu 22.04 执行 `sudo apt install libfuse2`，Ubuntu 24.04 执行 `sudo apt install libfuse2t64`）。

</details>

<details>
<summary><b>启动桌面应用时提示“未检测到本地 PaperFlow 项目目录 / .venv/bin/paperflow”？</b></summary>

独立桌面包需要关联你本地克隆的 Python 引擎仓库：
1. 确认已在仓库根目录运行过 `uv sync` 或 `pip install -e .`（生成 `.venv/bin/paperflow`）；
2. 在启动引导界面点击 **「选择项目目录...」**，选中包含 `paperflow/` 与 `config.yaml` 的本地目录，应用会自动记忆并在几秒内拉起本地引擎。

</details>

<details>
<summary><b>暂时没有配置任何 AI 账号或 API Key 可以先体验吗？</b></summary>

可以。你可以直接在引导页选择离线 `heuristic` 模式浏览、手动收录、本地全文/向量检索与导出笔记；也可以接入本机运行的 **Ollama**（选择 OpenAI 兼容接口并填写 `http://127.0.0.1:11434/v1`）实现完全离线的免费 AI 评分与精读。

</details>

---

## 📚 内置研究方法论 Skills 与开源致谢

PaperFlow 将核心学术评审、精读与情报追踪规范沉淀为可读、可改的内置 Skill 文档：

- [`skills/paper-scoring/SKILL.md`](skills/paper-scoring/SKILL.md) — 防通胀 0–10 多维评分、红旗硬顶与分级推荐标准
- [`skills/paper-summarizer/SKILL.md`](skills/paper-summarizer/SKILL.md) — 基于 FOCUS 原文引证的深度精读结构化模板
- [`skills/research-radar/SKILL.md`](skills/research-radar/SKILL.md) — 多源内容级语义准入审核与自演进信息源评估闭环
- [`skills/topic-radar/SKILL.md`](skills/topic-radar/SKILL.md) — 每周新兴研究方向、术语别名与反兴趣噪音发现雷达

致谢以下优秀开源项目与设计规范：
**[RSSHub](https://github.com/DIYgod/RSSHub)** · **[open-mascot-studio](https://github.com/0oooh/open-mascot-studio)** · **[paper-craft-skills](https://github.com/zsyggg/paper-craft-skills)** · **[ui-skills](https://github.com/ibelick/ui-skills)**

---

## 📄 License

本项目基于 [MIT License](desktop/package.json) 开源。
