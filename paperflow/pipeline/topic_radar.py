"""Weekly Emerging Research Direction Discovery Engine (`TopicRadar`) for PaperFlow.

Scans recent multi-source corpus items (arXiv, Hugging Face, Frontier Blogs, X),
recent `screened_rejections`, and optional live arXiv cs.RO / Hugging Face Daily Papers
using Gemini 4 guided by `skills/topic-radar/SKILL.md`.

All generated proposals are persisted in `pending` state for explicit human-in-the-loop
approval via PaperFlow's Focus Directions UI (`FocusTopicsModal.tsx`) or CLI.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import httpx

from paperflow.adapters.arxiv import ATOM_NS
from paperflow.adapters.base import BROWSER_HEADERS, normalize_arxiv_id
from paperflow.config import Settings
from paperflow.dates import parse_to_utc_datetime
from paperflow.llm.client import LLMClient, _extract_json_block
from paperflow.models import ResearchItem, utc_now_iso
from paperflow.pipeline.interest_profile import (
    AntiInterestRule,
    FocusTopic,
    InterestProfileStore,
    ProposalEvidence,
    ProposalType,
    ScreenedRejection,
    TopicDiscoveryRun,
    TopicProposal,
    _dedup_strings,
    _slugify,
)
from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)

# Generic buzzwords prohibited by `skills/topic-radar/SKILL.md` Section 4.2
_BANNED_BUZZWORDS = frozenset(
    {
        "ai",
        "llm",
        "llms",
        "agi",
        "genai",
        "gen ai",
        "generative ai",
        "robotics",
        "robotics ai",
        "embodied ai",
        "deep learning",
        "machine learning",
        "autonomous systems",
        "artificial intelligence",
        "foundation model",
        "foundation models",
        "neural network",
        "neural networks",
    }
)

_VALID_EVIDENCE_SOURCES = frozenset({"arxiv", "huggingface", "blog", "social"})

# Curated technical robotics/embodied candidate patterns used ONLY in offline heuristic mode
_HEURISTIC_CANDIDATE_CONCEPTS: list[dict[str, Any]] = [
    {
        "slug": "visuotactile_foundation_models",
        "name": "Visuotactile Foundation Models",
        "patterns": [r"\bvisuotactile\b", r"\btactile\s+(?:foundation|world|policy|pretraining|representation)\b", r"\bgelsight\b"],
        "summary_zh": "融合高分辨率视触觉传感与预训练表征的通用接触式操作基础模型。",
        "rationale_zh": "近期多篇高分论文聚焦视触觉联合建模，可显著增强 Robotics Hand 的细粒度接触操作召回。",
        "description": "Visuotactile foundation models, optical tactile representations, and tactile-conditioned robot manipulation policies.",
        "aliases": ["Visuotactile Representation", "Tactile Policy", "Optical Tactile Sensing"],
        "arxiv_terms": ["visuotactile robot", "tactile foundation model", "tactile manipulation policy"],
        "x_query_terms": ["visuotactile", "tactile foundation model"],
    },
    {
        "slug": "vla_rl_post_training",
        "name": "VLA RL Post-Training",
        "patterns": [r"\b(?:vla|vision-language-action).{0,40}\b(?:post-training|online\s+rl|reinforcement\s+learning|rlhf|grpo)\b", r"\b(?:post-training|online\s+rl|residual\s+rl).{0,40}\b(?:vla|visuomotor|policy)\b"],
        "summary_zh": "通过在线/离线强化学习与残差策略微调提升预训练 VLA 的真机成功率。",
        "rationale_zh": "连接 VLA 与 RSI 两大核心方向，近期论文密集出现 VLA 后训练与在线 RL 微调范式。",
        "description": "Reinforcement learning post-training, residual RL refinement, and test-time optimization for Vision-Language-Action policies.",
        "aliases": ["VLA Post-Training", "Residual RL for VLA", "Online VLA Fine-Tuning"],
        "arxiv_terms": ["VLA reinforcement learning", "post-training vision-language-action", "residual RL manipulation"],
        "x_query_terms": ["VLA post-training", "VLA reinforcement learning"],
    },
    {
        "slug": "vla_action_tokenization",
        "name": "VLA Action Tokenization & Chunking",
        "patterns": [r"\baction\s+tokeniz", r"\bfast\s+tokeniz", r"\bdiscrete\s+action\s+token", r"\bflow[\s-]matching\s+action\b"],
        "summary_zh": "面向高频连续控制的新型动作分词器（如 FAST/DCT 动作编码）与流匹配动作块建模。",
        "rationale_zh": "动作表征效率是 VLA 推理频率与灵巧操作精度的关键瓶颈，值得单独追踪。",
        "description": "Continuous and frequency-space action tokenization, discrete action codecs, and flow-matching action chunking for robot policies.",
        "aliases": ["Action Tokenizer", "FAST Action Tokenizer", "Flow-Matching Action Head"],
        "arxiv_terms": ["action tokenizer robot", "flow matching action chunking", "action tokenization VLA"],
        "x_query_terms": ["action tokenizer", "action chunking VLA"],
    },
    {
        "slug": "whole_body_teleop_retargeting",
        "name": "Whole-Body Humanoid Retargeting",
        "patterns": [r"\bwhole-body\s+(?:teleop|retargeting|tracking)\b", r"\bhuman-to-humanoid\b", r"\bmotion\s+retargeting\b", r"\bexoskeleton\s+teleop\b"],
        "summary_zh": "面向人形机器人与双臂系统的全身遥操作与人类动作到机器人运动学重定向。",
        "rationale_zh": "将 Egocentric Human Data 与 Humanoid Loco-Manipulation 打通的关键数据管线方向。",
        "description": "Whole-body humanoid teleoperation, human-to-humanoid motion retargeting, and kinematic tracking controllers.",
        "aliases": ["Human-to-Humanoid Retargeting", "Whole-Body Teleoperation", "Motion Retargeting"],
        "arxiv_terms": ["humanoid motion retargeting", "whole-body teleoperation humanoid", "human-to-humanoid tracking"],
        "x_query_terms": ["humanoid retargeting", "whole-body teleoperation"],
    },
    {
        "slug": "interactive_4d_gaussian_real2sim",
        "name": "Interactive 4D Gaussian Real2Sim",
        "patterns": [r"\b4d\s*(?:gs|gaussian)\b", r"\barticulated.{0,30}\b(?:3dgs|gaussian\s+splatting|real2sim)\b", r"\bphysics[\s-]grounded\s+gaussian\b", r"\binteractive\s+gaussian\b"],
        "summary_zh": "结合物理仿真与动态 3D/4D 高斯泼溅的交互式可形变/关节物体 Real2Sim 重建。",
        "rationale_zh": "超越静态视觉重建，实现可交互物理资产自动生成，直接服务 Real2Sim 与仿真数据扩展。",
        "description": "Physics-grounded 3D/4D Gaussian Splatting for articulated and deformable object digitization in Real2Sim robotics pipelines.",
        "aliases": ["4DGS Robotics", "Articulated 3DGS", "Physics-Grounded Gaussian Splatting"],
        "arxiv_terms": ["4D Gaussian splatting robot", "articulated Real2Sim", "physics Gaussian splatting manipulation"],
        "x_query_terms": ["4D Gaussian splatting robot", "articulated Real2Sim"],
    },
    {
        "slug": "deformable_garment_manipulation",
        "name": "Deformable & Garment Manipulation",
        "patterns": [r"\bdeformable\s+(?:object\s+)?manipulation\b", r"\bgarment\s+(?:manipulation|folding)\b", r"\bcloth\s+(?:manipulation|folding)\b"],
        "summary_zh": "衣物折叠、柔性体与可形变物体的双臂灵巧操作及动力学建模。",
        "rationale_zh": "家庭通用机器人操作的核心长尾难题，结合 Real2Sim 柔性体仿真与双臂 VLA 进展迅速。",
        "description": "Bimanual and dexterous manipulation of cloth, garments, and deformable objects with particle/MPM simulation and visuomotor policies.",
        "aliases": ["Cloth Folding Robotics", "Garment Manipulation", "Soft Object Manipulation"],
        "arxiv_terms": ["deformable object manipulation robot", "garment folding robot", "bimanual cloth manipulation"],
        "x_query_terms": ["garment manipulation robot", "deformable manipulation"],
    },
    {
        "slug": "embodied_test_time_scaling",
        "name": "Embodied Test-Time Scaling & Verification",
        "patterns": [r"\btest-time\s+(?:scaling|compute|adaptation|search).{0,40}\b(?:robot|embodied|manipulation|vla)\b", r"\b(?:failure\s+detection|execution\s+verif|self-correct).{0,40}\b(?:robot|manipulation)\b"],
        "summary_zh": "具身智能测试时算力扩展、闭环执行验证器与在线失败自纠错机制。",
        "rationale_zh": "与 Agentic Manipulation 深度契合，通过测试时推理与验证提升长程任务鲁棒性。",
        "description": "Test-time compute scaling, visual execution verifiers, and closed-loop failure recovery for long-horizon robot manipulation.",
        "aliases": ["Robot Execution Verifier", "Embodied Test-Time Compute", "Closed-Loop Self-Correction"],
        "arxiv_terms": ["test-time scaling robot", "failure recovery manipulation VLM", "robot execution verifier"],
        "x_query_terms": ["embodied test-time scaling", "robot failure recovery"],
    },
]

_HEURISTIC_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "that", "this", "into", "over", "using",
        "via", "based", "towards", "toward", "learning", "model", "models", "robot",
        "robots", "robotics", "system", "systems", "method", "approach", "framework",
        "paper", "new", "open", "source", "large", "general", "policy", "policies",
        "control", "task", "tasks", "data", "training", "real", "world", "video",
        "vision", "language", "action", "human", "multi", "end", "high", "low",
        "deep", "neural", "benchmark", "eval", "evaluation", "release", "blog",
        "post", "thread", "update", "agent", "agents", "embodied", "manipulation",
    }
)

_ROBOTICS_ANCHOR_RE = re.compile(
    r"\b(robot|robotics|humanoid|embodied|manipulation|dexterous|bimanual|tactile|vla|wam|"
    r"sim2real|real2sim|isaac|mujoco|genesis|world\s+model|egocentric|teleop|locomotion|grasp)\b",
    re.I,
)


def _normalize_evidence_source(source_type: str, source_name: str) -> str:
    sname = (source_name or "").lower()
    stype = (source_type or "").lower()
    if sname == "arxiv" or sname.startswith("arxiv"):
        return "arxiv"
    if sname == "huggingface" or "huggingface" in sname:
        return "huggingface"
    if stype == "social" or sname.startswith("x_"):
        return "social"
    return "blog"


def _anchor_x_term(term: str) -> str:
    clean = " ".join(str(term or "").split()).strip()
    if not clean:
        return ""
    if _ROBOTICS_ANCHOR_RE.search(clean):
        return clean
    return f"{clean} robotics"


class TopicRadar:
    """Weekly emerging research direction discovery engine powered by Gemini 4 & SKILL.md."""

    def __init__(
        self,
        settings: Settings,
        profile_store: InterestProfileStore,
        repo: SQLiteRepository,
        llm: LLMClient | Any,
    ) -> None:
        self.settings = settings
        self.profile_store = profile_store
        self.repo = repo
        self.llm = llm

    def _load_skill_text(self) -> str:
        path = self.settings.topic_radar_skill_path
        if path.exists():
            return path.read_text(encoding="utf-8")
        return (
            "You are PaperFlow's Topic Radar for frontier Robotics & Embodied AI. "
            "Discover emerging technical directions, aliases, or recurring noise anti-rules "
            "grounded strictly in the provided corpus and return strict JSON only."
        )

    # ------------------------------------------------------------------
    # Multi-Source Grounded Evidence Collection
    # ------------------------------------------------------------------

    def _collect_local_corpus(self, lookback_days: int) -> list[dict[str, Any]]:
        all_recent: list[ResearchItem] = self.repo.list_items(sort_by="published", limit=120)
        if not all_recent:
            return []

        cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, lookback_days))
        in_window: list[ResearchItem] = []
        older: list[ResearchItem] = []
        for item in all_recent:
            dt = parse_to_utc_datetime(item.published_at or item.created_at)
            if dt is not None and dt >= cutoff:
                in_window.append(item)
            else:
                older.append(item)

        pool = in_window if len(in_window) >= 20 else (in_window + older)
        # Prefer high-scoring + recent items while preserving source diversity
        ranked = sorted(
            pool,
            key=lambda it: (
                1 if (it.published_at and (parse_to_utc_datetime(it.published_at) or cutoff) >= cutoff) else 0,
                round(it.relevance_score, 1),
                it.published_at or it.created_at or "",
            ),
            reverse=True,
        )[:80]

        out: list[dict[str, Any]] = []
        for it in ranked:
            out.append(
                {
                    "title": (it.title or "").strip()[:220],
                    "url": it.canonical_url or "",
                    "source": _normalize_evidence_source(it.source_type, it.source_name),
                    "source_name": it.source_name,
                    "score": round(float(it.relevance_score), 1),
                    "excerpt": " ".join((it.tldr_zh or it.abstract or "").split())[:420],
                    "tags": list(it.tags[:6]),
                }
            )
        return out

    def _scan_live_arxiv_cs_ro(self, max_results: int = 30) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            with httpx.Client(timeout=8.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
                resp = client.get(
                    "https://export.arxiv.org/api/query",
                    params={
                        "search_query": "cat:cs.RO",
                        "sortBy": "submittedDate",
                        "sortOrder": "descending",
                        "max_results": str(max_results),
                    },
                )
                resp.raise_for_status()
            root = ET.fromstring(resp.text)
            for entry in root.findall("atom:entry", ATOM_NS):
                raw_id = (entry.findtext("atom:id", "", ATOM_NS) or "").strip()
                arxiv_id = normalize_arxiv_id(raw_id)
                title = " ".join((entry.findtext("atom:title", "", ATOM_NS) or "").split())
                summary = " ".join((entry.findtext("atom:summary", "", ATOM_NS) or "").split())
                if not title:
                    continue
                url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else raw_id
                out.append(
                    {
                        "title": title[:220],
                        "url": url,
                        "source": "arxiv",
                        "source_name": "arxiv_live_cs_ro",
                        "score": 0.0,
                        "excerpt": summary[:420],
                        "tags": ["cs.RO"],
                    }
                )
        except Exception as exc:
            logger.debug("TopicRadar live arXiv cs.RO scan skipped: %s", exc)
        return out

    def _scan_live_hf_daily(self, max_results: int = 30) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            url = self.settings.config.sources.huggingface.daily_papers_url
            with httpx.Client(timeout=8.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
                resp = client.get(url)
                resp.raise_for_status()
                payload = resp.json()
            if not isinstance(payload, list):
                return []
            for entry in payload[:max_results]:
                if not isinstance(entry, dict):
                    continue
                paper = entry.get("paper") if isinstance(entry.get("paper"), dict) else entry
                title = " ".join(str(paper.get("title") or entry.get("title") or "").split())
                if not title:
                    continue
                pid = str(paper.get("id") or "").strip()
                summary = " ".join(str(paper.get("summary") or entry.get("summary") or "").split())
                canonical = f"https://huggingface.co/papers/{pid}" if pid else ""
                out.append(
                    {
                        "title": title[:220],
                        "url": canonical,
                        "source": "huggingface",
                        "source_name": "huggingface_live",
                        "score": 0.0,
                        "excerpt": summary[:420],
                        "tags": ["HuggingFace"],
                    }
                )
        except Exception as exc:
            logger.debug("TopicRadar live HF Daily Papers scan skipped: %s", exc)
        return out

    # ------------------------------------------------------------------
    # Prompt Building & Validation
    # ------------------------------------------------------------------

    def _build_discovery_prompt(
        self,
        *,
        all_topics: list[FocusTopic],
        all_anti_rules: list[AntiInterestRule],
        blocked_slugs: set[str],
        corpus: list[dict[str, Any]],
        rejections: list[ScreenedRejection],
        max_proposals: int,
    ) -> str:
        topics_payload = [
            {
                "id": t.id,
                "name": t.name,
                "category": t.category,
                "active": t.active,
                "aliases": t.aliases,
                "arxiv_terms": t.arxiv_terms,
                "x_query_terms": t.x_query_terms,
                "description": t.description,
            }
            for t in all_topics
        ]
        anti_payload = [
            {
                "id": r.id,
                "label": r.label,
                "active": r.active,
                "description": r.description,
            }
            for r in all_anti_rules
        ]
        rej_payload = [
            {
                "title": r.title[:180],
                "url": r.canonical_url,
                "source": _normalize_evidence_source(r.source_type, r.source_name),
                "source_name": r.source_name,
                "reason": r.reason[:200],
                "matched_anti_rule": r.matched_anti_rule,
            }
            for r in rejections
        ]

        return f"""Analyze the grounded recent Embodied AI & Robotics corpus below and generate up to {max_proposals} high-leverage emerging proposals (prefer 3-{max_proposals} crisp proposals; returning 0-2 is fine if quiet).

