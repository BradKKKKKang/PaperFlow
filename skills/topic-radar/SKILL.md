---
name: topic-radar
description: >-
  Run weekly automated or on-demand discovery of genuinely emerging research
  directions, technical acronyms, model paradigms, benchmarks, and recurring
  noise anti-rules adjacent to the user's core Embodied AI & Robotics Focus
  Directions (Robotics, Real2Sim, Sim2Real, VLA, WAM, Agentic Manipulation,
  Robotics Hand, RSI, Physics Simulation & Robot RL, Egocentric Data). Use this
  skill in PaperFlow to scan recent arXiv, Hugging Face, lab blog, and X
  technical signals plus screened rejections, output strictly grounded JSON
  proposals (new_topic, expand_aliases, new_anti_rule), and push them to
  PaperFlow's frontend for human-in-the-loop approval before dynamically
  expanding ingestion and semantic screening scope.
compatibility: >-
  Works with Claude Code, Codex CLI, Gemini CLI, Antigravity (agy), Cursor,
  OpenAI/Anthropic/Gemini/OpenAI-compatible APIs (including Ollama), and the
  PaperFlow local pipeline (`paperflow/pipeline/topic_radar.py`).
---

# Topic Radar — Weekly Emerging Research Direction Discovery Skill

A precision, human-in-the-loop **emerging topic & taxonomy radar** for **PaperFlow** covering frontier **Embodied AI & Robotics**. While `research-radar` tracks *which sources* to monitor and screens *daily items*, `topic-radar` runs weekly (via APScheduler + `paperflow-topic-radar.timer`) or on demand to discover *what new concepts, acronyms, sub-directions, and noise patterns* have emerged across the field — and proposes structured updates to the user's live Focus Profile for explicit approval in the frontend (`FocusTopicsModal.tsx`).

---

## 1. Governance Boundary & Human-in-the-Loop Contract

1. **No Silent Profile Mutation**: `topic-radar` proposals are ALWAYS created in `pending` state and pushed to PaperFlow's frontend UI (or explicit CLI review). Proposals **NEVER** auto-mutate `interest_topics`, `interest_anti_rules`, `config.yaml`, or active ingestion queries without explicit human approval.
2. **Skill Immutability**: Autonomous weekly discovery runs MUST ONLY produce proposal records — NEVER rewrite `SKILL.md` files.
3. **Atomic Downstream Scope Expansion (On User Approval)**:
   When the user explicitly approves a proposal via `FocusTopicsModal.tsx` (`POST /api/interests/proposals/review`) or CLI, PaperFlow atomically propagates the update across all five layers:
   - **SQLite Focus Profile**: Updates `interest_topics` or `interest_anti_rules` and increments `profile_version`.
   - **Config Mirror**: Syncs the approved state into `config.yaml` for inspectability and portability.
   - **Dynamic arXiv Scope**: Rebuilds targeted arXiv search queries from active topics' `arxiv_terms`.
   - **Live Semantic Audit & Scoring Prompts**: Injects updated topics, descriptions, aliases, and anti-rules into the AI / LLM Semantic Audit Gate (`semantic_filter.py`, supporting Claude Code, Codex, Gemini, OpenAI, Anthropic, or OpenAI-compatible models) for X/Blogs/Papers and Tier-1 scoring (`paper-scoring`).
   - **Active X Watchlist Queries**: Updates or registers `x_topic_focus_*` watchlist queries in `watchlist_sources` from approved `x_query_terms` (strictly on X via local RSSHub — **never** Bluesky/ATProto).
4. **60-Day Dismissal Cooldown**: Dismissed proposals are persisted with timestamps; `topic-radar` MUST suppress any re-proposal of the same topic, slug, alias, or anti-rule for **60 days**.

---

## 2. Core Focus Directions Baseline (Reference Anchor)

At runtime, PaperFlow injects the live active `interest_topics`, `interest_anti_rules`, and 60-day dismissed proposals from SQLite (`paperflow/pipeline/interest_profile.py`). The user's foundational Focus Directions anchor all novelty and adjacency judgments:

