"""Gemini-Powered Semantic Content Filter for PaperFlow.

Prevents off-topic X posts, gaming/PR blog articles, scraped website nav stubs, and
off-domain non-robotics papers from polluting PaperFlow's SQLite/LanceDB corpus while
keeping high recall for Robotics, Embodied AI, Real2Sim, Sim2Real, VLA, WAM,
Agentic Manipulation, Robotics Hand, RSI, Physics Simulation, Robot RL, and Ego Data.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from paperflow.config import SemanticFilterConfig
from paperflow.llm.client import LLMClient, _extract_json_block
from paperflow.models import RawResearchItem, ResearchItem
from paperflow.pipeline.interest_profile import InterestProfileStore, ScreenedRejection
from paperflow.storage.lancedb_store import LanceDBStore
from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Deterministic Nav-Stub & Heuristic Fallback Patterns
# ---------------------------------------------------------------------------

_OBVIOUS_NAV_TITLES = frozenset(
    {
        "blog",
        "blogs",
        "discover",
        "people",
        "team",
        "contact",
        "contact us",
        "about",
        "about us",
        "home",
        "news",
        "newsroom",
        "nvidia",
        "publications",
        "papers",
        "research",
        "careers",
        "jobs",
        "press",
        "economics",
        "alignment",
        "interpretability",
        "societal impacts",
        "frontier red team",
        "iris research group",
        "stanford artificial intelligence laboratory",
        "machine learning group",
        "resources",
        "insights",
        "overview",
        "products",
        "company",
        "privacy policy",
        "terms of service",
        "terms of use",
        "legal",
        "cookie policy",
        "subscribe",
        "newsletter",
        "events",
        "community",
    }
)

_NAV_PATH_SEGMENTS = frozenset(
    {
        "",
        "blog",
        "blogs",
        "discover",
        "people",
        "team",
        "contact",
        "about",
        "news",
        "newsroom",
        "publications",
        "research",
        "careers",
        "jobs",
        "press",
        "resources",
        "insights",
        "index.html",
        "home",
        "company",
    }
)

_HANDLE_PREFIX_RE = re.compile(r"^@[A-Za-z0-9_.\-]+:\s*")
_URL_RE = re.compile(r"https?://\S+")

_HEURISTIC_POSITIVE_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"\brobot(?:s|ics|ic)?\b",
        r"\bhumanoid(?:s)?\b",
        r"\bembodied\b",
        r"\bmanipulation\b",
        r"\bbimanual\b",
        r"\bdexterous\b",
        r"\bin-hand\b",
        r"\btactile\b",
        r"\bvisuotactile\b",
        r"\bvla\b",
        r"\bvision-language-action\b",
        r"\bworld\s+action\s+model\b",
        r"\bworld\s+model(?:s)?\b",
        r"\breal2sim\b",
        r"\breal-to-sim\b",
        r"\bsim2real\b",
        r"\bsim-to-real\b",
        r"\bisaac\s*(?:lab|sim|gr00t)\b",
        r"\bgr00t\b",
        r"\bnvidia\s+cosmos\b",
        r"\bmujoco\b",
        r"\bmjx\b",
        r"\bopenpi\b",
        r"\bpi0(?:\.5)?\b",
        r"\blerobot\b",
        r"\bdiffusion\s+policy\b",
        r"\baction\s+chunk",
        r"\bwhole-body\s+control\b",
        r"\bloco-manipulation\b",
        r"\begocentric\b",
        r"\bteleoperation\b",
        r"\bretargeting\b",
        r"\bphysical\s+self-play\b",
        r"\brobot\s+self-improvement\b",
        r"\brecursive\s+self-improvement\b",
        r"\bagentic\s+manipulation\b",
        r"\b3dgs\b",
        r"\bgaussian\s+splatting\b",
        r"\bspatial\s+intelligence\b",
        r"\bv-jepa\b",
        r"\bdreamer(?:v[234])?\b",
        r"\bgenesis\s+(?:simulator|physics|embodied)\b",
    )
]

_HEURISTIC_ANTI_PATTERNS: list[tuple[str, str, list[re.Pattern[str]]]] = [
    (
        "gaming_consumer_hardware",
        "Gaming / GeForce / DLSS / consumer hardware promotion unrelated to robotics.",
        [
            re.compile(p, re.I)
            for p in (
                r"\bgeforce\s+now\b",
                r"\bgeforce\s+rtx\b",
                r"\bdlss(?:\s*\d)?\b",
                r"\bblack\s+friday\b",
                r"\bcyber\s+monday\b",
                r"\bgame\s+ready\s+driver\b",
                r"\bvideo\s+game(?:s)?\b",
                r"\besports\b",
                r"\bsteam\s+deck\b",
                r"\bplaystation\b",
                r"\bxbox\b",
                r"\bgameplay\s+trailer\b",
                r"\bray\s+tracing\b.*\bgame",
            )
        ],
    ),
    (
        "corporate_pr_funding",
        "Corporate PR, funding, hiring, sponsorship, or non-technical announcement.",
        [
            re.compile(p, re.I)
            for p in (
                r"\bseries\s+[a-e]\b.*\b(?:funding|round|million|billion|\$)\b",
                r"\braises\s+\$\d+",
                r"\bvalued\s+at\s+\$\d+",
                r"\bappoints\b.*\b(?:cfo|ceo|cro|cmo|chief\s+financial|chief\s+revenue)\b",
                r"\bquarterly\s+earnings\b",
                r"\bstock\s+split\b",
                r"\bsec\s+filing\b",
                r"\bt-mobile\b",
                r"\bformula\s+1\b",
                r"\bhybrid\s+car\s+driver",
                r"\bwe\s+are\s+hiring\b",
                r"\bjoin\s+our\s+team\b",
                r"\bgraduation\s+day\b",
            )
        ],
    ),
    (
        "social_chatter_spam",
        "Casual social banter, sports, crypto, or stock-chart chatter without technical substance.",
        [
            re.compile(p, re.I)
            for p in (
                r"\brelative\s+strength\s+index\b",
                r"\bbuy\s+the\s+dip\b",
                r"\bmemecoin\b",
                r"\bsolana\b",
                r"\bbitcoin\b",
                r"\bcrypto\s+(?:trading|pump|signals?)\b",
                r"\bstock\s+(?:chart|ticker|rally|calls|puts)\b",
                r"\bwrestling\b",
                r"\bwwe\b",
                r"\bnfl\b",
                r"\bnba\b",
                r"\bhappy\s+(?:birthday|thanksgiving|holidays)\b",
                r"\bmerry\s+christmas\b",
                r"\bcongrats\s+to\b",
                r"\bcongratulations\s+to\b",
            )
        ],
    ),
    (
        "off_domain_verticals",
        "Off-domain vertical (clinical medicine, finance, legal/sales SaaS, climate, astronomy) without robotics transfer.",
        [
            re.compile(p, re.I)
            for p in (
                r"\bhypertension\b",
                r"\bblood\s+pressure\b",
                r"\bclinical\s+trial(?:s)?\b",
                r"\bpatient\s+(?:cohort|diagnosis|screening)\b",
                r"\bgenomics\b",
                r"\bprotein\s+folding\b",
                r"\bdrug\s+discovery\b",
                r"\bcancer\s+(?:diagnosis|screening|pathology)\b",
                r"\balgorithmic\s+trading\b",
                r"\bportfolio\s+optimization\b",
                r"\bstock\s+price\s+prediction\b",
                r"\blegal\s+contract(?:s)?\b",
                r"\bcustomer\s+support\s+(?:agent|automation|saas|case\s+study)\b",
                r"\bsales\s+enablement\b",
                r"\bdatacenter\s+cooling\b",
                r"\bweather\s+forecast(?:ing)?\b",
                r"\bexoplanet(?:s)?\b",
                r"\bastrophysics\b",
            )
        ],
    ),
]


# ---------------------------------------------------------------------------
# Decision Schema
# ---------------------------------------------------------------------------

class ScreenDecision(BaseModel):
    """Per-item accept/reject verdict produced by SemanticContentFilter."""

    item_id: str
    decision: Literal["accept", "reject"]
    matched_topics: list[str] = Field(default_factory=list)
    matched_anti_rule: str = ""
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    reason: str = ""


# ---------------------------------------------------------------------------
# Semantic Content Filter
# ---------------------------------------------------------------------------

class SemanticContentFilter:
    """Gemini-powered semantic relevance gatekeeper backed by InterestProfileStore."""

    SYSTEM_INSTRUCTION = (
        "You are PaperFlow's Semantic Relevance & Anti-Noise Auditor for a frontier "
        "Embodied AI and Robotics researcher. Judge strictly by technical substance and "
        "semantic relevance to the researcher's active Focus Directions — never by naive "
        "keyword matching. Return strictly valid JSON only."
    )

    def __init__(
        self,
        profile_store: InterestProfileStore,
        llm: LLMClient | Any,
        cfg: SemanticFilterConfig | None = None,
    ) -> None:
        self.profile_store = profile_store
        self.llm = llm
        self.cfg = cfg or SemanticFilterConfig()

    @staticmethod
    def is_obvious_nav_stub(item: RawResearchItem) -> tuple[bool, str]:
        """Fast deterministic pre-filter catching ONLY obvious website chrome/nav stubs or empty junk tweets."""
        title_clean = " ".join((item.title or "").split()).strip()
        title_low = title_clean.lower()
        body = " ".join((item.abstract or item.raw_content or "").split()).strip()

        # 1) Social posts: catch empty or ultra-short meaningless chatter with no paper/code links
        if item.source_type == "social":
            has_research_link = bool(
                item.arxiv_id or item.github_urls or item.pdf_url or item.related_pdf_url
            )
            if has_research_link:
                return False, ""
            stripped_title = _URL_RE.sub("", _HANDLE_PREFIX_RE.sub("", title_clean)).strip()
            stripped_body = _URL_RE.sub("", _HANDLE_PREFIX_RE.sub("", body)).strip()
            substantive = stripped_body if len(stripped_body) >= len(stripped_title) else stripped_title
            alpha_only = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "", substantive)
            if len(alpha_only) < 16:
                return True, f"Ultra-short social post without research links ({substantive[:40]!r})."
            return False, ""

        # 2) Blogs & tech reports: catch scraped nav chrome / index / directory landing pages
        if item.source_type in ("blog", "tech_report"):
            if item.source_name.startswith("gh_") or item.arxiv_id or item.github_urls or item.pdf_url:
                return False, ""

            parsed_url = urlparse(item.canonical_url or "")
            path_parts = [p.lower() for p in parsed_url.path.split("/") if p]
            is_shallow_nav_url = (
                len(path_parts) == 0
                or (len(path_parts) == 1 and path_parts[0] in _NAV_PATH_SEGMENTS)
                or (len(path_parts) == 2 and path_parts[-1] in _NAV_PATH_SEGMENTS)
                or any(seg in ("category", "categories", "tag", "tags", "author", "authors") for seg in path_parts)
            )

            if title_low in _OBVIOUS_NAV_TITLES:
                if len(body) < 1500 or is_shallow_nav_url:
                    return True, f"Website navigation/landing page stub ({title_clean!r})."

            if not title_clean or (is_shallow_nav_url and len(body) < 300 and len(title_clean.split()) <= 4):
                return True, f"Empty or bare section index page ({item.canonical_url})."

        return False, ""

    @staticmethod
    def _is_cs_ro_paper(item: RawResearchItem) -> bool:
        return any(str(c).strip().lower() == "cs.ro" for c in item.categories)

    def _should_screen(self, item: RawResearchItem) -> bool:
        # Official GitHub release Atom feeds bypass semantic LLM screening (only nav stub check runs)
        if item.source_name.startswith("gh_"):
            return False
        if item.source_type == "social":
            return self.cfg.filter_social
        if item.source_type in ("blog", "tech_report"):
            return self.cfg.filter_blogs
        if item.source_type == "paper":
            if self._is_cs_ro_paper(item):
                return False
            return self.cfg.filter_off_domain_papers
        return False

    def _heuristic_screen(self, item: RawResearchItem) -> ScreenDecision:
        """Conservative deterministic fallback used when LLM provider is `heuristic`."""
        text = " ".join(
            part
            for part in [item.title, item.abstract[:1200], item.raw_content[:800]]
            if part
        )
        has_positive = any(pat.search(text) for pat in _HEURISTIC_POSITIVE_PATTERNS)

        for rule_id, reason, patterns in _HEURISTIC_ANTI_PATTERNS:
            for pat in patterns:
                if pat.search(text):
                    # Hard gaming/PR/spam signals reject unless strongly robotics-focused
                    if rule_id == "gaming_consumer_hardware" or not has_positive:
                        return ScreenDecision(
                            item_id=item.id,
                            decision="reject",
                            matched_topics=[],
                            matched_anti_rule=rule_id,
                            confidence=0.88,
                            reason=reason,
                        )

        return ScreenDecision(
            item_id=item.id,
            decision="accept",
            matched_topics=["robotics_core"] if has_positive else [],
            matched_anti_rule="",
            confidence=0.72 if has_positive else 0.55,
            reason="Accepted by heuristic fallback (no explicit anti-interest violation).",
        )

    def _build_batch_prompt(self, batch: list[RawResearchItem]) -> str:
        interests_text = self.profile_store.render_interests_prompt()
        anti_text = self.profile_store.render_anti_interests_prompt()

        payload = []
        for it in batch:
            payload.append(
                {
                    "id": it.id,
                    "source_type": it.source_type,
                    "source_name": it.source_name,
                    "title": it.title[:240],
                    "canonical_url": it.canonical_url,
                    "categories": it.categories[:6],
                    "has_arxiv_or_github": bool(
                        it.arxiv_id or it.github_urls or it.pdf_url or it.related_pdf_url
                    ),
                    "excerpt": (it.abstract or it.raw_content)[:950],
                }
            )

        return f"""Audit the following {len(batch)} candidate items for a frontier Embodied AI & Robotics researcher.