### 1. Current Focus Topics (DO NOT duplicate existing topics as `new_topic`; use `expand_aliases` with exact `target_topic_id` only if adding genuinely new acronyms/benchmarks):
{json.dumps(topics_payload, ensure_ascii=False)}

### 2. Current Anti-Interest Rules (DO NOT duplicate existing rules):
{json.dumps(anti_payload, ensure_ascii=False)}

### 3. Already-Pending or Recently Dismissed Slugs (60-day cooldown — DO NOT re-propose any of these):
{json.dumps(sorted(blocked_slugs), ensure_ascii=False)}

### 4. Grounded Recent Multi-Source Corpus ({len(corpus)} artifacts from arXiv, Hugging Face, Frontier Blogs, and X):
{json.dumps(corpus, ensure_ascii=False)}

### 5. Recent Screened Rejections ({len(rej_payload)} samples — inspect for recurring off-domain noise patterns for `new_anti_rule` OR under-recognized emerging robotics jargon):
{json.dumps(rej_payload, ensure_ascii=False)}

STRICT REQUIREMENTS:
- Follow `topic-radar/SKILL.md` Section 6 JSON output schema EXACTLY.
- Output ONLY a single valid JSON object with top-level keys `summary_zh` and `proposals`.
- Every proposal MUST cite >= 1 real item from Sections 4 or 5 above in `evidence[]` (never fabricate titles or URLs).
- Never emit generic buzzwords ("AI", "LLM", "AGI", "Robotics AI", "Embodied AI").
- Anchor `x_query_terms` with robotics/embodied context.
- Cap `proposals` at at most {max_proposals}.
"""

    def _validate_and_normalize_proposals(
        self,
        raw_proposals: list[dict[str, Any]],
        *,
        run_id: str,
        all_topics: list[FocusTopic],
        all_anti_rules: list[AntiInterestRule],
        blocked_slugs: set[str],
        max_proposals: int,
    ) -> list[TopicProposal]:
        topics_by_id = {t.id.lower(): t for t in all_topics}
        existing_topic_names = {t.name.strip().lower() for t in all_topics}
        existing_topic_slugs = {t.id.lower() for t in all_topics} | {
            _slugify(t.name) for t in all_topics
        }
        existing_anti_ids = {r.id.lower() for r in all_anti_rules} | {
            _slugify(r.label) for r in all_anti_rules
        }
        existing_anti_labels = {r.label.strip().lower() for r in all_anti_rules}

        seen_slugs: set[str] = set()
        validated: list[TopicProposal] = []

        for entry in raw_proposals:
            if not isinstance(entry, dict):
                continue

            name = " ".join(str(entry.get("name") or "").split()).strip()
            if not name or name.lower() in _BANNED_BUZZWORDS:
                continue

            raw_type = str(entry.get("proposal_type") or "new_topic").strip().lower()
            if raw_type not in ("new_topic", "expand_aliases", "new_anti_rule"):
                raw_type = "new_topic"
            proposal_type: ProposalType = raw_type  # type: ignore[assignment]

            slug = _slugify(str(entry.get("topic_slug") or name))
            if not slug or slug in blocked_slugs or slug in seen_slugs:
                continue
            if slug.replace("_", " ") in _BANNED_BUZZWORDS:
                continue

            target_topic_id = str(entry.get("target_topic_id") or "").strip()
            aliases = _dedup_strings(list(entry.get("aliases") or []))
            arxiv_terms = _dedup_strings(list(entry.get("arxiv_terms") or []))
            x_query_terms = _dedup_strings(list(entry.get("x_query_terms") or []))

            if proposal_type == "new_topic":
                if slug in existing_topic_slugs or name.lower() in existing_topic_names:
                    continue
                target_topic_id = ""
                x_query_terms = _dedup_strings([_anchor_x_term(t) for t in x_query_terms])
            elif proposal_type == "expand_aliases":
                target = topics_by_id.get(target_topic_id.lower()) or topics_by_id.get(
                    _slugify(target_topic_id)
                )
                if target is None:
                    continue
                target_topic_id = target.id
                existing_aliases_low = {a.lower() for a in target.aliases} | {target.name.lower()}
                existing_arxiv_low = {a.lower() for a in target.arxiv_terms}
                existing_x_low = {a.lower() for a in target.x_query_terms}
                aliases = [a for a in aliases if a.lower() not in existing_aliases_low and a.lower() not in _BANNED_BUZZWORDS]
                arxiv_terms = [a for a in arxiv_terms if a.lower() not in existing_arxiv_low]
                x_query_terms = _dedup_strings(
                    [_anchor_x_term(t) for t in x_query_terms if t.lower() not in existing_x_low]
                )
                if not (aliases or arxiv_terms or x_query_terms):
                    continue
            elif proposal_type == "new_anti_rule":
                if slug in existing_anti_ids or name.lower() in existing_anti_labels:
                    continue
                target_topic_id = ""
                arxiv_terms = []
                x_query_terms = []

            # Grounded evidence validation (require >= 1 real evidence item)
            raw_ev = entry.get("evidence") or []
            evidence: list[ProposalEvidence] = []
            if isinstance(raw_ev, list):
                for ev in raw_ev:
                    if isinstance(ev, dict):
                        ev_title = " ".join(str(ev.get("title") or "").split()).strip()
                        if not ev_title:
                            continue
                        ev_source = str(ev.get("source") or "arxiv").strip().lower()
                        if ev_source not in _VALID_EVIDENCE_SOURCES:
                            ev_source = _normalize_evidence_source(ev_source, ev_source)
                        evidence.append(
                            ProposalEvidence(
                                title=ev_title[:240],
                                url=str(ev.get("url") or "").strip(),
                                source=ev_source,
                                note=str(ev.get("note") or "").strip()[:240],
                            )
                        )
                    elif isinstance(ev, str) and ev.strip():
                        evidence.append(ProposalEvidence(title=ev.strip()[:240], source="arxiv"))
            if not evidence:
                continue

            try:
                novelty = float(entry.get("novelty_score", 0.8))
            except (TypeError, ValueError):
                novelty = 0.8
            novelty = round(max(0.0, min(1.0, novelty)), 2)

            summary_zh = str(entry.get("summary_zh") or "").strip()
            rationale_zh = str(entry.get("rationale_zh") or "").strip()
            description = str(entry.get("description") or summary_zh or name).strip()

            validated.append(
                TopicProposal(
                    run_id=run_id,
                    topic_slug=slug,
                    name=name[:120],
                    proposal_type=proposal_type,
                    target_topic_id=target_topic_id,
                    summary_zh=summary_zh[:400],
                    rationale_zh=rationale_zh[:400],
                    description=description[:600],
                    aliases=aliases[:10],
                    arxiv_terms=arxiv_terms[:8],
                    x_query_terms=x_query_terms[:8],
                    evidence=evidence[:5],
                    novelty_score=novelty,
                    status="pending",
                )
            )
            seen_slugs.add(slug)

        validated.sort(key=lambda p: p.novelty_score, reverse=True)
        return validated[:max_proposals]

    # ------------------------------------------------------------------
    # Offline Heuristic Discovery Fallback (Tests & Zero-LLM Mode)
    # ------------------------------------------------------------------

    def _heuristic_discover(
        self,
        *,
        corpus: list[dict[str, Any]],
        rejections: list[ScreenedRejection],
        all_topics: list[FocusTopic],
        all_anti_rules: list[AntiInterestRule],
        blocked_slugs: set[str],
        max_proposals: int,
    ) -> tuple[str, list[dict[str, Any]]]:
        existing_tokens: set[str] = set()
        for t in all_topics:
            existing_tokens.add(t.id.lower())
            existing_tokens.add(_slugify(t.name))
            existing_tokens.add(t.name.lower())
            for a in t.aliases + t.arxiv_terms:
                existing_tokens.add(a.lower())
                existing_tokens.add(_slugify(a))

        candidates: list[dict[str, Any]] = []

        # 1) Match curated emerging robotics sub-direction patterns against corpus
        for concept in _HEURISTIC_CANDIDATE_CONCEPTS:
            slug = concept["slug"]
            if slug in blocked_slugs or slug in existing_tokens:
                continue
            compiled = [re.compile(p, re.I) for p in concept["patterns"]]
            matched_docs = []
            for doc in corpus:
                hay = f"{doc.get('title', '')} {doc.get('excerpt', '')} {' '.join(doc.get('tags', []))}"
                if any(pat.search(hay) for pat in compiled):
                    matched_docs.append(doc)
            if matched_docs:
                novelty = round(min(0.95, 0.72 + 0.06 * len(matched_docs)), 2)
                candidates.append(
                    {
                        "topic_slug": slug,
                        "name": concept["name"],
                        "proposal_type": "new_topic",
                        "target_topic_id": "",
                        "summary_zh": concept["summary_zh"],
                        "rationale_zh": concept["rationale_zh"],
                        "description": concept["description"],
                        "aliases": concept["aliases"],
                        "arxiv_terms": concept["arxiv_terms"],
                        "x_query_terms": concept["x_query_terms"],
                        "evidence": [
                            {
                                "title": d["title"],
                                "url": d.get("url", ""),
                                "source": d.get("source", "arxiv"),
                                "note": f"Heuristic corpus signal ({d.get('source_name', d.get('source', 'arxiv'))})",
                            }
                            for d in matched_docs[:3]
                        ],
                        "novelty_score": novelty,
                    }
                )

        # 2) Extract recurring novel robotics bigrams from corpus titles if still under cap
        if len(candidates) < max_proposals and corpus:
            bigram_docs: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for doc in corpus:
                title = doc.get("title", "")
                if not _ROBOTICS_ANCHOR_RE.search(f"{title} {doc.get('excerpt', '')}"):
                    continue
                words = re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", title)
                low_words = [w.lower() for w in words]
                seen_in_doc: set[str] = set()
                for i in range(len(low_words) - 1):
                    w1, w2 = low_words[i], low_words[i + 1]
                    if w1 in _HEURISTIC_STOPWORDS or w2 in _HEURISTIC_STOPWORDS:
                        continue
                    phrase = f"{w1} {w2}"
                    slug = _slugify(phrase)
                    if (
                        slug in blocked_slugs
                        or slug in existing_tokens
                        or phrase in existing_tokens
                        or phrase in _BANNED_BUZZWORDS
                        or slug in {c["topic_slug"] for c in candidates}
                        or phrase in seen_in_doc
                    ):
                        continue
                    seen_in_doc.add(phrase)
                    bigram_docs[phrase].append(doc)

            ranked_bigrams = sorted(
                ((ph, docs) for ph, docs in bigram_docs.items() if len(docs) >= 2),
                key=lambda kv: len(kv[1]),
                reverse=True,
            )
            for phrase, docs in ranked_bigrams:
                if len(candidates) >= max_proposals:
                    break
                pretty = " ".join(w.upper() if len(w) <= 3 else w.capitalize() for w in phrase.split())
                slug = _slugify(phrase)
                candidates.append(
                    {
                        "topic_slug": slug,
                        "name": pretty,
                        "proposal_type": "new_topic",
                        "target_topic_id": "",
                        "summary_zh": f"近期文献中高频出现的前沿机器人技术方向「{pretty}」。",
                        "rationale_zh": f"在最近收录的 {len(docs)} 篇具身智能文献中反复出现，建议作为新兴子方向跟踪。",
                        "description": f"Emerging robotics and embodied AI research direction focused on {pretty}.",
                        "aliases": [pretty],
                        "arxiv_terms": [f"{phrase} robot"],
                        "x_query_terms": [_anchor_x_term(phrase)],
                        "evidence": [
                            {
                                "title": d["title"],
                                "url": d.get("url", ""),
                                "source": d.get("source", "arxiv"),
                                "note": "Recurring emerging phrase in recent corpus",
                            }
                            for d in docs[:3]
                        ],
                        "novelty_score": round(min(0.9, 0.70 + 0.05 * len(docs)), 2),
                    }
                )

        # 3) Check recurring uncategorized rejections for `new_anti_rule`
        if len(candidates) < max_proposals and rejections:
            existing_anti_ids = {r.id.lower() for r in all_anti_rules}
            rej_by_src: Counter[str] = Counter(
                r.source_name for r in rejections if r.source_name and not r.matched_anti_rule
            )
            for src_name, cnt in rej_by_src.most_common(2):
                if cnt < 2 or len(candidates) >= max_proposals:
                    continue
                slug = _slugify(f"anti_{src_name}_noise")
                if slug in blocked_slugs or slug in existing_anti_ids:
                    continue
                sample_rejs = [r for r in rejections if r.source_name == src_name][:3]
                candidates.append(
                    {
                        "topic_slug": slug,
                        "name": f"过滤 {src_name} 重复无关噪音",
                        "proposal_type": "new_anti_rule",
                        "target_topic_id": "",
                        "summary_zh": f"屏蔽来自 {src_name} 的高频非具身智能推广或闲聊内容。",
                        "rationale_zh": f"近期已连续拦截 {cnt} 条同类无关条目，加入语义屏蔽规则可进一步降噪。",
                        "description": f"Recurring off-topic noise pattern observed from {src_name}.",
                        "aliases": [src_name],
                        "arxiv_terms": [],
                        "x_query_terms": [],
                        "evidence": [
                            {
                                "title": r.title,
                                "url": r.canonical_url,
                                "source": _normalize_evidence_source(r.source_type, r.source_name),
                                "note": r.reason[:160],
                            }
                            for r in sample_rejs
                        ],
                        "novelty_score": 0.74,
                    }
                )

        summary_zh = (
            f"本地启发式雷达扫描 {len(corpus)} 条近期文献与 {len(rejections)} 条拦截样本，"
            f"提炼出 {min(len(candidates), max_proposals)} 个候选方向。"
            if candidates
            else "本地启发式雷达完成扫描，当前关注方向已覆盖近期核心文献主题。"
        )
        return summary_zh, candidates[:max_proposals]

    # ------------------------------------------------------------------
    # Public Discovery Entry Point
    # ------------------------------------------------------------------

    def run_weekly_discovery(
        self,
        *,
        force: bool = False,
        max_proposals: int | None = None,
        dry_run: bool = False,
        scan_live: bool | None = None,
    ) -> tuple[TopicDiscoveryRun, list[TopicProposal]]:
        """Execute a weekly emerging-topic discovery cycle with 24h idempotency & grounding."""
        cfg = self.settings.config.topic_discovery
        cap = max(1, min(int(max_proposals or cfg.max_proposals_per_run or 5), 10))

        # 1) 24h idempotency guard (unless force=True or dry_run=True)
        if not force and not dry_run:
            latest = self.profile_store.get_latest_discovery_run()
            if latest is not None and latest.status in ("done", "completed"):
                finished_dt = parse_to_utc_datetime(latest.finished_at or latest.started_at)
                if finished_dt is not None:
                    age_hours = (datetime.now(timezone.utc) - finished_dt).total_seconds() / 3600.0
                    if age_hours < float(cfg.min_hours_between_runs):
                        logger.info(
                            "Skipping TopicRadar run: latest run %s finished %.1fh ago (< %dh).",
                            latest.run_id,
                            age_hours,
                            cfg.min_hours_between_runs,
                        )
                        return latest, self.profile_store.list_proposals(status="pending", limit=50)

        provider = str(getattr(self.llm, "provider", "heuristic") or "heuristic").lower()
        run_id = f"radar_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        run = TopicDiscoveryRun(
            run_id=run_id,
            status="running",
            llm_provider=provider,
        )
        if not dry_run:
            self.profile_store.save_discovery_run(run)

        try:
            # 2) Gather grounded multi-source evidence
            all_topics = self.profile_store.list_topics(active_only=False)
            all_anti_rules = self.profile_store.list_anti_rules(active_only=False)
            pending_slugs = {
                p.topic_slug.lower()
                for p in self.profile_store.list_proposals(status="pending", limit=200)
                if p.topic_slug
            }
            dismissed_slugs = self.profile_store.list_recent_dismissed_slugs(days=60)
            blocked_slugs = pending_slugs | dismissed_slugs

            corpus = self._collect_local_corpus(lookback_days=cfg.lookback_days)
            seen_urls = {d["url"].rstrip("/").lower() for d in corpus if d.get("url")}
            seen_titles = {d["title"].lower() for d in corpus if d.get("title")}

            do_live_arxiv = cfg.scan_live_arxiv if scan_live is None else bool(scan_live)
            do_live_hf = cfg.scan_live_hf if scan_live is None else bool(scan_live)

            if do_live_arxiv:
                for item in self._scan_live_arxiv_cs_ro(max_results=30):
                    u = item["url"].rstrip("/").lower()
                    t = item["title"].lower()
                    if (u and u in seen_urls) or t in seen_titles:
                        continue
                    if u:
                        seen_urls.add(u)
                    seen_titles.add(t)
                    corpus.append(item)

            if do_live_hf:
                for item in self._scan_live_hf_daily(max_results=30):
                    u = item["url"].rstrip("/").lower()
                    t = item["title"].lower()
                    if (u and u in seen_urls) or t in seen_titles:
                        continue
                    if u:
                        seen_urls.add(u)
                    seen_titles.add(t)
                    corpus.append(item)

            rejections = self.profile_store.list_rejections(limit=30)
            sources_scanned = len(corpus) + len(rejections)

            # 3) Run Gemini 4 discovery or heuristic fallback
            if provider == "heuristic":
                summary_zh, raw_proposals = self._heuristic_discover(
                    corpus=corpus,
                    rejections=rejections,
                    all_topics=all_topics,
                    all_anti_rules=all_anti_rules,
                    blocked_slugs=blocked_slugs,
                    max_proposals=cap,
                )
            else:
                skill_text = self._load_skill_text()
                prompt = self._build_discovery_prompt(
                    all_topics=all_topics,
                    all_anti_rules=all_anti_rules,
                    blocked_slugs=blocked_slugs,
                    corpus=corpus[:110],
                    rejections=rejections,
                    max_proposals=cap,
                )
                raw_resp = self.llm.generate_text(
                    prompt,
                    tier="tier2",
                    system_instruction=skill_text,
                    response_mime_type="application/json",
                )
                parsed = _extract_json_block(raw_resp)
                summary_zh = str(parsed.get("summary_zh") or "").strip()[:400]
                raw_proposals = parsed.get("proposals") if isinstance(parsed, dict) else []
                if not isinstance(raw_proposals, list):
                    raw_proposals = []

            # 4) Validate, deduplicate, and ground proposals
            validated = self._validate_and_normalize_proposals(
                raw_proposals,
                run_id=run_id,
                all_topics=all_topics,
                all_anti_rules=all_anti_rules,
                blocked_slugs=blocked_slugs,
                max_proposals=cap,
            )

            # 5) Persist (unless dry_run) and finalize audit run
            if not dry_run:
                persisted = self.profile_store.save_proposals(validated)
            else:
                persisted = validated

            run = run.model_copy(
                update={
                    "finished_at": utc_now_iso(),
                    "status": "done",
                    "sources_scanned": sources_scanned,
                    "proposals_created": len(persisted),
                    "summary_zh": summary_zh
                    or f"本周共扫描 {sources_scanned} 条信号，生成 {len(persisted)} 条候选方向。",
                    "error": "",
                }
            )
            if not dry_run:
                self.profile_store.save_discovery_run(run)

            return run, persisted

        except Exception as exc:
            logger.exception("TopicRadar discovery run %s failed: %s", run_id, exc)
            failed_run = run.model_copy(
                update={
                    "finished_at": utc_now_iso(),
                    "status": "failed",
                    "error": str(exc)[:400],
                }
            )
            if not dry_run:
                self.profile_store.save_discovery_run(failed_run)
            raise
