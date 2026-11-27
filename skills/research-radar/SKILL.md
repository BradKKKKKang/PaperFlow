---
name: research-radar
description: >-
  Run scientifically rigorous daily research triage with content-based AI / LLM
  semantic screening (never keyword-only admission for X/Blogs) and periodic
  self-evolving watchlist curation across arXiv, Hugging Face Daily
  Papers/Models, frontier Robotics & AI company/lab blogs, GitHub Releases, and
  X/Twitter accounts & topics focused on the user's core Embodied AI & Robotics
  Focus Directions (Robotics, Real2Sim, Sim2Real, VLA, WAM, Agentic
  Manipulation, Robotics Hand, RSI, Physics Simulation & Robot RL, and
  Egocentric Data). Use this skill whenever an agent needs to semantically
  audit and screen daily papers/posts before DB admission, deduplicate and merge
  preprints with blogs/GitHub releases/X threads, score and rank items using
  positive/anti-interest contrast and hallucination-proof evidence grounding,
  record user star/dismissal feedback, or execute a weekly/monthly watchlist
  evolution audit (candidate source snowballing, SNR/exclusivity evaluation,
  probation promotion, and noise pruning). For weekly emerging-direction and
  acronym discovery pushed to the frontend, pair with `skills/topic-radar/SKILL.md`.
compatibility: >-
  Works with Claude Code, Codex CLI, Gemini CLI, Antigravity (agy), Cursor,
  OpenAI/Anthropic/Gemini/OpenAI-compatible APIs (including Ollama), and the
  PaperFlow local pipeline.
---

# Research Radar — Unified Paper Triage & Self-Evolving Watchlist Skill

A scientifically rigorous, two-loop research intelligence skill for **Embodied AI & Robotics** (synthesized from `AutoLLM/ArxivDigest`, `TideDra/zotero-arxiv-daily`, Scholar Inbox ACL 2025, `tigerless-labs/paper-radar`, `Galaxy-Dawn/claude-scholar`, `huangkiki/dailypaper-skills`, `K-Dense-AI/scientific-agent-skills`, `ethanbytes/Self-Evolving-Skill`, and `rohunvora/x-research-skill`):

1. **Inner Loop (Daily / On-Demand Semantic Triage)**: Multi-source ingestion -> **Content-Based AI / LLM Semantic Screening BEFORE DB Admission** (mandatory for X & Blogs; pure keyword-only admission is strictly banned) -> cross-source entity merging -> PRISMA-style `IC`/`EC` screening -> anti-popularity rubric scoring -> verbatim-quote grounding -> structured JSON + Markdown digest + active feedback & rejection-audit logging.
2. **Outer Loop (Periodic Watchlist & Taxonomy Evolution)**:
   - **Source Evolution (this skill, Workflow B)**: Snowball source discovery from high-signal hits -> probation sandbox -> Laplace-smoothed SNR & exclusivity audit -> promote/cooldown/prune lifecycle transitions.
   - **Weekly Emerging-Direction Discovery (`skills/topic-radar/SKILL.md`)**: Weekly discovery of genuinely new research sub-directions, acronyms/aliases, and recurring noise anti-rules pushed to PaperFlow's frontend (`FocusTopicsModal.tsx`) for human-in-the-loop approval before dynamically expanding arXiv, Blog, Hugging Face, and X scopes.

---

## 1. Governance Boundary (Immutability Rule)
`SKILL.md` defines immutable methodology and invariants. Autonomous evolution cycles MUST ONLY propose or write updates to living state files (`watchlist.yaml`, SQLite `watchlist_sources`, `feedback-log.jsonl`, `interest_topics`/`interest_anti_rules` via approved `topic-radar` proposals)—NEVER silently rewrite `SKILL.md`.

---

## 2. Domain Taxonomy & Explicit Screening Criteria (PRISMA IC/EC)

### 2.1 Core Research Pillars & Dynamic Focus Profile (Positive Interest Space)

> **Dynamic Runtime Source of Truth**: Live PaperFlow screening reads dynamically from the user's active SQLite **`interest_topics`** and **`interest_anti_rules`** (`paperflow/pipeline/interest_profile.py`, versioned by `profile_version`) rather than static keyword lists. Whenever a user approves a weekly `topic-radar` proposal or edits topics in `FocusTopicsModal.tsx`, both the AI / LLM Semantic Audit Gate (`semantic_filter.py`, supporting Claude Code, Codex, Gemini, OpenAI, Anthropic, or OpenAI-compatible models) and Tier-1 scoring immediately reflect the updated Focus Profile.

The foundational Focus Directions (8 core directions + 2 closely linked pillars) are:

| Pillar Code | Focus Direction | Scope & Concrete Technical Signals |
| :--- | :--- | :--- |
| `ROBOTICS` | **Robotics** | Generalist robot learning, visuomotor control, humanoid/bimanual/mobile manipulation, embodied foundation models, robot systems & hardware-software co-design. |
| `REAL2SIM` | **Real2Sim** | 3DGS/4DGS interactive scene reconstruction, articulated asset digitization, physical system identification (friction, mass, compliance), real-to-sim digital twins. |
| `SIM2REAL` | **Sim2Real** | Zero-shot/few-shot sim-to-real transfer, adaptive domain randomization, privileged teacher-student distillation, dynamics/visual alignment, real-world policy deployment from sim. |
| `VLA` | **VLA** | Vision-Language-Action policies, action tokenization/chunking, diffusion/flow-matching action heads, cross-embodiment co-training, VLM-to-action alignment. |
| `WAM` | **WAM** | World Action Models & interactive video/latent Robot World Models coupled with control, planning, physics-consistent dynamics forecasting, or neural-simulator policy evaluation. |
| `AGENTIC_MANIPULATION` | **Agentic Manipulation** | Embodied multi-step task planning, VLM/LLM tool-using & self-correcting manipulation agents, long-horizon failure recovery, closed-loop agentic Real2Sim2Real & automated task/reward/scene generation. |
| `ROBOTICS_HAND` | **Robotics Hand** | Multi-fingered dexterous hands, in-hand reorientation, tactile/contact-rich manipulation, hand retargeting, anthropomorphic hand design & dexterous control. |
| `RSI` | **RSI** | Robot Self-Improvement / Real-Sim-Interactive / Recursive Self-Improvement: autonomous real-world practice, physical self-play, iterative Real2Sim2Real policy refinement, online RL post-training, automated data flywheels. |
| `SIMULATION_RL` | **Physics Simulation & Robot RL** *(linked pillar)* | High-throughput physics engines (Isaac Lab/Sim, MuJoCo/MJX, Genesis, Newton), differentiable physics, GPU-parallel environments, whole-body control (`WBC`), offline-to-online & residual RL. |
| `EGO_DATA` | **Egocentric Human-to-Robot Data** *(linked pillar)* | Egocentric human video pretraining (`Ego-Data`), UMI, hand-object interaction, human-to-robot kinematic/action retargeting, wearable/tactile/teleop scaling datasets. |

### 2.2 Explicit Inclusion Criteria (`IC-*`)
- **`IC1` (Domain Alignment)**: Substantially advances `>= 1` active Focus Direction in `interest_topics` (anchored by the 8 core directions + 2 linked pillars above) OR falls within the designated **10–15% adjacent exploration budget** (tactile sensing, spatial/3D/video foundation models with concrete robotics transfer, frontier AI reasoning/agentic mechanisms relevant to embodied control).
- **`IC2` (Technical Artifact or Mechanism)**: Presents a concrete method, architecture, simulator, dataset, benchmark, engineering post-mortem, or reproducible open-source release — verified by reading the actual content, not merely matching a keyword string.

### 2.3 Hard Anti-Interest & Exclusion Criteria (`EC-*`)
- **`EC1` (Pure Non-Embodied Narrow Text/Web)**: Narrow chatbot/finance/legal/SaaS apps with zero algorithmic transfer to robotics, multimodal embodied foundation models, or physical world modeling.
- **`EC2` (Off-Domain Signal)**: Pure clinical/medical imaging, remote sensing, or unrelated consumer tech lacking generalist 3D/world-model/control breakthroughs.
- **`EC3` (Corporate PR / Marketing / Funding / Hiring / Stock Notices)**: Corporate press releases, funding/valuation rounds, executive or hiring announcements, earnings/stock/investor updates, partnership fluff, or sped-up demo teasers with zero technical mechanism, metrics, paper, or code.
- **`EC4` (Low-Delta Wrapper / Routine Benchmark Tuning)**: Incremental hyperparameter sweeps or trivial prompt wrappers without methodological delta.
- **`EC5` (Secondary Repost Only)**: Unverifiable aggregator reposts when primary source is already captured or missing.
- **`EC6` (User-Calibrated Anti-Interest)**: Dynamic negative patterns stored in `interest_anti_rules` (from user edits, approved `topic-radar` `new_anti_rule` proposals, or `>= 3` repeated user dismissals `dismiss_irrelevant` / `dismiss_hype`).
- **`EC7` (Consumer Gaming & Hardware Promos)**: Consumer gaming news and promotions — including NVIDIA GeForce NOW, DLSS gaming showcases, RTX consumer GPU gaming benchmarks, game launches, Black Friday / retail discounts, and consumer PC promos — **even when published by otherwise-monitored labs/companies (e.g., NVIDIA)**.
- **`EC8` (Website Navigation / Index / Boilerplate Stubs)**: Scraped navigation menus, category/archive index pages, subscribe/cookie walls, `"View all posts"` link dumps, RSS boilerplate, or empty/truncated stubs lacking real technical prose.
- **`EC9` (Social Chatter / Spam / Congrats / Stocks)**: Off-topic X chatter, personal banter, one-line `"Congrats!"` / `"Excited to join"` / `"So proud"` replies without technical substance, stock ticker / crypto / finance noise, engagement-bait threads, and hollow retweets without a linked technical artifact or concrete insight.