### Active Focus Directions (ACCEPT if substantively relevant):
{interests_text}

### Explicit Anti-Interest Rules (REJECT if matched):
{anti_text}

### Semantic Judgment Rules (CRITICAL):
1. Judge strictly by **semantic substance and technical research relevance** — NEVER rely on naive keyword matching.
   - Example: A tweet mentioning "RSI" in stock trading or "world" in GeForce gaming MUST be REJECTED.
   - Example: A paper or blog describing real-world robot self-play, policy self-improvement, or 3DGS physical scene reconstruction without using the exact acronyms "RSI" or "Real2Sim" MUST be ACCEPTED.
2. Concrete **REJECT** examples:
   - NVIDIA GeForce NOW / DLSS / RTX gaming showcases, Black Friday/holiday consumer hardware deals, game dev marketing.
   - TRI human-driver / hybrid car PR stories, corporate funding rounds (Series A-E), acquisitions, executive hires, stock notices, F1/T-Mobile marketing sponsorships, graduation/lab-open-day announcements without technical results.
   - OpenAI / Anthropic enterprise sales, legal, or customer-support SaaS case studies.
   - Scraped website navigation / directory / empty landing pages.
   - X spam, personal banter, job-move congratulations, conference wrap-up chatter without technical insights, sports/wrestling/religion/crypto/stock posts.
   - Off-domain verticals with no robotics or embodied AI transfer (clinical wearables/hypertension/genomics/protein design, finance/trading, database analytics, datacenter cooling, climate/weather/astronomy).
