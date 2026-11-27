"""AI-Powered Semantic & Retrieval Query Optimizer for PaperFlow Focus Directions.

Whenever a user submits a new Focus Direction (which may be brief, colloquial,
Chinese-only, or missing aliases / arXiv terms / X search terms) — or explicitly
requests optimization on an existing Focus Direction — `FocusTopicOptimizer` runs a
structured optimization pass using the active AI provider (with a domain-aware
bilingual heuristic fallback when no LLM is configured or on transient errors):

1. Semantic refinement: clarifies canonical name, enriches English semantic scope
   and inclusion/exclusion boundaries for `SemanticContentFilter` and Tier-1 scoring.
2. Taxonomy & alias expansion: adds canonical synonyms, abbreviations, model/sensor
   names, and flags overlaps against existing active Focus Directions.
3. arXiv query optimization: produces clean, discriminating English academic phrases
   compatible with `InterestProfileStore.build_arxiv_extra_queries()`.
4. X (Twitter) query optimization: produces clean, high-signal English community
   phrases compatible with `InterestProfileStore._build_focus_x_query()` so managed
   `x_topic_focus_<id>` watchlist sources are automatically activated.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from paperflow.llm.client import LLMClient, _extract_json_block
from paperflow.pipeline.interest_profile import (
    FocusTopic,
    InterestProfileStore,
    TopicCategory,
    _dedup_strings,
    _has_ascii_alnum,
    _sanitize_query_phrase,
    _slugify,
)

logger = logging.getLogger(__name__)


# Generic single words / buzzwords that should never stand alone as retrieval terms
_GENERIC_TERM_BLOCKLIST = frozenset(
    {
        "ai",
        "llm",
        "llms",
        "agi",
        "ml",
        "dl",
        "rl",
        "cv",
        "nlp",
        "3d",
        "4d",
        "2d",
        "robot",
        "robots",
        "robotics",
        "robotics ai",
        "embodied ai",
        "deep learning",
        "machine learning",
        "artificial intelligence",
        "foundation model",
        "foundation models",
        "neural network",
        "neural networks",
        "model",
        "models",
        "agent",
        "agents",
        "hand",
        "hands",
        "world",
        "mesh",
        "video",
        "image",
        "data",
        "policy",
        "control",
        "learning",
        "training",
        "planning",
        "simulation",
        "manipulation",
        "generation",
        "editing",
        "tracking",
        "moving",
        "object",
        "objects",
        "scene",
        "scenes",
        "sensor",
        "sensors",
        "system",
        "systems",
    }
)

# Domain-aware bilingual expansion rules used in deterministic heuristic fallback mode
# so brief or Chinese-only inputs still receive valid English aliases, arXiv terms, and X terms.
_BILINGUAL_CONCEPT_RULES: list[dict[str, Any]] = [
    {
        "match": r"3dgs|3d\s*gaussian|gaussian\s+splat|高斯泼溅|三维高斯|高斯溅射",
        "slug_part": "3dgs",
        "aliases": ["3D Gaussian Splatting", "3DGS", "Gaussian Splatting", "2DGS", "4DGS"],
        "arxiv_terms": ["3D Gaussian splatting", "Gaussian splatting scene"],
        "x_query_terms": ["3DGS", "3D Gaussian Splatting"],
        "desc": "3D Gaussian Splatting (3DGS) representations and dynamic/interactive neural scene reconstruction",
    },
    {
        "match": r"(?:3dgs|gaussian).{0,24}(?:mesh|网格)|(?:mesh|网格).{0,24}(?:3dgs|gaussian)|->\s*mesh|转\s*mesh|网格重建|表面重建",
        "slug_part": "mesh",
        "aliases": ["3DGS-to-Mesh", "Gaussian Mesh Extraction", "2D Gaussian Splatting", "Surface Reconstruction"],
        "arxiv_terms": ["Gaussian splatting mesh", "3DGS mesh extraction", "2D Gaussian splatting surface"],
        "x_query_terms": ["3DGS mesh", "Gaussian Splatting mesh", "2DGS mesh"],
        "desc": "converting 3D Gaussian Splatting representations into watertight, simulation-ready 3D meshes and surface geometry",
    },
    {
        "match": r"物体移动|物体运动|动态编辑|场景编辑|object\s*(?:motion|movement|editing|relocation|manipulation)|editable\s*3dgs|dynamic\s*3dgs",
        "slug_part": "object_editing",
        "aliases": ["Editable 3DGS", "3DGS Object Manipulation", "Dynamic Gaussian Splatting", "Scene Decomposition"],
        "arxiv_terms": ["editable 3D Gaussian splatting", "Gaussian splatting object manipulation", "dynamic 3D Gaussian scene"],
        "x_query_terms": ["editable 3DGS", "3DGS object editing", "dynamic 3DGS"],
        "desc": "object-level decomposition, physical motion, relocation, and interactive editing inside 3DGS scenes",
    },
    {
        "match": r"agentic|智能体|自主规划|多步规划|tool[\s-]*use|harness",
        "slug_part": "agentic",
        "aliases": ["Agentic Workflow", "Embodied Agent", "Autonomous Tool-Using Agent"],
        "arxiv_terms": ["agentic 3D scene", "agentic embodied planning"],
        "x_query_terms": ["agentic 3DGS", "agentic embodied"],
        "desc": "agentic LLM/VLM planning, closed-loop tool use, and autonomous multi-step control",
    },
    {
        "match": r"触觉|视触觉|tactile|visuotactile|gelsight|force[\s-]*torque|力控|阻抗|柔顺",
        "slug_part": "visuotactile",
        "aliases": ["Visuotactile Sensing", "Optical Tactile Sensor", "GelSight", "Force-Torque Manipulation"],
        "arxiv_terms": ["visuotactile manipulation", "tactile robot policy", "optical tactile sensor robot"],
        "x_query_terms": ["visuotactile", "tactile manipulation", "GelSight robot"],
        "desc": "visuotactile and force-torque sensing integrated with contact-rich robotic manipulation policies",
    },
    {
        "match": r"灵巧手|多指手|手内操作|dexterous|in[\s-]*hand|anthropomorphic\s+hand",
        "slug_part": "dexterous_hand",
        "aliases": ["Dexterous Hand", "In-Hand Manipulation", "Multi-Fingered Manipulation"],
        "arxiv_terms": ["dexterous hand manipulation", "in-hand reorientation robot"],
        "x_query_terms": ["dexterous hand", "in-hand manipulation"],
        "desc": "multi-fingered dexterous robot hands and contact-rich in-hand manipulation control",
    },
    {
        "match": r"后训练|微调|post[\s-]*train|online\s+rl|residual\s+rl|rlhf|grpo|ppo",
        "slug_part": "rl_post_training",
        "aliases": ["RL Post-Training", "Online RL Fine-Tuning", "Residual RL"],
        "arxiv_terms": ["VLA reinforcement learning", "online RL robot policy", "residual RL manipulation"],
        "x_query_terms": ["VLA post-training", "online RL robot", "residual RL"],
        "desc": "online/offline reinforcement learning post-training and residual adaptation for pretrained robot policies",
    },
    {
        "match": r"世界模型|world\s*model|wam|action[\s-]*conditioned\s+video|视频世界模型",
        "slug_part": "world_model",
        "aliases": ["World Action Model", "Embodied World Model", "Action-Conditioned Video Model"],
        "arxiv_terms": ["world action model", "robot world model", "action-conditioned video robot"],
        "x_query_terms": ["world action model", "robot world model"],
        "desc": "predictive video and latent world models conditioned on actions for robotic planning and policy evaluation",
    },
    {
        "match": r"遥操作|重定向|teleop|retarget|外骨骼|动作捕捉|mocap",
        "slug_part": "teleop_retargeting",
        "aliases": ["Whole-Body Teleoperation", "Motion Retargeting", "Human-to-Robot Retargeting"],
        "arxiv_terms": ["humanoid motion retargeting", "whole-body teleoperation robot"],
        "x_query_terms": ["humanoid retargeting", "robot teleoperation"],
        "desc": "teleoperation interfaces and human-to-robot kinematic/whole-body motion retargeting",
    },
    {
        "match": r"柔性体|衣物|布料|折叠|deformable|garment|cloth|soft\s+object",
        "slug_part": "deformable_manipulation",
        "aliases": ["Deformable Object Manipulation", "Garment Folding", "Cloth Manipulation"],
        "arxiv_terms": ["deformable object manipulation robot", "garment manipulation robot", "cloth folding robot"],
        "x_query_terms": ["deformable manipulation", "garment folding robot"],
        "desc": "perception, dynamics modeling, and bimanual manipulation of cloth, garments, and deformable objects",
    },
    {
        "match": r"双臂|bimanual|dual[\s-]*arm",
        "slug_part": "bimanual",
        "aliases": ["Bimanual Manipulation", "Dual-Arm Coordination"],
        "arxiv_terms": ["bimanual robot manipulation", "dual-arm manipulation policy"],
        "x_query_terms": ["bimanual manipulation", "dual-arm robot"],
        "desc": "coordinated dual-arm and bimanual robotic manipulation",
    },
    {
        "match": r"人形|全身控制|humanoid|whole[\s-]*body|loco[\s-]*manipulation",
        "slug_part": "humanoid",
        "aliases": ["Humanoid Robotics", "Whole-Body Control", "Loco-Manipulation"],
        "arxiv_terms": ["humanoid loco-manipulation", "whole-body humanoid control"],
        "x_query_terms": ["humanoid loco-manipulation", "humanoid whole-body"],
        "desc": "humanoid whole-body control and mobile loco-manipulation",
    },
    {
        "match": r"空间智能|spatial\s+intelligence|3d\s*vlm|空间推理|spatial\s+reasoning",
        "slug_part": "spatial_intelligence",
        "aliases": ["Spatial Intelligence", "3D Spatial Reasoning", "Embodied 3D VLM"],
        "arxiv_terms": ["spatial intelligence 3D", "3D spatial reasoning embodied", "spatial VLM robotics"],
        "x_query_terms": ["spatial intelligence", "3D spatial reasoning"],
        "desc": "3D spatial understanding, geometric reasoning, and spatially grounded vision-language models",
    },
    {
        "match": r"动作分词|action\s*token|flow\s*match|流匹配|扩散策略|diffusion\s+policy|chunk",
        "slug_part": "action_representation",
        "aliases": ["Action Tokenization", "Flow-Matching Policy", "Diffusion Policy", "Action Chunking"],
        "arxiv_terms": ["action tokenization VLA", "flow matching robot policy", "diffusion action chunking"],
        "x_query_terms": ["action tokenizer VLA", "flow matching robot"],
        "desc": "action tokenization, flow matching, and diffusion-based action chunking representations for robot control",
    },
    {
        "match": r"测试时|test[\s-]*time|runtime\s+adapt|推理时|steering",
        "slug_part": "test_time_adaptation",
        "aliases": ["Test-Time Adaptation", "Test-Time Compute Robotics", "Inference-Time Steering"],
        "arxiv_terms": ["test-time adaptation robot", "test-time scaling robotics"],
        "x_query_terms": ["test-time scaling robot", "test-time adaptation VLA"],
        "desc": "test-time compute scaling, runtime steering, and online adaptation for embodied policies",
    },
    {
        "match": r"仿真|物理引擎|simulator|physics\s+engine|isaac|mujoco|genesis|newton|可微物理|differentiable\s+physics",
        "slug_part": "physics_sim",
        "aliases": ["Physics Simulation", "Differentiable Physics", "IsaacLab", "MuJoCo MJX"],
        "arxiv_terms": ["differentiable physics robotics", "GPU physics simulation robot"],
        "x_query_terms": ["differentiable physics robot", "IsaacLab simulation"],
        "desc": "high-throughput and differentiable physics simulation environments for robot learning",
    },
    {
        "match": r"导航|navigation|vln|移动操作|mobile\s+manipulation",
        "slug_part": "embodied_navigation",
        "aliases": ["Embodied Navigation", "Vision-Language Navigation", "Mobile Manipulation"],
        "arxiv_terms": ["vision-language navigation robot", "mobile manipulation policy"],
        "x_query_terms": ["embodied navigation", "mobile manipulation"],
        "desc": "embodied navigation, vision-language navigation (VLN), and open-world mobile manipulation",
    },
    {
        "match": r"自博弈|自我进化|自我改进|数据飞轮|self[\s-]*play|self[\s-]*improv|data\s+flywheel",
        "slug_part": "robot_self_improvement",
        "aliases": ["Robot Self-Improvement", "Physical Self-Play", "Autonomous Data Flywheel"],
        "arxiv_terms": ["robot self-improvement", "physical self-play robot"],
        "x_query_terms": ["robot self-improvement", "physical self-play"],
        "desc": "autonomous robot self-improvement, physical self-play, and closed-loop real-world data flywheels",
    },
    {
        "match": r"第一视角|egocentric|human[\s-]*to[\s-]*robot|人类视频|umi",
        "slug_part": "egocentric_data",
        "aliases": ["Egocentric Video Robotics", "Human-to-Robot Transfer", "Cross-Embodiment Data"],
        "arxiv_terms": ["egocentric human-to-robot", "human video robot manipulation"],
        "x_query_terms": ["egocentric robot", "human-to-robot transfer"],
        "desc": "egocentric human demonstration videos and scalable human-to-robot policy transfer",
    },
    {
        "match": r"vla|vision[\s-]*language[\s-]*action",
        "slug_part": "vla",
        "aliases": ["Vision-Language-Action", "VLA"],
        "arxiv_terms": ["vision-language-action", "VLA robot manipulation"],
        "x_query_terms": ["vision-language-action", "VLA robot"],
        "desc": "Vision-Language-Action (VLA) foundation policies for general-purpose robotic control",
    },
]


# ---------------------------------------------------------------------------
# Request / Result Schemas
# ---------------------------------------------------------------------------


class FocusTopicDraft(BaseModel):
    """Raw or partially filled user Focus Direction draft awaiting optimization."""

    id: str = ""
    name: str
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    arxiv_terms: list[str] = Field(default_factory=list)
    x_query_terms: list[str] = Field(default_factory=list)
    category: TopicCategory = "emerging"
    active: bool = True


class TopicOptimizationReport(BaseModel):
    """Structured explanation & query previews produced by FocusTopicOptimizer."""

    optimized: bool = True
    mode: Literal["llm", "heuristic", "skipped"] = "llm"
    provider: str = ""
    summary_zh: str = ""
    changes_zh: list[str] = Field(default_factory=list)
    overlap_warnings_zh: list[str] = Field(default_factory=list)
    suggested_anti_hints_zh: list[str] = Field(default_factory=list)
    arxiv_query_preview: str = ""
    x_query_preview: str = ""
    original: dict[str, Any] = Field(default_factory=dict)
    warning: str = ""


class TopicOptimizationOutcome(BaseModel):
    """Combined optimized FocusTopic plus transparent optimization diagnostics."""

    topic: FocusTopic
    optimization: TopicOptimizationReport


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_english_query_phrase(term: str) -> bool:
    """Return True if the phrase contains Latin/ASCII signal suitable for arXiv/X English queries."""
    if not term:
        return False
    # Reject strings containing CJK characters (arXiv & lang:en X queries require English)
    if re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", term):
        return False
    return bool(re.search(r"[A-Za-z]{2,}|[0-9][A-Za-z]|[A-Za-z][0-9]", term))


def _is_generic_term(term: str) -> bool:
    low = " ".join(term.lower().split()).strip()
    return not low or low in _GENERIC_TERM_BLOCKLIST or len(low) < 2


def _clean_search_terms(
    raw_terms: list[str],
    *,
    max_items: int = 6,
    english_only: bool = True,
    max_words: int = 5,
) -> list[str]:
    """Sanitize candidate arXiv or X query phrases into crisp, syntax-safe search terms."""
    expanded: list[str] = []
    for raw in raw_terms:
        text = str(raw or "").strip()
        if not text:
            continue
        # If an LLM accidentally combined alternatives with ` OR `, split cleanly
        parts = re.split(r"\s+\bOR\b\s+", text) if " OR " in text else [text]
        for part in parts:
            cleaned = _sanitize_query_phrase(part)
            if not cleaned:
                continue
            if english_only and not _is_english_query_phrase(cleaned):
                continue
            if _is_generic_term(cleaned):
                continue
            words = cleaned.split()
            if len(words) > max_words:
                cleaned = " ".join(words[:max_words])
            expanded.append(cleaned)
    return _dedup_strings(expanded)[:max_items]


def _clean_aliases(raw_aliases: list[str], *, topic_name: str = "", max_items: int = 10) -> list[str]:
    name_low = topic_name.strip().lower()
    out: list[str] = []
    for raw in raw_aliases:
        cleaned = " ".join(str(raw or "").split()).strip(" ,;，；")
        if not cleaned:
            continue
        if cleaned.lower() in _GENERIC_TERM_BLOCKLIST:
            continue
        if cleaned.lower() == name_low:
            continue
        out.append(cleaned[:80])
    return _dedup_strings(out)[:max_items]


def _extract_ascii_phrases(text: str) -> list[str]:
    """Pull meaningful English technical terms/phrases from mixed Chinese/English input."""
    candidates: list[str] = []
    for m in re.finditer(r"[A-Za-z0-9][A-Za-z0-9\-+/\.]{1,}(?:\s+[A-Za-z0-9][A-Za-z0-9\-+/\.]{1,}){0,3}", text or ""):
        phrase = _sanitize_query_phrase(m.group(0))
        if phrase and _is_english_query_phrase(phrase) and not _is_generic_term(phrase):
            candidates.append(phrase)
    return _dedup_strings(candidates)


# ---------------------------------------------------------------------------
# FocusTopicOptimizer
# ---------------------------------------------------------------------------


class FocusTopicOptimizer:
    """Enriches user-submitted Focus Directions into semantic specs + optimized arXiv/X queries."""

    SYSTEM_INSTRUCTION = (
        "You are PaperFlow's Research Taxonomy & Retrieval Query Engineer for a frontier "
        "Embodied AI, Robotics, 3D Vision, and AI researcher. "
        "Users often enter brief, colloquial, Chinese, or incomplete Focus Directions. "
        "Your job is to preserve 100% of the user's intent while upgrading the topic into:\n"
        "1. A crisp, accurate semantic specification (`description`) for LLM semantic content "
        "screening and Tier-1 paper scoring (covering core mechanisms, inclusion semantics, "
        "and explicit disambiguation / exclusion boundaries).\n"
        "2. High-signal technical `aliases` (canonical synonyms, acronyms, standard methods/tools — "
        "never fabricate nonexistent benchmarks or papers).\n"
        "3. Precision-calibrated English `arxiv_terms` (clean 2-4 word academic phrases ready for "
        "arXiv `all:\"...\"` search; NEVER put boolean operators OR/AND, quotes, parentheses, or field prefixes).\n"
        "4. Precision-calibrated English `x_query_terms` (clean 1-4 word phrases matching how "
        "researchers actually discuss the topic on X/Twitter; NEVER put OR/AND, quotes, parentheses, "
        "`-is:retweet`, or `lang:en`, and NEVER emit bare ambiguous words like `hand`, `mesh`, `agent`, "
        "`world`, `RSI`, `WAM` without technical context).\n"
        "5. Transparent Simplified Chinese explanations (`summary_zh`, `changes_zh`, `overlap_warnings_zh`, "
        "`suggested_anti_hints_zh`).\n"
        "Return ONLY a single strictly valid JSON object."
    )

    def __init__(
        self,
        profile_store: InterestProfileStore,
        llm: LLMClient | Any,
    ) -> None:
        self.profile_store = profile_store
        self.llm = llm

    def _resolve_topic_id(
        self,
        draft: FocusTopicDraft,
        *,
        suggested_slug: str = "",
        preserve_id: str | None = None,
    ) -> str:
        if preserve_id:
            return preserve_id
        if draft.id and draft.id.strip():
            return _slugify(draft.id)
        # Preserve predictable ASCII slugs for English names (e.g. "Visuotactile Skins" -> "visuotactile_skins")
        if _has_ascii_alnum(draft.name):
            return _slugify(draft.name)
        # Pure non-ASCII (e.g. Chinese-only) names benefit from a readable semantic English slug
        if suggested_slug and _has_ascii_alnum(suggested_slug):
            return _slugify(suggested_slug)
        return _slugify(draft.name)

    def _build_llm_prompt(
        self,
        draft: FocusTopicDraft,
        *,
        existing_topics: list[FocusTopic],
        anti_rules_text: str,
        exclude_topic_id: str | None = None,
    ) -> str:
        other_topics = [
            {
                "id": t.id,
                "name": t.name,
                "category": t.category,
                "aliases": t.aliases[:8],
                "description": t.description[:280],
            }
            for t in existing_topics
            if t.active and t.id != exclude_topic_id
        ]
        user_payload = {
            "name": draft.name,
            "category": draft.category,
            "description": draft.description,
            "aliases": draft.aliases,
            "arxiv_terms": draft.arxiv_terms,
            "x_query_terms": draft.x_query_terms,
        }

        return f"""Optimize the user-submitted Focus Direction below for PaperFlow's semantic filter, Tier-1 scorer, arXiv query engine, and X (Twitter) topic tracker.