---

## 3. Hard Operational Constraints (Anti-Hallucination & Rigor)
1. **Mandatory Content-Based Semantic Gate (No Keyword-Only Admission)**: Every X post (`x_account`, `x_topic`) and Blog item (`rss`, `web_index`, `newsletter`) MUST pass **Content-Based AI / LLM Semantic Screening BEFORE DB Admission** (`paperflow/pipeline/semantic_filter.py`). Keyword/regex hits alone are **strictly forbidden** as an admission gate because ambiguous terms (e.g., `"NVIDIA"`, `"RSI"`, `"hand"`, `"world"`, `"agent"`) admit gaming promos, stock chatter, corporate PR, and website stubs.
2. **Auditable Rejections & Rescue**: Rejected candidates MUST be cached in `screened_rejections` (with rejection reason, matched `EC-*`/anti-rule, source metadata, and `profile_version`) instead of silently discarded, enabling user audit and one-click rescue (`POST /api/interests/rejections/{item_id}/rescue`) while avoiding redundant LLM calls on unchanged profiles.
3. **Zero Fabrication**: Never invent arXiv IDs, metrics, hardware platforms, or GitHub URLs. Unknown fields MUST be `null` or `"unverified"`.
4. **Verbatim Quote Grounding**: Every `P0`, `P1`, and `MAYBE` item MUST anchor key claims with 1–3 short verbatim substring quotes from the ingested source.
5. **Anti-Popularity Cap (Scholar Inbox Principle)**: Pure content-interest alignment + technical rigor MUST account for `>= 85%` of the final score; social/community velocity (HF upvotes, X engagement) is strictly capped at `<= 15%`.
6. **Lead vs. Participation Attribution**: Distinguish `lead` (first/senior author or primary lab blog) from `participant`.
7. **Conservative Recall on Ambiguity**: Route genuinely technical but ambiguous robotics abstracts to `MAYBE` (`P2`) instead of silent drop; clearly off-domain gaming/PR/chatter (`EC3`, `EC7`, `EC8`, `EC9`) MUST be rejected at the pre-admission semantic gate.

---

## 4. Workflow A: Daily Multi-Source Triage & Merging
1. **Load Live Focus Profile**: Fetch active `interest_topics`, `interest_anti_rules`, and `profile_version` (`interest_profile.py`), plus recency-weighted user feedback (60-day half-life $w = 2^{-\Delta t/60}$ contrasting `star`/`deep_read` against `dismiss_irrelevant`/`dismiss_hype`).
2. **Pre-Admission Content-Based AI / LLM Semantic Audit Gate (Mandatory for X & Blogs)**:
   - Before writing any `x_account`, `x_topic`, `rss`, `web_index`, or `newsletter` candidate into the primary SQLite `items` table, pass its title, full text/excerpt, source context, and linked URL metadata through `semantic_filter.py` against the active Focus Profile and `EC1`–`EC9`.
   - **Pure keyword-only matching is banned** as an admission decision (keywords may only narrow upstream fetch queries, never authorize DB admission).
   - **Admit** only items that semantically satisfy `IC1` + `IC2` and trigger zero hard exclusions (`EC1`–`EC9`).
   - **Reject** non-qualifying items into `screened_rejections` (keyed by item URL/fingerprint + `profile_version`) with an explicit reason so users can inspect and rescue false negatives from `FocusTopicsModal.tsx`.
3. **Cross-Source Entity Resolution**: Merge admitted items sharing base `arxiv_id`, canonical GitHub repo, or high-similarity title (Jaccard `>= 0.85` within `+/-14d`) into one cluster; record `first_discovery_source_id` (earliest timestamped source) to measure source **Exclusivity**.
4. **PRISMA Gate**: Tag `inclusion_met[]` and `exclusion_triggered[]`, route to `INCLUDE` / `MAYBE` / `EXCLUDE`.
5. **Rubric Scoring**: Hand off passed items to `skills/paper-scoring/SKILL.md` (with live Focus Profile injected) for calibrated 0–10 multi-dimensional scoring and `P0` (`>=8.0`), `P1` (`6.5–7.9`), `P2` (`5.0–6.4` or `MAYBE`), `DROP` (`<5.0`).
6. **Snowball Candidate Extraction**: From every `P0`/`P1` item, extract unmonitored lab blog URLs, GitHub orgs, HF orgs, and researcher X handles as candidate sources for Workflow B.