3. Concrete **ACCEPT** examples:
   - VLA & generalist policies (pi0/pi0.5, OpenVLA, GR00T, Helix, SmolVLA, flow matching / diffusion action policies).
   - NVIDIA Cosmos, IsaacLab, Isaac Sim, Newton physics, Dynamo/RL for robotics, MuJoCo/MJX, Genesis.
   - World Labs 3DGS / spatial intelligence / World Action Models & World Models (Genie, V-JEPA, Dreamer, GAIA, 1X World Model).
   - Skild Steel / Physical Self-Play / Robot Self-Improvement (RSI) / online RL from real-world deployment experience.
   - Dexterous robot hand design/control/tactile sensing, bimanual & humanoid manipulation, Real2Sim & Sim2Real transfer, Agentic manipulation & embodied reasoning, Egocentric human-to-robot data (UMI, Ego4D, cross-embodiment).
   - For `paper` items (non-cs.RO arXiv/HuggingFace): also ACCEPT frontier transferable VLM, multimodal reasoning, 3D/4D vision, video-generation world modeling, RL, or agentic-planning papers whose techniques plausibly transfer to embodied AI or robotics; REJECT pure clinical/medical, finance, legal, astronomy, climate, or narrow unrelated NLP papers.

Return ONLY a valid JSON object matching this exact schema:
{{
  "decisions": [
    {{
      "id": "exact item id from input",
      "decision": "accept" | "reject",
      "matched_topics": ["topic_id_or_name"],
      "matched_anti_rule": "rule_id_or_empty_string",
      "confidence": 0.90,
      "reason": "One concise sentence (Chinese or English) explaining the semantic verdict."
    }}
  ]
}}

