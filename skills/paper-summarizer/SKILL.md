---
name: paper-summarizer
description: High-fidelity academic paper and research blog deep-reading skill for AI & Robotics (Embodied AI, VLA, CV, ML). Combines FOCUS direct-quote grounding with structured technical cards so zero metrics or caveats are lost.
---

# Paper Summarizer Skill (`paper-summarizer`)

Use this procedural contract whenever producing a **Tier-2 Deep Reading Card** for an academic paper (arXiv / conference PDF) or an industrial research blog post (Google DeepMind, NVIDIA, Physical Intelligence, etc.).

## Core Grounding Principles (Anti-Hallucination Rules)
1. **Strict Source Grounding (FOCUS Principle)**:
   - Never fabricate numbers, baselines, hardware specs, or benchmark names.
   - Preserve exact numbers (success rates, FPS, latency, parameter counts, dataset hours/episodes, GPU hours) and anchor key claims with **short verbatim quotes** or **section/table pointers** (e.g., `[Sec 3.2]`, `[Table 2]`, `"achieves 84.3% zero-shot success"`).
   - If a detail is NOT stated in the provided text/PDF, write `未披露 (Not stated)` instead of guessing.
2. **Signal Over Fluff**:
   - Skip generic background ("Large language models have achieved remarkable success...").
   - Focus on **what specifically changed**, **why prior methods failed**, **how the system actually works**, and **where it still breaks**.
3. **Bilingual Precision**:
   - Write the analysis in clear, crisp **Simplified Chinese**, keeping canonical technical terms, model names, dataset names, mathematical notation (LaTeX), and direct quotes in their original English.

---

## Required Output Structure (Markdown)

Produce clean Markdown following these exact sections:

### 1. 一句话核心洞察 (Core Takeaway)
- **解决什么痛点**：一句话说清前人方法的具体瓶颈。
- **核心创新点**：一句话说清本文的本质做法（不要列一堆修饰词）。
- **结论价值**：值不值得精读/复现，以及最适合借鉴到哪类任务中。

### 2. 问题设定与系统边界 (Problem Setup & Assumptions)
- **输入 / 输出模态**：例如多视角 RGB + 本体感知 + 语言指令 → 动作 Chunk / 关节力矩 / 潜空间轨迹。
- **关键假设与依赖**：是否需要相机标定、深度图、特定机器人构型、仿真器或海量遥操作数据？

### 3. 方法论拆解 (Methodology Deep Dive)
按模块逐步拆解架构与训练/推理流程：
- **架构与核心机制**：模型结构、关键模块交互、推理频率/延迟机制（如 Flow Matching、Diffusion Policy、Action Chunking、World Model、Test-Time Compute 等）。
- **关键公式与损失函数**：用标准 LaTeX 写出核心目标函数或关键变换，并解释每个符号的物理/算法含义（若原文为偏工程博客无公式，则拆解系统 Pipeline）。
- **数据管线与训练配方**：数据来源与规模（如 episode 数 / 小时数 / 混合比例）、预训练与微调阶段、算力/训练时长（标注原文出处或 `未披露`）。

### 4. 核心实验与关键事实表 (Key Experiments & Evidence)
- **评测环境与基线**：仿真基准（如 LIBERO, CALVIN, SimplerEnv, IsaacLab 等）或真机平台（具体机械臂/灵巧手/场景）及对比 Baseline。
- **核心结果表**：使用 Markdown 表格呈现最关键的定量对比结果（保留精确数值和提升幅度，标注表号/图号）。
- **关键消融结论 (Ablations)**：哪 2-3 个设计真正贡献了主要增益？嵌入 1-2 句原文关键引语佐证。

### 5. 局限性、失败案例与复现评估 (Limitations & Practical Critique)
- **作者承认的局限 + 批判性观察**：在 OOD 泛化、推理速度、数据效率、硬件成本或安全边界上的短板。
- **复现与落地难度**：代码/权重/数据是否开源？个人/小团队在单卡 RTX 3090 或小集群上能复现哪部分？

### 6. 延伸关联 (Connections & Follow-ups)
- 本文最核心依赖或直接对标的 2-4 篇前置工作，以及值得跟进的后续研究问题。