### 1. User's Submitted Focus Direction (may be vague, brief, Chinese, or missing fields):
{json.dumps(user_payload, ensure_ascii=False, indent=2)}

### 2. Existing Active Focus Directions (use for context, differentiation, and overlap detection):
{json.dumps(other_topics, ensure_ascii=False)}

### 3. Existing Anti-Interest Exclusion Rules (avoid noisy collisions with these):
{anti_rules_text}

### Strict Optimization Guidelines:
1. **Capture EVERY sub-intent**: If the user mentions multiple sub-aspects (for example, "3dgs + agentic", "object movement inside 3dgs", and "3dgs -> mesh"), ensure ALL sub-aspects appear in `description`, `aliases`, `arxiv_terms`, and `x_query_terms`.
2. **`name`**: Keep the user's core term clearly recognizable. If the user's name is bare shorthand or overly brief (e.g. "3dgs", "触觉操作"), refine it into a clear, concise canonical title (e.g. "3DGS Agentic Editing & Mesh Reconstruction" or "Visuotactile Dexterous Manipulation (灵巧手触觉操作)"). If the user's name is already clear and well-formed, keep it unchanged.
3. **`suggested_slug`**: Lowercase English `snake_case` slug summarizing the topic (e.g. `visuotactile_dexterous_manipulation`, `3dgs_agentic_mesh`).
4. **`description`**: 2-3 dense, precise **English** sentences (200-500 chars) specifying:
   - Exact technical mechanisms, representations, and tasks to INCLUDE (even when papers/posts don't use exact keywords);
   - Explicit disambiguation / exclusion boundary (what off-domain or hype content NOT to confuse with this topic).
5. **`aliases`**: 5-10 deduplicated canonical English technical terms, synonyms, acronyms, and well-known methods/representations (preserve valid user aliases; NEVER use generic buzzwords like "AI", "LLM", "Robotics", "Deep Learning").
6. **`arxiv_terms`**: 4-6 crisp **English** academic search phrases (2-4 words each) engineered for arXiv `all:"<phrase>"` matching:
   - Translate any Chinese concepts into real arXiv academic phrasing;
   - High precision & realistic recall (neither 1-word generic noise nor 7-word over-specific phrases);
   - Plain phrases ONLY: NO quotes `"`, NO parentheses, NO `OR`/`AND`, NO `ti:`/`abs:` prefixes.
7. **`x_query_terms`**: 4-6 crisp **English** X/Twitter search phrases (1-4 words each) reflecting real researcher terminology on X:
   - PaperFlow automatically wraps these with `OR`, domain context, and `-is:retweet lang:en`;
   - Plain phrases ONLY: NO quotes `"`, NO parentheses, NO `OR`/`AND`, NO `-is:retweet`, NO `lang:en`;
   - Avoid bare ambiguous tokens (`hand`, `mesh`, `world`, `agent`, `RSI`, `WAM`, `RL`).
8. **`overlap_warnings_zh`**: If this topic noticeably overlaps an existing active Focus Direction, write 1 concise Chinese note explaining the overlap and how you sharpened the boundary; otherwise `[]`.
9. **`suggested_anti_hints_zh`**: 0-3 short Chinese notes on ambiguous/noisy terms avoided during query optimization.
10. **`summary_zh`** & **`changes_zh`**: Clear, concrete Simplified Chinese summary (1-2 sentences) and 2-5 bullet items describing what was upgraded.

Return ONLY a valid JSON object matching this exact schema:
{{
  "suggested_slug": "english_snake_case_slug",
  "name": "Refined Canonical Topic Name",
  "description": "Precise 2-3 sentence English semantic definition with inclusion scope and disambiguation boundary.",
  "aliases": ["Term 1", "Term 2", "Acronym 3"],
  "arxiv_terms": ["academic phrase 1", "academic phrase 2", "academic phrase 3", "academic phrase 4"],
  "x_query_terms": ["x community phrase 1", "x community phrase 2", "x community phrase 3", "x community phrase 4"],
  "summary_zh": "1-2句简体中文总结本轮语义与检索词优化的核心提升。",
  "changes_zh": [
    "具体优化点 1",
    "具体优化点 2"
  ],
  "overlap_warnings_zh": [],
  "suggested_anti_hints_zh": []
}}
"""

    def _detect_overlaps_heuristic(
        self,
        *,
        candidate_tokens: set[str],
        existing_topics: list[FocusTopic],
        exclude_topic_id: str | None = None,
    ) -> list[str]:
        if not candidate_tokens:
            return []
        warnings: list[str] = []
        for t in existing_topics:
            if not t.active or t.id == exclude_topic_id:
                continue
            t_tokens = {
                tok
                for tok in re.findall(r"[a-z0-9]{3,}", f"{t.name} {' '.join(t.aliases)}".lower())
                if tok not in _GENERIC_TERM_BLOCKLIST
            }
            shared = sorted(candidate_tokens & t_tokens)
            if len(shared) >= 2:
                warnings.append(
                    f"与现有方向「{t.name}」存在部分术语交集（{', '.join(shared[:3])}），已在检索词中保留独立侧重点。"
                )
        return warnings[:2]

    def _heuristic_optimize(
        self,
        draft: FocusTopicDraft,
        *,
        existing_topics: list[FocusTopic],
        preserve_id: str | None = None,
        existing_source: str = "user",
        warning: str = "",
    ) -> TopicOptimizationOutcome:
        """Deterministic domain-aware optimization fallback (zero-LLM / offline / transient-error safe)."""
        combined_input = " ".join(
            part
            for part in [
                draft.name,
                draft.description,
                " ".join(draft.aliases),
                " ".join(draft.arxiv_terms),
                " ".join(draft.x_query_terms),
            ]
            if part
        )

        matched_rules: list[dict[str, Any]] = []
        for rule in _BILINGUAL_CONCEPT_RULES:
            if re.search(rule["match"], combined_input, re.I):
                matched_rules.append(rule)

        ascii_phrases = _extract_ascii_phrases(f"{draft.name} {draft.description}")

        def _interleave_rule_field(field: str) -> list[str]:
            """Round-robin across matched rules so every user sub-intent is represented."""
            buckets = [list(r.get(field) or []) for r in matched_rules]
            out: list[str] = []
            idx = 0
            while True:
                added = False
                for b in buckets:
                    if idx < len(b):
                        out.append(b[idx])
                        added = True
                if not added:
                    break
                idx += 1
            return out

        # Build aliases preserving user's valid aliases + matched rule aliases + extracted English terms
        raw_aliases = list(draft.aliases) + _interleave_rule_field("aliases") + ascii_phrases[:4]
        aliases = _clean_aliases(raw_aliases, topic_name=draft.name, max_items=10)

        # Build arXiv terms preserving user's valid English terms + matched academic phrases
        slug_parts = [r["slug_part"] for r in matched_rules]
        raw_arxiv = list(draft.arxiv_terms)
        if "3dgs" in slug_parts and "agentic" in slug_parts:
            raw_arxiv.append("agentic 3D Gaussian splatting")
        raw_arxiv.extend(_interleave_rule_field("arxiv_terms"))
        raw_arxiv.extend(aliases[:4])
        raw_arxiv.extend(ascii_phrases[:3])
        arxiv_terms = _clean_search_terms(raw_arxiv, max_items=6, english_only=True)
        if not arxiv_terms:
            # Last-resort fallback: preserve any sanitized user terms or name
            fallback_base = _sanitize_query_phrase(draft.name)
            if fallback_base:
                arxiv_terms = [fallback_base]

        # Build X query terms preserving user's valid English terms + concise X phrases
        raw_x = list(draft.x_query_terms)
        if "3dgs" in slug_parts and "agentic" in slug_parts:
            raw_x.append("agentic 3DGS")
        raw_x.extend(_interleave_rule_field("x_query_terms"))
        raw_x.extend(arxiv_terms[:4])
        raw_x.extend(aliases[:3])
        x_query_terms = _clean_search_terms(raw_x, max_items=6, english_only=True)
        if not x_query_terms:
            x_query_terms = list(arxiv_terms[:4])

        # Build semantic description if empty, Chinese-only, or overly brief
        orig_desc = draft.description.strip()
        rule_descs = _dedup_strings([r["desc"] for r in matched_rules])
        has_cjk_desc = bool(re.search(r"[\u4e00-\u9fff]", orig_desc))
        if not orig_desc:
            if rule_descs:
                description = (
                    f"Research focused on {draft.name.strip()}: "
                    + "; ".join(rule_descs[:3])
                    + ". Include technical papers, open-source releases, and engineering posts with concrete methods or benchmarks; exclude generic PR or off-domain hype."
                )
            else:
                description = (
                    f"Research direction covering {draft.name.strip()} and closely related methods, "
                    "representations, algorithms, benchmarks, and open-source systems in robotics and AI."
                )
        elif has_cjk_desc or len(orig_desc) < 40:
            if rule_descs:
                description = (
                    f"{orig_desc} | Semantic scope: "
                    + "; ".join(rule_descs[:3])
                    + ". Match papers, labs, and X threads presenting concrete methods, architectures, or reproducible benchmarks."
                )
            else:
                description = orig_desc
        else:
            description = orig_desc
        description = description[:650]

        suggested_slug = "_".join(dict.fromkeys(slug_parts[:3])) if slug_parts else ""
        topic_id = self._resolve_topic_id(
            draft,
            suggested_slug=suggested_slug,
            preserve_id=preserve_id,
        )

        optimized_topic = FocusTopic(
            id=topic_id,
            name=draft.name.strip() or topic_id,
            description=description,
            aliases=aliases,
            arxiv_terms=arxiv_terms,
            x_query_terms=x_query_terms,
            category=draft.category,
            active=draft.active,
            source=existing_source,
        )

        changes: list[str] = []
        if description != orig_desc:
            changes.append("补全英文语义范围与筛选边界描述，提升语义过滤与评分召回")
        added_aliases = [a for a in aliases if a.lower() not in {x.lower() for x in draft.aliases}]
        if added_aliases:
            changes.append(f"扩展 {len(added_aliases)} 个领域别名：{', '.join(added_aliases[:4])}")
        added_arxiv = [a for a in arxiv_terms if a.lower() not in {x.lower() for x in draft.arxiv_terms}]
        if added_arxiv:
            changes.append(f"生成 {len(arxiv_terms)} 组英文 arXiv 检索词（新增 {len(added_arxiv)} 组）")
        added_x = [x for x in x_query_terms if x.lower() not in {y.lower() for y in draft.x_query_terms}]
        if added_x:
            changes.append(f"生成 {len(x_query_terms)} 组 X 话题查询词（新增 {len(added_x)} 组），自动激活 X 追踪")
        if not changes:
            changes.append("校验并标准化了语义描述、arXiv 与 X 检索词格式")

        cand_tokens = {
            tok
            for tok in re.findall(r"[a-z0-9]{3,}", f"{optimized_topic.name} {' '.join(aliases)}".lower())
            if tok not in _GENERIC_TERM_BLOCKLIST
        }
        overlaps = self._detect_overlaps_heuristic(
            candidate_tokens=cand_tokens,
            existing_topics=existing_topics,
            exclude_topic_id=preserve_id or topic_id,
        )

        arxiv_preview = self.profile_store.build_topic_arxiv_query(optimized_topic)
        x_preview = self.profile_store._build_focus_x_query(optimized_topic)

        summary_zh = (
            f"已为「{optimized_topic.name}」完成本地规则语义补全，产出 {len(aliases)} 个别名、"
            f"{len(arxiv_terms)} 组 arXiv 检索词与 {len(x_query_terms)} 组 X 话题查询词。"
        )
        if warning:
            summary_zh = f"AI 服务暂时不可用，已自动回退本地规则补全：{summary_zh}"

        report = TopicOptimizationReport(
            optimized=True,
            mode="heuristic",
            provider=str(getattr(self.llm, "provider", "heuristic") or "heuristic"),
            summary_zh=summary_zh,
            changes_zh=changes,
            overlap_warnings_zh=overlaps,
            suggested_anti_hints_zh=[],
            arxiv_query_preview=arxiv_preview,
            x_query_preview=x_preview,
            original={
                "name": draft.name,
                "description": draft.description,
                "aliases": list(draft.aliases),
                "arxiv_terms": list(draft.arxiv_terms),
                "x_query_terms": list(draft.x_query_terms),
                "category": draft.category,
            },
            warning=warning,
        )
        return TopicOptimizationOutcome(topic=optimized_topic, optimization=report)

    def _validate_and_merge_llm_output(
        self,
        parsed: dict[str, Any],
        draft: FocusTopicDraft,
        *,
        existing_topics: list[FocusTopic],
        preserve_id: str | None = None,
        existing_source: str = "user",
        provider: str = "",
    ) -> TopicOptimizationOutcome:
        if not isinstance(parsed, dict):
            raise ValueError("FocusTopicOptimizer expected JSON object from LLM.")

        raw_name = " ".join(str(parsed.get("name") or "").split()).strip()
        final_name = (raw_name or draft.name.strip())[:120]
        if not final_name:
            final_name = draft.name.strip()

        raw_desc = " ".join(str(parsed.get("description") or "").split()).strip()
        final_desc = (raw_desc or draft.description.strip() or final_name)[:650]

        suggested_slug = str(parsed.get("suggested_slug") or "").strip()
        topic_id = self._resolve_topic_id(
            draft,
            suggested_slug=suggested_slug,
            preserve_id=preserve_id,
        )

        # Merge user's valid inputs with LLM-optimized outputs so explicit user intent is never dropped
        llm_aliases = list(parsed.get("aliases") or []) if isinstance(parsed.get("aliases"), list) else []
        aliases = _clean_aliases(llm_aliases + list(draft.aliases), topic_name=final_name, max_items=10)

        llm_arxiv = list(parsed.get("arxiv_terms") or []) if isinstance(parsed.get("arxiv_terms"), list) else []
        arxiv_terms = _clean_search_terms(
            llm_arxiv + list(draft.arxiv_terms),
            max_items=6,
            english_only=True,
        )
        if not arxiv_terms:
            arxiv_terms = _clean_search_terms(aliases + [final_name], max_items=4, english_only=True)

        llm_x = list(parsed.get("x_query_terms") or []) if isinstance(parsed.get("x_query_terms"), list) else []
        x_query_terms = _clean_search_terms(
            llm_x + list(draft.x_query_terms),
            max_items=6,
            english_only=True,
        )
        if not x_query_terms:
            x_query_terms = list(arxiv_terms[:4])

        # If LLM somehow still returned empty retrieval terms (e.g. malformed output), backstop with heuristic
        if not arxiv_terms or not x_query_terms:
            heur = self._heuristic_optimize(
                draft,
                existing_topics=existing_topics,
                preserve_id=preserve_id,
                existing_source=existing_source,
            )
            if not arxiv_terms:
                arxiv_terms = heur.topic.arxiv_terms
            if not x_query_terms:
                x_query_terms = heur.topic.x_query_terms
            if not aliases:
                aliases = heur.topic.aliases

        optimized_topic = FocusTopic(
            id=topic_id,
            name=final_name,
            description=final_desc,
            aliases=aliases,
            arxiv_terms=arxiv_terms,
            x_query_terms=x_query_terms,
            category=draft.category,
            active=draft.active,
            source=existing_source,
        )

        summary_zh = " ".join(str(parsed.get("summary_zh") or "").split()).strip()[:360]
        raw_changes = parsed.get("changes_zh")
        changes_zh = (
            _dedup_strings([str(c)[:160] for c in raw_changes])[:6]
            if isinstance(raw_changes, list)
            else []
        )
        raw_overlaps = parsed.get("overlap_warnings_zh")
        overlap_warnings_zh = (
            _dedup_strings([str(w)[:220] for w in raw_overlaps])[:3]
            if isinstance(raw_overlaps, list)
            else []
        )
        raw_anti = parsed.get("suggested_anti_hints_zh")
        anti_hints_zh = (
            _dedup_strings([str(h)[:180] for h in raw_anti])[:3]
            if isinstance(raw_anti, list)
            else []
        )

        if not summary_zh:
            summary_zh = (
                f"已完成「{optimized_topic.name}」的语义定义优化，并生成 "
                f"{len(aliases)} 个术语别名、{len(arxiv_terms)} 组 arXiv 检索词与 "
                f"{len(x_query_terms)} 组 X 话题查询词。"
            )
        if not changes_zh:
            changes_zh = [
                f"优化语义范围与匹配边界（{len(final_desc)} 字符）",
                f"扩展 {len(aliases)} 个核心别名与同义术语",
                f"生成 {len(arxiv_terms)} 组英文 arXiv 学术检索词",
                f"生成 {len(x_query_terms)} 组 X 社区话题查询词",
            ]

        arxiv_preview = self.profile_store.build_topic_arxiv_query(optimized_topic)
        x_preview = self.profile_store._build_focus_x_query(optimized_topic)

        report = TopicOptimizationReport(
            optimized=True,
            mode="llm",
            provider=provider,
            summary_zh=summary_zh,
            changes_zh=changes_zh,
            overlap_warnings_zh=overlap_warnings_zh,
            suggested_anti_hints_zh=anti_hints_zh,
            arxiv_query_preview=arxiv_preview,
            x_query_preview=x_preview,
            original={
                "name": draft.name,
                "description": draft.description,
                "aliases": list(draft.aliases),
                "arxiv_terms": list(draft.arxiv_terms),
                "x_query_terms": list(draft.x_query_terms),
                "category": draft.category,
            },
            warning="",
        )
        return TopicOptimizationOutcome(topic=optimized_topic, optimization=report)

    def optimize(
        self,
        draft: FocusTopicDraft,
        *,
        preserve_id: str | None = None,
        existing_source: str = "user",
        tier: str = "tier1",
    ) -> TopicOptimizationOutcome:
        """Run one full semantic + arXiv + X query optimization round on a FocusTopicDraft."""
        existing_topics = self.profile_store.list_topics(active_only=False)
        anti_text = self.profile_store.render_anti_interests_prompt()
        provider = str(getattr(self.llm, "provider", "heuristic") or "heuristic").lower()

        if provider == "heuristic":
            return self._heuristic_optimize(
                draft,
                existing_topics=existing_topics,
                preserve_id=preserve_id,
                existing_source=existing_source,
            )

        prompt = self._build_llm_prompt(
            draft,
            existing_topics=existing_topics,
            anti_rules_text=anti_text,
            exclude_topic_id=preserve_id,
        )
        try:
            raw = self.llm.generate_text(
                prompt,
                tier=tier,
                system_instruction=self.SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
            )
            parsed = _extract_json_block(raw)
            return self._validate_and_merge_llm_output(
                parsed,
                draft,
                existing_topics=existing_topics,
                preserve_id=preserve_id,
                existing_source=existing_source,
                provider=provider,
            )
        except Exception as exc:
            err_msg = str(exc)[:240]
            logger.warning(
                "FocusTopicOptimizer LLM call failed (%s) for %r; falling back to heuristic optimizer.",
                err_msg,
                draft.name,
            )
            return self._heuristic_optimize(
                draft,
                existing_topics=existing_topics,
                preserve_id=preserve_id,
                existing_source=existing_source,
                warning=f"AI 优化调用失败，已自动使用本地规则补全：{err_msg}",
            )