Candidate items (JSON):
{json.dumps(payload, ensure_ascii=False)}
"""

    def _screen_batch_with_llm(self, batch: list[RawResearchItem]) -> dict[str, ScreenDecision]:
        prompt = self._build_batch_prompt(batch)
        raw = self.llm.generate_text(
            prompt,
            tier="tier1",
            system_instruction=self.SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
        )
        parsed = _extract_json_block(raw)
        entries = parsed.get("decisions") if isinstance(parsed, dict) else None
        if not isinstance(entries, list):
            raise ValueError("Semantic filter LLM response missing 'decisions' list.")

        valid_ids = {it.id for it in batch}
        out: dict[str, ScreenDecision] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            eid = str(entry.get("id") or entry.get("item_id") or "").strip()
            if eid not in valid_ids:
                continue
            raw_dec = str(entry.get("decision") or "accept").strip().lower()
            decision: Literal["accept", "reject"] = "reject" if raw_dec == "reject" else "accept"
            try:
                conf = float(entry.get("confidence", 0.8))
            except (TypeError, ValueError):
                conf = 0.8
            conf = max(0.0, min(1.0, conf))
            topics = [
                str(t).strip()
                for t in (entry.get("matched_topics") or [])
                if str(t).strip()
            ][:6]
            out[eid] = ScreenDecision(
                item_id=eid,
                decision=decision,
                matched_topics=topics,
                matched_anti_rule=str(entry.get("matched_anti_rule") or "").strip(),
                confidence=conf,
                reason=str(entry.get("reason") or "").strip()[:300],
            )
        return out

    def filter_items(
        self,
        items: list[RawResearchItem],
        *,
        use_cache: bool = True,
        record_rejections: bool = True,
    ) -> tuple[list[RawResearchItem], list[ScreenedRejection]]:
        """Screen candidate items, returning (accepted_items, rejected_records)."""
        if not self.cfg.enabled or not items:
            return list(items), []

        current_ver = self.profile_store.get_profile_version()
        accepted_ids: set[str] = set()
        rejection_by_id: dict[str, ScreenedRejection] = {}
        new_rejections: list[ScreenedRejection] = []
        llm_candidates: list[RawResearchItem] = []

        for item in items:
            # 1) Cache check (invalidated automatically when profile_version increases)
            if use_cache:
                cached = self.profile_store.get_rejection(
                    item.id,
                    item.canonical_url,
                    profile_version=current_ver,
                )
                if cached is not None:
                    rejection_by_id[item.id] = cached
                    continue

            # 2) Always guard against obvious nav stubs (even on gh_* if malformed)
            is_stub, stub_reason = self.is_obvious_nav_stub(item)
            if is_stub:
                rej = ScreenedRejection(
                    item_id=item.id,
                    canonical_url=item.canonical_url,
                    source_type=item.source_type,
                    source_name=item.source_name,
                    title=item.title,
                    reason=stub_reason,
                    matched_anti_rule=(
                        "social_chatter_spam" if item.source_type == "social" else "web_nav_stubs"
                    ),
                    relevance_confidence=0.98,
                    profile_version=current_ver,
                )
                rejection_by_id[item.id] = rej
                new_rejections.append(rej)
                continue

            # 3) Route bypass vs semantic screening
            if not self._should_screen(item):
                accepted_ids.add(item.id)
                continue

            llm_candidates.append(item)

        # 4) Screen remaining candidates in batches
        provider = str(getattr(self.llm, "provider", "heuristic") or "heuristic").lower()
        batch_size = max(1, int(self.cfg.batch_size or 10))
        base_threshold = float(self.cfg.min_confidence_to_reject)

        for start in range(0, len(llm_candidates), batch_size):
            batch = llm_candidates[start : start + batch_size]
            decisions: dict[str, ScreenDecision] = {}

            if provider == "heuristic":
                decisions = {it.id: self._heuristic_screen(it) for it in batch}
            else:
                try:
                    decisions = self._screen_batch_with_llm(batch)
                except Exception as exc:
                    logger.warning(
                        "Semantic filter LLM batch failed (%d items): %s; failing open (accept).",
                        len(batch),
                        exc,
                    )
                    decisions = {}

            for item in batch:
                dec = decisions.get(item.id)
                if dec is None:
                    # Fail-open on transient error or partial LLM output
                    accepted_ids.add(item.id)
                    continue

                # Non-cs.RO papers use a slightly stricter reject confidence threshold to keep
                # frontier transferable AI/VLM/world-model/RL papers high-recall.
                effective_threshold = (
                    max(base_threshold, 0.75) if item.source_type == "paper" else base_threshold
                )
                if dec.decision == "reject" and dec.confidence >= effective_threshold:
                    rej = ScreenedRejection(
                        item_id=item.id,
                        canonical_url=item.canonical_url,
                        source_type=item.source_type,
                        source_name=item.source_name,
                        title=item.title,
                        reason=dec.reason or "Rejected as off-topic by semantic content filter.",
                        matched_anti_rule=dec.matched_anti_rule,
                        relevance_confidence=dec.confidence,
                        profile_version=current_ver,
                    )
                    rejection_by_id[item.id] = rej
                    new_rejections.append(rej)
                else:
                    accepted_ids.add(item.id)

        if record_rejections and new_rejections:
            self.profile_store.record_rejections(new_rejections)

        accepted_items = [it for it in items if it.id in accepted_ids]
        all_rejections = [rejection_by_id[it.id] for it in items if it.id in rejection_by_id]
        return accepted_items, all_rejections

    @staticmethod
    def _research_item_to_raw(item: ResearchItem) -> RawResearchItem:
        return RawResearchItem(
            id=item.id,
            source_type=item.source_type,
            source_name=item.source_name,
            title=item.title,
            authors=list(item.authors),
            abstract=item.abstract,
            raw_content=item.abstract,
            published_at=item.published_at,
            canonical_url=item.canonical_url,
            arxiv_id=item.arxiv_id,
            pdf_url=item.pdf_url,
            related_pdf_url=item.related_pdf_url,
            github_urls=list(item.github_urls),
            categories=list(item.categories),
            upvotes=item.upvotes,
        )

    def audit_existing_items(
        self,
        repo: SQLiteRepository,
        vector_store: LanceDBStore | None = None,
        *,
        source_types: tuple[str, ...] = ("social", "blog"),
        dry_run: bool = False,
        preserve_starred: bool = True,
    ) -> dict[str, Any]:
        """Audit existing stored items, optionally purging rejected items from SQLite & LanceDB."""
        existing_by_id: dict[str, ResearchItem] = {}
        for stype in source_types:
            for item in repo.list_items(source_type=stype, limit=10000):
                existing_by_id[item.id] = item

        preserved: list[ResearchItem] = []
        raw_candidates: list[RawResearchItem] = []

        for item in existing_by_id.values():
            if preserve_starred and (item.read_status == "starred" or item.tier2_status == "done"):
                preserved.append(item)
                continue
            raw_candidates.append(self._research_item_to_raw(item))

        kept_raws, rejections = self.filter_items(
            raw_candidates,
            use_cache=False,
            record_rejections=not dry_run,
        )

        deleted_count = 0
        if not dry_run and rejections:
            reject_ids = [r.item_id for r in rejections]
            deleted_count = repo.delete_items(reject_ids)
            if vector_store is not None:
                vector_store.delete_items(reject_ids, rebuild_fts=True)

        return {
            "dry_run": dry_run,
            "total_checked": len(raw_candidates),
            "preserved_count": len(preserved),
            "kept_count": len(kept_raws),
            "rejected_count": len(rejections),
            "deleted_count": deleted_count,
            "rejected_items": [
                {
                    "id": r.item_id,
                    "source_name": r.source_name,
                    "source_type": r.source_type,
                    "title": r.title,
                    "reason": r.reason,
                    "matched_anti_rule": r.matched_anti_rule,
                }
                for r in rejections
            ],
            "kept_items": [
                {
                    "id": it.id,
                    "source_name": it.source_name,
                    "source_type": it.source_type,
                    "title": it.title,
                }
                for it in kept_raws
            ],
        }