| Focus Direction | Technical Scope & Anchor Concepts |
| :--- | :--- |
| **Robotics** | Generalist robot learning, visuomotor control, humanoid/bimanual/mobile manipulation, embodied foundation models. |
| **Real2Sim** | 3DGS/4DGS interactive scene reconstruction, articulated asset digitization, physical system identification, real-to-sim digital twins. |
| **Sim2Real** | Zero-shot/few-shot transfer, adaptive domain randomization, privileged teacher-student distillation, dynamics/visual alignment. |
| **VLA** | Vision-Language-Action policies, action tokenization/chunking, diffusion/flow-matching action heads, cross-embodiment co-training. |
| **WAM** | World Action Models & interactive video/latent Robot World Models coupled with control, planning, or policy evaluation. |
| **Agentic Manipulation** | Embodied multi-step task planning, VLM/LLM tool-using & self-correcting manipulation agents, long-horizon failure recovery, closed-loop agentic Real2Sim2Real. |
| **Robotics Hand** | Multi-fingered dexterous hands, in-hand reorientation, tactile/contact-rich manipulation, hand retargeting, anthropomorphic hand design & control. |
| **RSI** | Robot Self-Improvement / Real-Sim-Interactive / Recursive Self-Improvement: autonomous real-world practice, physical self-play, iterative Real2Sim2Real policy refinement, online RL post-training, automated data flywheels. |
| **Physics Simulation & Robot RL** *(linked pillar)* | Isaac Lab/Sim, MuJoCo/MJX, Genesis, Newton, differentiable physics, whole-body control (`WBC`), contact-rich RL. |
| **Egocentric Human-to-Robot Data** *(linked pillar)* | `Ego-Data`, UMI, hand-object interaction, human-to-robot kinematic/action retargeting, wearable/teleop scaling datasets. |

---

## 3. Three Proposal Types

Every emitted proposal MUST be classified into exactly one of three types:

| `proposal_type` | When to Emit | `target_topic_id` | Concrete Examples |
| :--- | :--- | :--- | :--- |
| **`new_topic`** | A genuinely new emerging sub-direction, paradigm, or high-momentum technical subfield adjacent to existing Focus Directions that warrants its own semantic slot, arXiv queries, and X queries. | `""` (empty string) | *Visuotactile Foundation Models*, *VLA Post-Training RL*, *Whole-Body Teleop Retargeting*, *Implicit Action Chunking* |
| **`expand_aliases`** | High-signal emerging acronyms, model families, frameworks, or benchmark names that clearly belong inside an *existing* Focus Direction rather than warranting a separate top-level topic. | Exact ID/slug of an active `interest_topics` entry | Adding newly coined `WAM` benchmark/architecture acronyms to `WAM`, or a new self-play/flywheel term to `RSI` |
| **`new_anti_rule`** | A recurring off-domain noise pattern repeatedly observed in recent fetches or `screened_rejections` that should be blocked cleanly by the AI / LLM Semantic Audit Gate. | `""` (empty string) | Recurring consumer GPU gaming promo campaigns, non-robotics crypto/stock bot patterns, enterprise SaaS wrapper spam |

---

## 4. Anti-Duplicate, Anti-Hype & Grounding Guardrails (Mandatory)

1. **Active-Profile & Cooldown Diffing**:
   - Compare every candidate against ALL active `interest_topics` (name, slug, description, aliases, `arxiv_terms`, `x_query_terms`), ALL active `interest_anti_rules`, AND all proposals dismissed within the past **60 days**.
   - Reject duplicates outright. If a candidate overlaps heavily with an active topic but introduces genuinely new concrete technical acronyms or benchmark names, downgrade it from `new_topic` to `expand_aliases` targeting that existing topic.
2. **Strict Anti-Buzzword Filter**:
   - **NEVER** propose generic or vague buzzwords (`"AI"`, `"LLM"`, `"AGI"`, `"GenAI"`, `"Robotics AI"`, `"Embodied AI"`, `"Deep Learning"`, `"Machine Learning"`, `"Autonomous Systems"`).
   - Every proposed topic or alias must name a **specific technical paradigm, mechanism, architecture class, benchmark, or concrete noise category** that improves retrieval precision and semantic discrimination.
3. **Verifiable Evidence Grounding (Zero Fabrication)**:
   - Every proposal MUST include `>= 1` verifiable artifact (`evidence[]`) drawn **exclusively** from the scanned window (recent arXiv papers, Hugging Face Daily Papers/Models, frontier lab technical blogs, technical X posts/threads, or `screened_rejections` samples for `new_anti_rule`).
   - **Zero fabrication**: Never invent paper titles, arXiv IDs, URLs, or X posts. If a candidate idea lacks verifiable evidence in the scanned corpus, drop it.
4. **High-Leverage Volume Discipline (3–6 Proposals)**:
   - Prefer **3–6 crisp, high-leverage proposals** per weekly cycle over bloated, low-value lists.
   - Returning **0–2 proposals** in a quiet week is explicitly encouraged; never pad to hit a quota.