---

## 5. Workflow B: Periodic Self-Evolving Watchlist Loop (Weekly Audit)
> **Scope Division**: Workflow B governs **source-level** watchlist evolution (`watchlist_sources`). For **weekly emerging-topic, acronym/alias, and anti-rule discovery** pushed to the frontend for user approval, invoke **`skills/topic-radar/SKILL.md`** (`paperflow/pipeline/topic_radar.py`).

For each monitored source $s$ across rolling windows (**30d** for high-volume `x_post`/`hf_daily`; **90d** for low-volume `lab_blog`):

1. **Laplace-Smoothed Precision (Beta Prior SNR)**:
   $$\text{SNR}_{\text{smooth}}(s) = \frac{H_s + 1.0}{N_s + 4.0}$$
2. **User Reinforcement Rate**:
   $$R_{\text{user}}(s) = \frac{\text{stars}_s + 1.5 \cdot \text{deep\_reads}_s}{\max(1,\ \text{surfaced}_s)}$$
3. **Unique Lead Discovery Rate (Exclusivity)**:
   $$E_{\text{lead}}(s) = \frac{\text{P0/P1 clusters first discovered by } s}{\max(1,\ H_s)}$$
4. **Noise Dismissal Rate**:
   $$D_{\text{noise}}(s) = \frac{\text{dismiss\_hype}_s + \text{dismiss\_irrelevant}_s}{\max(1,\ \text{surfaced}_s)}$$
5. **Composite Utility**:
   $$U(s) = 0.45 \cdot \text{SNR}_{\text{smooth}}(s) + 0.25 \cdot \min(1, R_{\text{user}}(s)) + 0.30 \cdot E_{\text{lead}}(s) - 0.50 \cdot D_{\text{noise}}(s)$$

### Lifecycle Transitions & Safeguards
- **`candidate -> probation`**: Snowballed from >= 1 user-starred item or >= 2 distinct `P0`/`P1` items AND passes live HTTP/feed health check (cap: max 15 probation sources).
- **`probation -> active`**: >= 14 days elapsed AND ($H_s \ge 2$ or >= 1 star) AND $U(s) \ge 0.35$ AND $D_{\text{noise}} < 0.25$.
- **`active -> core`**: >= 60 days, primary source, $U(s) \ge 0.50$, $E_{\text{lead}} \ge 0.30$.
- **`active/core -> cooldown`**: High-volume low-signal ($N_s \ge 15$ and $H_s/N_s < 0.08$) OR $D_{\text{noise}} \ge 0.40$ OR pure redundant echo ($E_{\text{lead}} == 0$ over 60d with $N_s \ge 20$).
- **Low-Volume High-Precision Immunity**: Primary robotics company/lab blogs with $N_s < 3$ posts in 90 days are **IMMUNE** from low-volume pruning (only check feed reachability).
- **Anti-Echo-Chamber Exploration Quota**: Maintain 10-15% of active/probation slots in adjacent frontier areas.

---

## 6. JSON Output Contract (Evolution Audit)
Focus candidate discovery strictly on **arXiv, Hugging Face Daily Papers, frontier Robotics/AI blogs (`rss`, `web_index`, `newsletter`), GitHub Releases (`github_org`), and X Robotics/AI accounts & topics (`x_account`, `x_topic`)**—do NOT propose Bluesky/ATProto sources.

When executing Workflow B, return strict JSON:
```json
{
  "discovered_candidates": [
    {
      "id": "unique_slug",
      "name": "Lab or Account Name",
      "kind": "rss | web_index | newsletter | x_account | x_topic | github_org",
      "url": "https://...",
      "topics": ["VLA", "Sim2Real"],
      "rationale": "Why this source adds unique frontier signal"
    }
  ],
  "transitions": [
    {
      "source_id": "existing_id",
      "action": "promote | cooldown | archive | keep",
      "proposed_status": "core | active | probation | cooldown | archived",
      "rationale": "Grounded in SNR, exclusivity, and feed health"
    }
  ],
  "profile_suggestions": {
    "add_interests": ["emerging topic term"],
    "add_anti_interests": ["recurring noise pattern"]
  }
}
```