5. **Context-Anchored Query Hygiene**:
   - `arxiv_terms`: Use exact, discriminating phrases suitable for arXiv title/abstract search (avoid single ambiguous words like `"hand"`, `"world"`, `"agent"`, `"RSI"` without robotics context — e.g., use `"dexterous robotic hand"`, `"world action model"`, `"robot self-improvement"`).
   - `x_query_terms`: ALWAYS pair ambiguous acronyms/terms with explicit robotics/embodied context (e.g., `"VLA" robot OR manipulation`, `"RSI" robotics OR policy`, `"WAM" robotics OR world action model`) so RSSHub X queries avoid stock/finance/gaming collisions.

---

## 5. Weekly Discovery Workflow

1. **Load Live Context**: Ingest current active `interest_topics`, `interest_anti_rules`, and 60-day dismissed proposal history (`interest_profile.py`).
2. **Scan 7–14 Day Multi-Source Window**:
   - High-scoring & newly arrived items from **arXiv**, **Hugging Face**, **frontier Robotics/AI Blogs**, **GitHub Releases**, and **X** (`social`).
   - Recent **`screened_rejections`** records (to detect both recurring off-domain noise patterns for `new_anti_rule` AND emerging legitimate robotics jargon that may have been under-recognized).
3. **Cluster & Contrast**: Extract emerging terms/acronyms/sub-directions appearing with concrete technical artifacts; contrast against active Focus Directions and dismissed cooldown list.
4. **Verify & Prune**: Enforce >= 1 real evidence item per proposal, check buzzword/duplicate bans, refine `arxiv_terms` & robotics-anchored `x_query_terms`, rank by `novelty_score`, and keep the top 3–6 highest-leverage proposals.
5. **Emit Strict JSON**: Output ONLY the valid JSON object matching Section 6 for `TopicRadar` parsing and frontend persistence.

---

## 6. Strict JSON Output Schema (Matches Backend `TopicRadar` Parser)

Output **ONLY** a single valid JSON object matching this exact schema (no markdown prose outside JSON when invoked by the pipeline):

```json
{
  "summary_zh": "本周领域趋势一句话总览",
  "proposals": [
    {
      "topic_slug": "snake_case_slug",
      "name": "Concise Bilingual or English Term",
      "proposal_type": "new_topic | expand_aliases | new_anti_rule",
      "target_topic_id": "",
      "summary_zh": "1-2句简体中文解释该新名词/方向是什么",
      "rationale_zh": "1-2句简体中文说明为何本周值得关注及与现有方向的关联",
      "description": "Detailed semantic description used by the AI / LLM semantic filter for matching content",
      "aliases": ["Acronym1", "Phrase2"],
      "arxiv_terms": ["exact phrase for arXiv query"],
      "x_query_terms": ["phrase paired with robotics context for X"],
      "evidence": [
        {
          "title": "Exact Paper or Post Title",
          "url": "https://...",
          "source": "arxiv | huggingface | blog | social",
          "note": "Brief relevance note"
        }
      ],
      "novelty_score": 0.85
    }
  ]
}
```

### Field Contracts
- `summary_zh`: Concise single-sentence Simplified Chinese overview of this week's emerging trends across the user's Focus Directions.
- `topic_slug`: Lowercase `snake_case` unique slug (e.g., `visuotactile_foundation_models`, `vla_online_rl_post_training`, `anti_geforce_gaming_promo`).
- `proposal_type`: Strictly one of `"new_topic"`, `"expand_aliases"`, or `"new_anti_rule"`.
- `target_topic_id`: Must match an active topic's exact ID/slug when `proposal_type == "expand_aliases"`; MUST be `""` for `"new_topic"` and `"new_anti_rule"`.
- `description`: Rich semantic definition directly consumed by PaperFlow's AI / LLM Semantic Audit Gate (`semantic_filter.py`) and Tier-1 scorer (`paper-scoring`) upon approval.
- `aliases`, `arxiv_terms`, `x_query_terms`: Arrays of concise strings (for `new_anti_rule`, `arxiv_terms` and `x_query_terms` may be `[]` while `aliases` lists characteristic noise phrases/patterns).
- `evidence`: Non-empty array (`>= 1` entry) with exact `title`, verifiable `url`, `source` in `{"arxiv", "huggingface", "blog", "social"}`, and concise `note`.
- `novelty_score`: Float in `[0.0, 1.0]` reflecting genuine technical novelty and leverage for the user's Focus Directions (`>= 0.70` recommended for inclusion).

---

## 7. Companion Skills
- **`skills/research-radar/SKILL.md`**: Daily content-based AI / LLM semantic screening (Inner Loop) and source-level watchlist evolution (Outer Loop).
- **`skills/paper-scoring/SKILL.md`**: Calibrated 0–10 Tier-1 scoring with live Focus Profile injection.
- **`README.md`**: Full setup guide, REST API (`/api/interests/*`), CLI (`discover-topics`, `focus-profile`), and MCP (`get_focus_profile`, `discover_weekly_topics`).
