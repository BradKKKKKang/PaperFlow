"""Persistent Focus Direction / Interest Profile Store for PaperFlow.

Manages:
1. Active & inactive Focus Directions (`interest_topics`) — core, emerging, and adjacent
   research themes with aliases, arXiv query terms, and X search terms.
2. Explicit Anti-Interest Rules (`interest_anti_rules`) — semantic exclusion boundaries.
3. Weekly Topic Discovery Proposals (`topic_proposals`) & Run Audit Logs (`topic_discovery_runs`).
4. Screened Rejection Cache (`screened_rejections`) versioned by `profile_version` so adding
   or updating focus directions automatically invalidates stale rejections.
5. Dynamic scope synchronization (`sync_scopes`) to WatchlistStore (`x_topic_focus_*` queries)
   and `config.yaml` (`profile.research_interests` & `profile.anti_interests`).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Literal
from urllib.parse import quote_plus

import yaml
from pydantic import BaseModel, Field

from paperflow.models import utc_now_iso

logger = logging.getLogger(__name__)

PROFILE_VERSION_META_KEY = "interest_profile_version"
FOCUS_X_TOPIC_PREFIX = "x_topic_focus_"

# Seed topics already covered by dedicated pinned x_topic_* entries in WATCHLIST_SEED.yaml.
# We only create x_topic_focus_* for these if the user/discovery expands their x_query_terms
# beyond the seed defaults, or if a managed x_topic_focus_* already exists.
_WATCHLIST_SEED_COVERED_TOPIC_IDS = frozenset(
    {
        "robotics_core",
        "real2sim",
        "sim2real",
        "vla",
        "wam",
        "agentic_manipulation",
        "simulation_rl",
        "ego_data",
    }
)


def _has_ascii_alnum(text: str) -> bool:
    return bool(re.search(r"[a-zA-Z0-9]", text or ""))


def _slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:max_len]
    return slug or f"topic_{uuid.uuid4().hex[:8]}"


_QUERY_NOISE_PREFIX_RE = re.compile(r"^(?:all|ti|abs|au|cat)\s*:\s*", re.I)
_QUERY_X_OP_RE = re.compile(r"(?:^|\s)(?:-?is:retweet|lang:[a-z]{2}|-?has:\w+)(?=\s|$)", re.I)
_GRAPHICS_3D_TOPIC_RE = re.compile(
    r"\b(3dgs|2dgs|4dgs|gaussian\s+splat|nerf|mesh|surface\s+reconstruction|"
    r"3d\s+reconstruction|scene\s+editing|3d\s+scene|rendering|spatial\s+intelligence)\b",
    re.I,
)


def _sanitize_query_phrase(term: str) -> str:
    """Clean a single arXiv/X search phrase by stripping stray operators, quotes, and parens."""
    clean = str(term or "").strip()
    if not clean:
        return ""
    clean = _QUERY_X_OP_RE.sub(" ", clean)
    clean = _QUERY_NOISE_PREFIX_RE.sub("", clean)
    clean = clean.replace('"', "").replace("'", "").replace("(", " ").replace(")", " ")
    # Remove stray leading/trailing boolean words
    clean = re.sub(r"^(?:AND|OR|NOT)\s+", "", clean, flags=re.I)
    clean = re.sub(r"\s+(?:AND|OR|NOT)$", "", clean, flags=re.I)
    clean = " ".join(clean.split()).strip(" ,;:/|")
    return clean


def _is_ascii_search_term(term: str) -> bool:
    if not term:
        return False
    if re.search(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", term):
        return False
    return bool(re.search(r"[A-Za-z0-9]{2,}", term))


def _dedup_strings(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        cleaned = " ".join(str(raw or "").split()).strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


# ---------------------------------------------------------------------------
# Pydantic Models
# ---------------------------------------------------------------------------

TopicCategory = Literal["core", "emerging", "adjacent"]
ProposalType = Literal["new_topic", "expand_aliases", "new_anti_rule"]
ProposalStatus = Literal["pending", "accepted", "dismissed"]


class FocusTopic(BaseModel):
    """Persistent research focus direction stored in `interest_topics`."""

    id: str
    name: str
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    arxiv_terms: list[str] = Field(default_factory=list)
    x_query_terms: list[str] = Field(default_factory=list)
    category: TopicCategory = "core"
    active: bool = True
    source: str = "seed"  # seed | user | weekly_discovery
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class AntiInterestRule(BaseModel):
    """Explicit semantic exclusion rule stored in `interest_anti_rules`."""

    id: str
    label: str
    description: str = ""
    active: bool = True
    source: str = "seed"
    created_at: str = Field(default_factory=utc_now_iso)


class ProposalEvidence(BaseModel):
    """Supporting paper/blog/social evidence for a TopicProposal."""

    title: str
    url: str = ""
    source: str = ""
    note: str = ""


class TopicProposal(BaseModel):
    """Candidate focus topic, alias expansion, or anti-rule awaiting user review."""

    id: str = Field(default_factory=lambda: f"prop_{uuid.uuid4().hex[:10]}")
    run_id: str = ""
    topic_slug: str
    name: str
    proposal_type: ProposalType = "new_topic"
    target_topic_id: str = ""
    summary_zh: str = ""
    rationale_zh: str = ""
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    arxiv_terms: list[str] = Field(default_factory=list)
    x_query_terms: list[str] = Field(default_factory=list)
    evidence: list[ProposalEvidence] = Field(default_factory=list)
    novelty_score: float = Field(default=0.8, ge=0.0, le=1.0)
    status: ProposalStatus = "pending"
    created_at: str = Field(default_factory=utc_now_iso)
    reviewed_at: str = ""


class TopicDiscoveryRun(BaseModel):
    """Audit record for a weekly/manual Topic Discovery execution."""

    run_id: str
    started_at: str = Field(default_factory=utc_now_iso)
    finished_at: str = ""
    status: str = "running"  # running | completed | failed | skipped
    sources_scanned: int = 0
    proposals_created: int = 0
    summary_zh: str = ""
    llm_provider: str = ""
    error: str = ""


class ScreenedRejection(BaseModel):
    """Audit + cache entry for an item rejected by SemanticContentFilter."""

    item_id: str
    canonical_url: str = ""
    source_type: str = ""
    source_name: str = ""
    title: str = ""
    reason: str = ""
    matched_anti_rule: str = ""
    relevance_confidence: float = 0.0
    profile_version: int = 1
    rejected_at: str = Field(default_factory=utc_now_iso)


# ---------------------------------------------------------------------------
# Default Seed Focus Directions & Anti-Interest Rules
# ---------------------------------------------------------------------------

def _default_seed_topics() -> list[FocusTopic]:
    return [
        FocusTopic(
            id="robotics_core",
            name="Robotics & Embodied AI",
            description=(
                "Generalist robot policies, humanoid and mobile manipulation, loco-manipulation, "
                "whole-body control, and physical AI foundation models."
            ),
            aliases=[
                "Embodied AI",
                "Physical AI",
                "Humanoid Robotics",
                "Robot Learning",
                "Loco-Manipulation",
                "Whole-Body Control",
            ],
            arxiv_terms=[
                "embodied AI",
                "humanoid robot",
                "robot foundation model",
                "whole-body control",
            ],
            x_query_terms=[
                "embodied AI",
                "humanoid robot",
                "physical AI",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="real2sim",
            name="Real2Sim",
            description=(
                "Real-to-simulation scene, object, articulation, and physics reconstruction "
                "(3DGS, differentiable physics, system identification, digital twins) for robotics."
            ),
            aliases=[
                "Real-to-Sim",
                "Real2Sim2Real",
                "3DGS Robotics",
                "Differentiable Physics System ID",
                "Digital Twin Robotics",
            ],
            arxiv_terms=[
                "Real2Sim",
                "real-to-sim",
                "real2sim2real",
                "digital twin robot",
            ],
            x_query_terms=[
                "Real2Sim",
                "real-to-sim",
                "real2sim2real",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="sim2real",
            name="Sim2Real",
            description=(
                "Zero-shot and few-shot simulation-to-real policy transfer, domain randomization, "
                "sim-real dynamics alignment, and residual real-world policy adaptation."
            ),
            aliases=[
                "Sim-to-Real",
                "Sim2Real Transfer",
                "Zero-Shot Sim2Real",
                "Domain Randomization",
                "Dynamics Alignment",
            ],
            arxiv_terms=[
                "Sim2Real",
                "sim-to-real",
                "sim-to-real transfer",
            ],
            x_query_terms=[
                "Sim2Real",
                "sim-to-real",
                "zero-shot sim2real",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="vla",
            name="VLA (Vision-Language-Action)",
            description=(
                "Vision-Language-Action foundation models, flow-matching & diffusion action chunking, "
                "and open-world generalist robot policies (pi0/pi0.5, GR00T, Helix, OpenVLA, SmolVLA, LBM)."
            ),
            aliases=[
                "Vision-Language-Action",
                "VLA",
                "pi0",
                "pi0.5",
                "OpenVLA",
                "GR00T",
                "Large Behavior Model",
                "LBM",
                "Action Chunking",
            ],
            arxiv_terms=[
                "vision-language-action",
                "VLA robot",
                "robot foundation policy",
                "large behavior model",
            ],
            x_query_terms=[
                "vision-language-action",
                "VLA",
                "OpenVLA",
                "GR00T",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="wam",
            name="WAM (World Action Models & Robot World Models)",
            description=(
                "World Action Models and predictive video/3D/4D embodied world models "
                "(Cosmos, Genie, Dreamer, V-JEPA, 1X World Model, GAIA) coupled with action planning "
                "and policy evaluation."
            ),
            aliases=[
                "World Action Model",
                "WAM",
                "Robot World Model",
                "Embodied World Model",
                "Video World Model",
                "NVIDIA Cosmos",
                "Action-Conditioned Video Generation",
            ],
            arxiv_terms=[
                "world action model",
                "world model robot",
                "action-conditioned video",
                "embodied world model",
            ],
            x_query_terms=[
                "world action model",
                "WAM",
                "robot world model",
                "NVIDIA Cosmos",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="agentic_manipulation",
            name="Agentic Manipulation",
            description=(
                "Long-horizon agentic robotics combining VLM/LLM task planning, tool use, "
                "closed-loop failure recovery, verification, and embodied reasoning for physical manipulation."
            ),
            aliases=[
                "Agentic Robotics",
                "Embodied Agent",
                "Long-Horizon Manipulation",
                "Embodied Reasoning",
                "VLM Task Planning",
                "Closed-Loop Failure Recovery",
            ],
            arxiv_terms=[
                "agentic manipulation",
                "embodied reasoning robot",
                "long-horizon manipulation",
                "robot task planning VLM",
            ],
            x_query_terms=[
                "agentic manipulation",
                "agentic robotics",
                "embodied reasoning",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="robotics_hand",
            name="Robotics Hand & Dexterous Manipulation",
            description=(
                "Multi-finger anthropomorphic & dexterous robot hands, visuotactile/tactile sensing, "
                "contact-rich in-hand reorientation, bimanual coordination, and hand-object retargeting."
            ),
            aliases=[
                "Robotics Hand",
                "Dexterous Hand",
                "Dexterous Manipulation",
                "In-Hand Manipulation",
                "Bimanual Manipulation",
                "Tactile Sensing",
                "Anthropomorphic Hand",
                "Force-Torque Control",
            ],
            arxiv_terms=[
                "dexterous hand",
                "dexterous manipulation",
                "in-hand manipulation",
                "tactile manipulation robot",
            ],
            x_query_terms=[
                "dexterous hand",
                "dexterous manipulation",
                "in-hand manipulation",
                "tactile robot",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="rsi",
            name="RSI (Robot Self-Improvement / Real-Sim-Interactive / Recursive Self-Improvement)",
            description=(
                "Autonomous robot self-improvement from real-world deployment experience, "
                "physical self-play, autonomous data flywheels, online RL/DAgger refinement, "
                "real-sim-interactive loops, and recursive self-improvement for embodied policies."
            ),
            aliases=[
                "Robot Self-Improvement",
                "Recursive Self-Improvement",
                "Real-Sim-Interactive",
                "Physical Self-Play",
                "Autonomous Data Flywheel",
                "Online Policy Refinement",
                "Learning from Experience",
            ],
            arxiv_terms=[
                "robot self-improvement",
                "self-improving robot",
                "physical self-play",
                "online RL robot manipulation",
            ],
            x_query_terms=[
                "robot self-improvement",
                "physical self-play",
                "self-improving robot",
                "recursive self-improvement",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="simulation_rl",
            name="Physics Simulation & Robot RL",
            description=(
                "GPU-accelerated physics simulators (IsaacLab, MuJoCo/MJX/MJWarp, Genesis, Newton, Drake), "
                "contact-rich simulation, and scalable online/offline reinforcement learning for robotics."
            ),
            aliases=[
                "Physics Simulation",
                "Robot RL",
                "IsaacLab",
                "MuJoCo",
                "MJX",
                "Genesis Simulator",
                "Newton Physics",
                "Offline RL Robotics",
            ],
            arxiv_terms=[
                "IsaacLab",
                "MuJoCo RL",
                "GPU physics simulation robot",
                "reinforcement learning manipulation",
            ],
            x_query_terms=[
                "IsaacLab",
                "MuJoCo",
                "Genesis simulator",
                "robot reinforcement learning",
            ],
            category="core",
            active=True,
            source="seed",
        ),
        FocusTopic(
            id="ego_data",
            name="Egocentric & Human-to-Robot Data",
            description=(
                "Egocentric human video datasets (Ego4D, Ego-Exo4D), UMI/handheld grippers, "
                "human-to-robot embodiment retargeting, cross-embodiment transfer, and scalable manipulation data."
            ),
            aliases=[
                "Egocentric Data",
                "Ego Data",
                "Human-to-Robot",
                "UMI",
                "Cross-Embodiment",
                "Human Video Pretraining",
                "Teleoperation Scaling",
            ],
            arxiv_terms=[
                "egocentric manipulation",
                "human-to-robot transfer",
                "cross-embodiment robot",
                "human video robot policy",
            ],
            x_query_terms=[
                "egocentric robot",
                "human-to-robot",
                "cross-embodiment",
                "UMI manipulation",
            ],
            category="core",
            active=True,
            source="seed",
        ),
    ]


def _default_seed_anti_rules() -> list[AntiInterestRule]:
    return [
        AntiInterestRule(
            id="gaming_consumer_hardware",
            label="游戏 / GeForce / DLSS / 消费硬件促销",
            description=(
                "Video games, GeForce NOW, DLSS/RTX gaming demos, game dev marketing, "
                "and Black Friday/holiday consumer hardware promotions."
            ),
            active=True,
            source="seed",
        ),
        AntiInterestRule(
            id="corporate_pr_funding",
            label="商业公关 / 融资并购 / 人事与股票公告",
            description=(
                "Series A/B/C/D/E funding PR, acquisitions, CFO/executive hires, office expansion, "
                "stock or legal notices, marketing sponsorships (e.g., F1, T-Mobile, hybrid car PR), "
                "and graduation/open-day announcements with no technical substance."
            ),
            active=True,
            source="seed",
        ),
        AntiInterestRule(
            id="web_nav_stubs",
            label="网站导航页 / 目录页 / 空壳落地页",
            description=(
                "Scraped website navigation chrome or index pages (People, Contact, Discover, "
                "Blog index, Category landing pages) without substantive technical article content."
            ),
            active=True,
            source="seed",
        ),
        AntiInterestRule(
            id="social_chatter_spam",
            label="社交闲聊 / 祝贺水贴 / 股票币圈 / 无关热梗",
            description=(
                "Personal life updates, job-move congratulations, conference wrap-ups without technical "
                "substance, wrestling/sports/religion/crypto/stock-chart spam, and casual banter."
            ),
            active=True,
            source="seed",
        ),
        AntiInterestRule(
            id="off_domain_verticals",
            label="非具身垂直领域（纯医疗/金融/法务/企业客服/气候/天文）",
            description=(
                "Clinical wearables/hypertension/genomics/protein design, pure finance/market forecasting, "
                "legal/sales/customer-support SaaS case studies, database analytics, datacenter cooling, "
                "and climate/weather/astronomy/quantum games with no transfer to robotics or embodied AI."
            ),
            active=True,
            source="seed",
        ),
    ]


_SEED_X_TERMS_BY_ID: dict[str, set[str]] = {
    t.id: {x.lower() for x in t.x_query_terms} for t in _default_seed_topics()
}


# ---------------------------------------------------------------------------
# SQLite Schema & Store
# ---------------------------------------------------------------------------

INTEREST_PROFILE_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 30000;

CREATE TABLE IF NOT EXISTS meta_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interest_topics (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    arxiv_terms_json TEXT NOT NULL DEFAULT '[]',
    x_query_terms_json TEXT NOT NULL DEFAULT '[]',
    category TEXT NOT NULL DEFAULT 'core',
    active INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'seed',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_interest_topics_active ON interest_topics(active, category);

CREATE TABLE IF NOT EXISTS interest_anti_rules (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'seed',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_interest_anti_active ON interest_anti_rules(active);

CREATE TABLE IF NOT EXISTS topic_proposals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL DEFAULT '',
    topic_slug TEXT NOT NULL,
    name TEXT NOT NULL,
    proposal_type TEXT NOT NULL DEFAULT 'new_topic',
    target_topic_id TEXT NOT NULL DEFAULT '',
    summary_zh TEXT NOT NULL DEFAULT '',
    rationale_zh TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    arxiv_terms_json TEXT NOT NULL DEFAULT '[]',
    x_query_terms_json TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    novelty_score REAL NOT NULL DEFAULT 0.8,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    reviewed_at TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_topic_proposals_status ON topic_proposals(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_topic_proposals_slug ON topic_proposals(topic_slug, status);

CREATE TABLE IF NOT EXISTS topic_discovery_runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    sources_scanned INTEGER NOT NULL DEFAULT 0,
    proposals_created INTEGER NOT NULL DEFAULT 0,
    summary_zh TEXT NOT NULL DEFAULT '',
    llm_provider TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_topic_runs_started ON topic_discovery_runs(started_at DESC);

CREATE TABLE IF NOT EXISTS screened_rejections (
    item_id TEXT PRIMARY KEY,
    canonical_url TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    matched_anti_rule TEXT NOT NULL DEFAULT '',
    relevance_confidence REAL NOT NULL DEFAULT 0.0,
    profile_version INTEGER NOT NULL DEFAULT 1,
    rejected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_screened_url ON screened_rejections(canonical_url);
CREATE INDEX IF NOT EXISTS idx_screened_ver ON screened_rejections(profile_version);
CREATE INDEX IF NOT EXISTS idx_screened_time ON screened_rejections(rejected_at DESC);
CREATE INDEX IF NOT EXISTS idx_screened_type ON screened_rejections(source_type, rejected_at DESC);
"""


class InterestProfileStore:
    """SQLite-backed store sharing `paperflow.db` for Focus Directions, Proposals, and Screening Cache."""

    def __init__(self, db_path: Path, *, auto_seed: bool = True) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        if auto_seed:
            self.ensure_seeded()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(INTEREST_PROFILE_SCHEMA_SQL)

    def ensure_seeded(self) -> tuple[int, int]:
        """Idempotently seed default FocusTopics and AntiInterestRules when tables are empty."""
        topics_seeded = 0
        rules_seeded = 0
        now = utc_now_iso()

        with self.connect() as conn:
            ver_row = conn.execute(
                "SELECT value FROM meta_kv WHERE key = ?", (PROFILE_VERSION_META_KEY,)
            ).fetchone()
            if ver_row is None:
                conn.execute(
                    "INSERT INTO meta_kv (key, value, updated_at) VALUES (?, '1', ?)",
                    (PROFILE_VERSION_META_KEY, now),
                )

            topic_cnt = conn.execute("SELECT COUNT(*) FROM interest_topics").fetchone()[0]
            if topic_cnt == 0:
                for topic in _default_seed_topics():
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO interest_topics (
                            id, name, description, aliases_json, arxiv_terms_json,
                            x_query_terms_json, category, active, source, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            topic.id,
                            topic.name,
                            topic.description,
                            json.dumps(topic.aliases, ensure_ascii=False),
                            json.dumps(topic.arxiv_terms, ensure_ascii=False),
                            json.dumps(topic.x_query_terms, ensure_ascii=False),
                            topic.category,
                            int(topic.active),
                            topic.source,
                            topic.created_at,
                            topic.updated_at,
                        ),
                    )
                    topics_seeded += 1

            rule_cnt = conn.execute("SELECT COUNT(*) FROM interest_anti_rules").fetchone()[0]
            if rule_cnt == 0:
                for rule in _default_seed_anti_rules():
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO interest_anti_rules (
                            id, label, description, active, source, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            rule.id,
                            rule.label,
                            rule.description,
                            int(rule.active),
                            rule.source,
                            rule.created_at,
                        ),
                    )
                    rules_seeded += 1

        return topics_seeded, rules_seeded

    # ------------------------------------------------------------------
    # Profile Version Tracking
    # ------------------------------------------------------------------

    def get_profile_version(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM meta_kv WHERE key = ?", (PROFILE_VERSION_META_KEY,)
            ).fetchone()
            if not row:
                return 1
            try:
                return max(1, int(row["value"]))
            except (TypeError, ValueError):
                return 1

    def bump_profile_version(self) -> int:
        now = utc_now_iso()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM meta_kv WHERE key = ?", (PROFILE_VERSION_META_KEY,)
            ).fetchone()
            try:
                cur = int(row["value"]) if row else 1
            except (TypeError, ValueError):
                cur = 1
            new_ver = max(1, cur) + 1
            conn.execute(
                """
                INSERT INTO meta_kv (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value=excluded.value,
                    updated_at=excluded.updated_at
                """,
                (PROFILE_VERSION_META_KEY, str(new_ver), now),
            )
            return new_ver

    # ------------------------------------------------------------------
    # Focus Topics CRUD
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_topic(row: sqlite3.Row) -> FocusTopic:
        return FocusTopic(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            aliases=json.loads(row["aliases_json"] or "[]"),
            arxiv_terms=json.loads(row["arxiv_terms_json"] or "[]"),
            x_query_terms=json.loads(row["x_query_terms_json"] or "[]"),
            category=row["category"],
            active=bool(row["active"]),
            source=row["source"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_topics(self, active_only: bool = False) -> list[FocusTopic]:
        where = "WHERE active = 1" if active_only else ""
        sql = f"""
            SELECT * FROM interest_topics
            {where}
            ORDER BY
                CASE category WHEN 'core' THEN 0 WHEN 'emerging' THEN 1 ELSE 2 END,
                active DESC,
                created_at ASC,
                id ASC
        """
        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
            return [self._row_to_topic(r) for r in rows]

    def get_topic(self, topic_id: str) -> FocusTopic | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM interest_topics WHERE id = ?", (topic_id,)
            ).fetchone()
            return self._row_to_topic(row) if row else None

    def upsert_topic(self, topic: FocusTopic, *, bump_version: bool = True) -> FocusTopic:
        clean_id = _slugify(topic.id or topic.name)
        now = utc_now_iso()
        normalized = topic.model_copy(
            update={
                "id": clean_id,
                "name": topic.name.strip() or clean_id,
                "description": topic.description.strip(),
                "aliases": _dedup_strings(topic.aliases),
                "arxiv_terms": _dedup_strings(topic.arxiv_terms),
                "x_query_terms": _dedup_strings(topic.x_query_terms),
                "updated_at": now,
            }
        )
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO interest_topics (
                    id, name, description, aliases_json, arxiv_terms_json,
                    x_query_terms_json, category, active, source, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    description=excluded.description,
                    aliases_json=excluded.aliases_json,
                    arxiv_terms_json=excluded.arxiv_terms_json,
                    x_query_terms_json=excluded.x_query_terms_json,
                    category=excluded.category,
                    active=excluded.active,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (
                    normalized.id,
                    normalized.name,
                    normalized.description,
                    json.dumps(normalized.aliases, ensure_ascii=False),
                    json.dumps(normalized.arxiv_terms, ensure_ascii=False),
                    json.dumps(normalized.x_query_terms, ensure_ascii=False),
                    normalized.category,
                    int(normalized.active),
                    normalized.source,
                    normalized.created_at,
                    normalized.updated_at,
                ),
            )
        if bump_version:
            self.bump_profile_version()
        return self.get_topic(normalized.id) or normalized

    def delete_topic(self, topic_id: str, *, bump_version: bool = True) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM interest_topics WHERE id = ?", (topic_id,))
            deleted = (cur.rowcount or 0) > 0
        if deleted and bump_version:
            self.bump_profile_version()
        return deleted

    # ------------------------------------------------------------------
    # Anti-Interest Rules CRUD
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_anti_rule(row: sqlite3.Row) -> AntiInterestRule:
        return AntiInterestRule(
            id=row["id"],
            label=row["label"],
            description=row["description"],
            active=bool(row["active"]),
            source=row["source"],
            created_at=row["created_at"],
        )

    def list_anti_rules(self, active_only: bool = False) -> list[AntiInterestRule]:
        where = "WHERE active = 1" if active_only else ""
        sql = f"SELECT * FROM interest_anti_rules {where} ORDER BY active DESC, created_at ASC, id ASC"
        with self.connect() as conn:
            rows = conn.execute(sql).fetchall()
            return [self._row_to_anti_rule(r) for r in rows]

    def get_anti_rule(self, rule_id: str) -> AntiInterestRule | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM interest_anti_rules WHERE id = ?", (rule_id,)
            ).fetchone()
            return self._row_to_anti_rule(row) if row else None

    def upsert_anti_rule(
        self, rule: AntiInterestRule, *, bump_version: bool = True
    ) -> AntiInterestRule:
        clean_id = _slugify(rule.id or rule.label)
        normalized = rule.model_copy(
            update={
                "id": clean_id,
                "label": rule.label.strip() or clean_id,
                "description": rule.description.strip(),
            }
        )
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO interest_anti_rules (
                    id, label, description, active, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    label=excluded.label,
                    description=excluded.description,
                    active=excluded.active,
                    source=excluded.source
                """,
                (
                    normalized.id,
                    normalized.label,
                    normalized.description,
                    int(normalized.active),
                    normalized.source,
                    normalized.created_at,
                ),
            )
        if bump_version:
            self.bump_profile_version()
        return self.get_anti_rule(normalized.id) or normalized

    def delete_anti_rule(self, rule_id: str, *, bump_version: bool = True) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM interest_anti_rules WHERE id = ?", (rule_id,))
            deleted = (cur.rowcount or 0) > 0
        if deleted and bump_version:
            self.bump_profile_version()
        return deleted

    # ------------------------------------------------------------------
    # Prompt Rendering & Dynamic Scope Generation
    # ------------------------------------------------------------------

    def render_interests_prompt(self) -> str:
        """Structured text summary of active Focus Directions for Gemini filtering & scoring."""
        topics = self.list_topics(active_only=True)
        if not topics:
            return "Robotics, Embodied AI, VLA, WAM, Real2Sim, Sim2Real, Dexterous Manipulation, Robot RL."
        lines: list[str] = []
        for t in topics:
            alias_str = f" | Aliases: {', '.join(t.aliases[:8])}" if t.aliases else ""
            desc = t.description or t.name
            lines.append(f"- [{t.category}] {t.name} (id={t.id}): {desc}{alias_str}")
        return "\n".join(lines)

    def render_anti_interests_prompt(self) -> str:
        """Structured text summary of active Anti-Interest Rules for Gemini filtering & scoring."""
        rules = self.list_anti_rules(active_only=True)
        if not rules:
            return "Gaming promos, corporate PR/funding, website nav stubs, off-domain non-embodied verticals."
        lines: list[str] = []
        for r in rules:
            desc = f": {r.description}" if r.description else ""
            lines.append(f"- [{r.id}] {r.label}{desc}")
        return "\n".join(lines)

    @staticmethod
    def _arxiv_cat_scope_for_topic(topic: FocusTopic) -> str:
        hay = " ".join([topic.name, topic.description, *topic.aliases, *topic.arxiv_terms])
        if _GRAPHICS_3D_TOPIC_RE.search(hay):
            return "(cat:cs.RO OR cat:cs.AI OR cat:cs.CV OR cat:cs.LG OR cat:cs.GR)"
        return "(cat:cs.RO OR cat:cs.AI OR cat:cs.CV OR cat:cs.LG)"

    @staticmethod
    def _format_arxiv_term(term: str) -> str:
        clean = _sanitize_query_phrase(term)
        if not clean:
            return ""
        return f'all:"{clean}"' if (" " in clean or "-" in clean) else f"all:{clean}"

    @classmethod
    def _topic_arxiv_clauses(cls, topic: FocusTopic, max_terms: int = 5) -> list[str]:
        raw_terms = topic.arxiv_terms or topic.aliases[:4] or [topic.name]
        sanitized = [_sanitize_query_phrase(x) for x in raw_terms]
        sanitized = [s for s in sanitized if s]
        ascii_only = [s for s in sanitized if _is_ascii_search_term(s)]
        chosen = ascii_only if ascii_only else sanitized
        return [
            ft
            for ft in (cls._format_arxiv_term(x) for x in _dedup_strings(chosen)[:max_terms])
            if ft
        ]

    @classmethod
    def build_topic_arxiv_query(cls, topic: FocusTopic) -> str:
        """Build a single syntactically valid arXiv API search query for one FocusTopic."""
        clauses = cls._topic_arxiv_clauses(topic, max_terms=5)
        if not clauses:
            return ""
        or_clause = " OR ".join(clauses)
        cat_scope = cls._arxiv_cat_scope_for_topic(topic)
        return f"({or_clause}) AND {cat_scope}"

    def build_arxiv_extra_queries(self, max_queries: int = 5) -> list[str]:
        """Build bounded, syntactically valid arXiv API queries from active FocusTopics.

        Prioritizes user-submitted and newly discovered (`emerging`) topics (newest first)
        so adding or optimizing a Focus Direction immediately improves arXiv recall, then
        fills up to `max_queries` with concise grouped core robotics queries.
        """
        cap = max(1, min(int(max_queries), 6))
        active = self.list_topics(active_only=True)
        if not active:
            return []

        def _priority(t: FocusTopic) -> tuple[int, int, str]:
            source_rank = 0 if t.source == "user" else (1 if (t.source != "seed" or t.category == "emerging") else 2)
            cat_rank = {"emerging": 0, "core": 1, "adjacent": 2}.get(t.category, 2)
            # Sort newest updated_at first within the same priority tier
            return (source_rank, cat_rank, t.updated_at or "")

        # Two-pass stable sort: newest updated_at first, then source_rank + cat_rank ascending
        by_recency = sorted(active, key=lambda t: t.updated_at or "", reverse=True)
        ordered = sorted(by_recency, key=lambda t: (_priority(t)[0], _priority(t)[1]))

        # Collect per-topic (clauses, cat_scope) groups
        topic_groups: list[tuple[list[str], str]] = []
        for t in ordered:
            formatted = self._topic_arxiv_clauses(t, max_terms=4)
            if formatted:
                topic_groups.append((formatted, self._arxiv_cat_scope_for_topic(t)))

        if not topic_groups:
            return []

        queries: list[str] = []
        # If we have more topic groups than max_queries, pair trailing groups together
        # so newest user/emerging directions get dedicated queries while core topics still fit.
        idx = 0
        while idx < len(topic_groups) and len(queries) < cap:
            remaining_groups = len(topic_groups) - idx
            remaining_slots = cap - len(queries)
            if remaining_groups > remaining_slots and idx >= 1:
                clauses_a, scope_a = topic_groups[idx]
                clauses_b, scope_b = topic_groups[idx + 1]
                combined = list(dict.fromkeys(clauses_a + clauses_b))[:6]
                cat_scope = scope_a if "cs.GR" in scope_a else scope_b
                idx += 2
            else:
                clauses_a, cat_scope = topic_groups[idx]
                combined = list(dict.fromkeys(clauses_a))[:5]
                idx += 1
            or_clause = " OR ".join(combined)
            queries.append(f"({or_clause}) AND {cat_scope}")

        return queries

    @staticmethod
    def _build_focus_x_query(topic: FocusTopic, max_len: int = 420) -> str:
        """Build a domain-contextualized X query that avoids bare ambiguous terms."""
        raw_terms = _dedup_strings(topic.x_query_terms)[:6]
        if not raw_terms:
            return ""
        sanitized = [_sanitize_query_phrase(term) for term in raw_terms]
        sanitized = [s for s in sanitized if s]
        ascii_terms = [s for s in sanitized if _is_ascii_search_term(s)]
        usable = ascii_terms[:5] if ascii_terms else sanitized[:5]

        formatted_terms: list[str] = []
        for clean in usable:
            formatted_terms.append(f'"{clean}"' if (" " in clean or "-" in clean) else clean)
        if not formatted_terms:
            return ""

        hay = " ".join([topic.name, topic.description, *topic.aliases, *usable])
        if _GRAPHICS_3D_TOPIC_RE.search(hay):
            context = "(3D OR mesh OR scene OR robot OR robotics OR embodied)"
        else:
            context = "(robot OR robotics OR embodied OR manipulation OR humanoid)"
        suffix = f" {context} -is:retweet lang:en"

        selected: list[str] = []
        for ft in formatted_terms:
            cand = selected + [ft]
            core = "(" + " OR ".join(cand) + ")"
            if len(core) + len(suffix) <= max_len:
                selected = cand
            elif not selected:
                selected = [ft[: max(16, max_len - len(suffix) - 4)]]
                break
        if not selected:
            return ""
        return "(" + " OR ".join(selected) + ")" + suffix

    @staticmethod
    def _needs_managed_focus_x_topic(topic: FocusTopic, existing_focus_ids: set[str]) -> bool:
        if not topic.active or not topic.x_query_terms:
            return False
        focus_id = f"{FOCUS_X_TOPIC_PREFIX}{_slugify(topic.id)}"
        if focus_id in existing_focus_ids:
            return True
        if topic.source != "seed" or topic.category != "core":
            return True
        if topic.id not in _WATCHLIST_SEED_COVERED_TOPIC_IDS:
            return True
        # Also manage if a seeded core topic received additional x_query_terms beyond seed defaults
        seed_terms = _SEED_X_TERMS_BY_ID.get(topic.id, set())
        cur_terms = {x.lower() for x in topic.x_query_terms}
        return bool(cur_terms - seed_terms)

    def sync_scopes(
        self,
        watchlist_store: Any = None,
        config_path: Path | None = None,
    ) -> dict[str, Any]:
        """Synchronize active FocusTopics & AntiInterestRules to WatchlistStore and config.yaml."""
        x_topics_created: list[str] = []
        x_topics_updated: list[str] = []
        x_topics_paused: list[str] = []
        config_synced = False

        all_topics = self.list_topics(active_only=False)
        active_topics = [t for t in all_topics if t.active]

        # 1) Synchronize managed `x_topic_focus_<id>` entries in WatchlistStore
        if watchlist_store is not None:
            from paperflow.pipeline.watchlist_evolver import WatchlistSource

            existing_x_topics = watchlist_store.list_sources(kind="x_topic")
            existing_by_id = {s.id: s for s in existing_x_topics}
            existing_focus_ids = {
                sid for sid in existing_by_id if sid.startswith(FOCUS_X_TOPIC_PREFIX)
            }

            desired_focus_ids: set[str] = set()
            for topic in active_topics:
                if not self._needs_managed_focus_x_topic(topic, existing_focus_ids):
                    continue
                query = self._build_focus_x_query(topic)
                if not query:
                    continue
                focus_id = f"{FOCUS_X_TOPIC_PREFIX}{_slugify(topic.id)}"
                desired_focus_ids.add(focus_id)
                url_seed = next(
                    (t for t in topic.x_query_terms if _is_ascii_search_term(t)),
                    topic.name,
                )
                search_url = f"https://x.com/search?q={quote_plus(url_seed)}"
                tag_topics = _dedup_strings([topic.name, "Robotics", *topic.aliases[:2]])[:5]
                desired_name = f"X Topic Focus: {topic.name}"

                existing = existing_by_id.get(focus_id)
                if existing is None:
                    new_src = WatchlistSource(
                        id=focus_id,
                        name=desired_name,
                        kind="x_topic",
                        url=search_url,
                        handle=query,
                        topics=tag_topics,
                        trust_score=0.86,
                        max_items=8,
                        status="active",
                        pinned=False,
                        discovered_from=f"interest_profile:{topic.source}",
                        notes=f"Auto-synced from Focus Direction `{topic.id}`.",
                    )
                    watchlist_store.upsert_source(new_src)
                    x_topics_created.append(focus_id)
                else:
                    changed = (
                        existing.handle != query
                        or existing.name != desired_name
                        or existing.status != "active"
                        or existing.topics != tag_topics
                    )
                    if changed:
                        updated_src = existing.model_copy(
                            update={
                                "name": desired_name,
                                "url": search_url,
                                "handle": query,
                                "topics": tag_topics,
                                "status": "active",
                                "notes": f"Auto-synced from Focus Direction `{topic.id}`.",
                            }
                        )
                        watchlist_store.upsert_source(updated_src)
                        x_topics_updated.append(focus_id)

            # Pause any managed x_topic_focus_* whose topic was deactivated or deleted
            for fid in sorted(existing_focus_ids - desired_focus_ids):
                src = existing_by_id[fid]
                if src.status != "paused":
                    paused_src = src.model_copy(
                        update={
                            "status": "paused",
                            "notes": f"Paused by InterestProfileStore sync (topic inactive/deleted).",
                        }
                    )
                    watchlist_store.upsert_source(paused_src)
                    x_topics_paused.append(fid)

        # 2) Synchronize `profile.research_interests` and `profile.anti_interests` in config.yaml
        if config_path is not None:
            cfg_file = Path(config_path)
            if cfg_file.exists():
                raw = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
                if not isinstance(raw, dict):
                    raw = {}
                profile_sec = raw.get("profile")
                if not isinstance(profile_sec, dict):
                    profile_sec = {}
                    raw["profile"] = profile_sec

                active_rules = self.list_anti_rules(active_only=True)
                profile_sec["research_interests"] = (
                    ", ".join(t.name for t in active_topics) + ".\n" + self.render_interests_prompt()
                    if active_topics
                    else self.render_interests_prompt()
                )
                profile_sec["anti_interests"] = (
                    "\n".join(
                        f"- {r.label}: {r.description}" if r.description else f"- {r.label}"
                        for r in active_rules
                    )
                    if active_rules
                    else self.render_anti_interests_prompt()
                )
                cfg_file.write_text(
                    yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                    encoding="utf-8",
                )
                config_synced = True

        return {
            "x_topics_created": x_topics_created,
            "x_topics_updated": x_topics_updated,
            "x_topics_paused": x_topics_paused,
            "arxiv_query_count": len(self.build_arxiv_extra_queries()),
            "config_synced": config_synced,
        }

    # ------------------------------------------------------------------
    # Weekly Topic Discovery Proposals
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_proposal(row: sqlite3.Row) -> TopicProposal:
        ev_raw = json.loads(row["evidence_json"] or "[]")
        evidence = [
            ProposalEvidence.model_validate(e) if isinstance(e, dict) else ProposalEvidence(title=str(e))
            for e in ev_raw
        ]
        return TopicProposal(
            id=row["id"],
            run_id=row["run_id"],
            topic_slug=row["topic_slug"],
            name=row["name"],
            proposal_type=row["proposal_type"],
            target_topic_id=row["target_topic_id"],
            summary_zh=row["summary_zh"],
            rationale_zh=row["rationale_zh"],
            description=row["description"],
            aliases=json.loads(row["aliases_json"] or "[]"),
            arxiv_terms=json.loads(row["arxiv_terms_json"] or "[]"),
            x_query_terms=json.loads(row["x_query_terms_json"] or "[]"),
            evidence=evidence,
            novelty_score=float(row["novelty_score"]),
            status=row["status"],
            created_at=row["created_at"],
            reviewed_at=row["reviewed_at"],
        )

    def save_proposals(self, proposals: list[TopicProposal]) -> list[TopicProposal]:
        """Persist candidate proposals while deduplicating identical pending slug+type pairs."""
        if not proposals:
            return []
        saved: list[TopicProposal] = []
        with self.connect() as conn:
            pending_keys = {
                (r["topic_slug"].lower(), r["proposal_type"])
                for r in conn.execute(
                    "SELECT topic_slug, proposal_type FROM topic_proposals WHERE status = 'pending'"
                ).fetchall()
            }
            for prop in proposals:
                clean_slug = _slugify(prop.topic_slug or prop.name)
                dedup_key = (clean_slug.lower(), prop.proposal_type)
                existing_id = conn.execute(
                    "SELECT id FROM topic_proposals WHERE id = ?", (prop.id,)
                ).fetchone()
                if existing_id is None and prop.status == "pending" and dedup_key in pending_keys:
                    continue

                norm = prop.model_copy(
                    update={
                        "topic_slug": clean_slug,
                        "aliases": _dedup_strings(prop.aliases),
                        "arxiv_terms": _dedup_strings(prop.arxiv_terms),
                        "x_query_terms": _dedup_strings(prop.x_query_terms),
                    }
                )
                conn.execute(
                    """
                    INSERT INTO topic_proposals (
                        id, run_id, topic_slug, name, proposal_type, target_topic_id,
                        summary_zh, rationale_zh, description, aliases_json,
                        arxiv_terms_json, x_query_terms_json, evidence_json,
                        novelty_score, status, created_at, reviewed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        run_id=excluded.run_id,
                        topic_slug=excluded.topic_slug,
                        name=excluded.name,
                        proposal_type=excluded.proposal_type,
                        target_topic_id=excluded.target_topic_id,
                        summary_zh=excluded.summary_zh,
                        rationale_zh=excluded.rationale_zh,
                        description=excluded.description,
                        aliases_json=excluded.aliases_json,
                        arxiv_terms_json=excluded.arxiv_terms_json,
                        x_query_terms_json=excluded.x_query_terms_json,
                        evidence_json=excluded.evidence_json,
                        novelty_score=excluded.novelty_score,
                        status=excluded.status,
                        reviewed_at=excluded.reviewed_at
                    """,
                    (
                        norm.id,
                        norm.run_id,
                        norm.topic_slug,
                        norm.name,
                        norm.proposal_type,
                        norm.target_topic_id,
                        norm.summary_zh,
                        norm.rationale_zh,
                        norm.description,
                        json.dumps(norm.aliases, ensure_ascii=False),
                        json.dumps(norm.arxiv_terms, ensure_ascii=False),
                        json.dumps(norm.x_query_terms, ensure_ascii=False),
                        json.dumps([e.model_dump() for e in norm.evidence], ensure_ascii=False),
                        float(norm.novelty_score),
                        norm.status,
                        norm.created_at,
                        norm.reviewed_at,
                    ),
                )
                if norm.status == "pending":
                    pending_keys.add(dedup_key)
                saved.append(norm)
        return saved

    def list_proposals(
        self, status: str | None = "pending", limit: int = 50
    ) -> list[TopicProposal]:
        with self.connect() as conn:
            if status and status != "all":
                rows = conn.execute(
                    """
                    SELECT * FROM topic_proposals
                    WHERE status = ?
                    ORDER BY created_at DESC, novelty_score DESC
                    LIMIT ?
                    """,
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM topic_proposals
                    ORDER BY created_at DESC, novelty_score DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [self._row_to_proposal(r) for r in rows]

    def get_proposal(self, proposal_id: str) -> TopicProposal | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM topic_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
            return self._row_to_proposal(row) if row else None

    def review_proposals(
        self,
        accept_ids: list[str],
        dismiss_ids: list[str],
        watchlist_store: Any = None,
        config_path: Path | None = None,
    ) -> dict[str, Any]:
        """Apply user accept/dismiss decisions to pending TopicProposals and sync scopes."""
        now = utc_now_iso()
        accepted: list[str] = []
        dismissed: list[str] = []

        accept_order = list(dict.fromkeys(str(i).strip() for i in accept_ids if str(i).strip()))
        accept_set = set(accept_order)
        dismiss_order = [
            i
            for i in dict.fromkeys(str(x).strip() for x in dismiss_ids if str(x).strip())
            if i not in accept_set
        ]

        for pid in accept_order:
            prop = self.get_proposal(pid)
            if prop is None:
                continue

            if prop.proposal_type == "new_topic":
                topic_id = _slugify(prop.topic_slug or prop.name)
                new_topic = FocusTopic(
                    id=topic_id,
                    name=prop.name,
                    description=prop.description or prop.summary_zh,
                    aliases=prop.aliases,
                    arxiv_terms=prop.arxiv_terms,
                    x_query_terms=prop.x_query_terms,
                    category="emerging",
                    active=True,
                    source="weekly_discovery",
                )
                self.upsert_topic(new_topic, bump_version=False)
            elif prop.proposal_type == "expand_aliases":
                target = self.get_topic(prop.target_topic_id) if prop.target_topic_id else None
                if target is not None:
                    merged = target.model_copy(
                        update={
                            "aliases": _dedup_strings(target.aliases + prop.aliases),
                            "arxiv_terms": _dedup_strings(target.arxiv_terms + prop.arxiv_terms),
                            "x_query_terms": _dedup_strings(target.x_query_terms + prop.x_query_terms),
                            "active": True,
                        }
                    )
                    self.upsert_topic(merged, bump_version=False)
                else:
                    fallback_id = _slugify(prop.target_topic_id or prop.topic_slug or prop.name)
                    fallback_topic = FocusTopic(
                        id=fallback_id,
                        name=prop.name,
                        description=prop.description or prop.summary_zh,
                        aliases=prop.aliases,
                        arxiv_terms=prop.arxiv_terms,
                        x_query_terms=prop.x_query_terms,
                        category="emerging",
                        active=True,
                        source="weekly_discovery",
                    )
                    self.upsert_topic(fallback_topic, bump_version=False)
            elif prop.proposal_type == "new_anti_rule":
                rule_id = _slugify(prop.topic_slug or prop.name)
                new_rule = AntiInterestRule(
                    id=rule_id,
                    label=prop.name,
                    description=prop.description or prop.summary_zh,
                    active=True,
                    source="weekly_discovery",
                )
                self.upsert_anti_rule(new_rule, bump_version=False)

            with self.connect() as conn:
                conn.execute(
                    "UPDATE topic_proposals SET status = 'accepted', reviewed_at = ? WHERE id = ?",
                    (now, pid),
                )
            accepted.append(pid)

        for pid in dismiss_order:
            prop = self.get_proposal(pid)
            if prop is None:
                continue
            with self.connect() as conn:
                conn.execute(
                    "UPDATE topic_proposals SET status = 'dismissed', reviewed_at = ? WHERE id = ?",
                    (now, pid),
                )
            dismissed.append(pid)

        if accepted:
            profile_version = self.bump_profile_version()
            scope_sync = self.sync_scopes(
                watchlist_store=watchlist_store,
                config_path=config_path,
            )
        else:
            profile_version = self.get_profile_version()
            scope_sync = {
                "x_topics_created": [],
                "x_topics_updated": [],
                "x_topics_paused": [],
                "arxiv_query_count": len(self.build_arxiv_extra_queries()),
                "config_synced": False,
            }

        pending_count = len(self.list_proposals(status="pending", limit=500))
        return {
            "accepted": accepted,
            "dismissed": dismissed,
            "profile_version": profile_version,
            "scope_sync": scope_sync,
            "pending_proposals_count": pending_count,
        }

    def list_recent_dismissed_slugs(self, days: int = 60) -> set[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT topic_slug FROM topic_proposals
                WHERE status = 'dismissed'
                  AND (
                      (reviewed_at != '' AND reviewed_at >= ?)
                      OR (reviewed_at = '' AND created_at >= ?)
                  )
                """,
                (cutoff, cutoff),
            ).fetchall()
            return {str(r["topic_slug"]).lower() for r in rows if r["topic_slug"]}

    # ------------------------------------------------------------------
    # Discovery Runs Audit Log
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> TopicDiscoveryRun:
        return TopicDiscoveryRun(
            run_id=row["run_id"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            status=row["status"],
            sources_scanned=int(row["sources_scanned"]),
            proposals_created=int(row["proposals_created"]),
            summary_zh=row["summary_zh"],
            llm_provider=row["llm_provider"],
            error=row["error"],
        )

    def save_discovery_run(self, run: TopicDiscoveryRun) -> TopicDiscoveryRun:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO topic_discovery_runs (
                    run_id, started_at, finished_at, status,
                    sources_scanned, proposals_created, summary_zh, llm_provider, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    finished_at=excluded.finished_at,
                    status=excluded.status,
                    sources_scanned=excluded.sources_scanned,
                    proposals_created=excluded.proposals_created,
                    summary_zh=excluded.summary_zh,
                    llm_provider=excluded.llm_provider,
                    error=excluded.error
                """,
                (
                    run.run_id,
                    run.started_at,
                    run.finished_at,
                    run.status,
                    int(run.sources_scanned),
                    int(run.proposals_created),
                    run.summary_zh,
                    run.llm_provider,
                    run.error,
                ),
            )
        return run

    def get_latest_discovery_run(self) -> TopicDiscoveryRun | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM topic_discovery_runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            return self._row_to_run(row) if row else None

    def list_discovery_runs(self, limit: int = 20) -> list[TopicDiscoveryRun]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM topic_discovery_runs ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    # ------------------------------------------------------------------
    # Screened Rejections Cache & Rescue
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_rejection(row: sqlite3.Row) -> ScreenedRejection:
        return ScreenedRejection(
            item_id=row["item_id"],
            canonical_url=row["canonical_url"],
            source_type=row["source_type"],
            source_name=row["source_name"],
            title=row["title"],
            reason=row["reason"],
            matched_anti_rule=row["matched_anti_rule"],
            relevance_confidence=float(row["relevance_confidence"]),
            profile_version=int(row["profile_version"]),
            rejected_at=row["rejected_at"],
        )

    def record_rejections(self, rejections: list[ScreenedRejection]) -> int:
        if not rejections:
            return 0
        count = 0
        with self.connect() as conn:
            for rej in rejections:
                conn.execute(
                    """
                    INSERT INTO screened_rejections (
                        item_id, canonical_url, source_type, source_name, title,
                        reason, matched_anti_rule, relevance_confidence,
                        profile_version, rejected_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(item_id) DO UPDATE SET
                        canonical_url=excluded.canonical_url,
                        source_type=excluded.source_type,
                        source_name=excluded.source_name,
                        title=excluded.title,
                        reason=excluded.reason,
                        matched_anti_rule=excluded.matched_anti_rule,
                        relevance_confidence=excluded.relevance_confidence,
                        profile_version=excluded.profile_version,
                        rejected_at=excluded.rejected_at
                    """,
                    (
                        rej.item_id,
                        rej.canonical_url,
                        rej.source_type,
                        rej.source_name,
                        rej.title,
                        rej.reason,
                        rej.matched_anti_rule,
                        float(rej.relevance_confidence),
                        int(rej.profile_version),
                        rej.rejected_at,
                    ),
                )
                count += 1
        return count

    def get_rejection(
        self,
        item_id: str,
        canonical_url: str = "",
        *,
        profile_version: int | None = None,
    ) -> ScreenedRejection | None:
        clauses: list[str] = []
        params: list[Any] = []
        if canonical_url:
            clauses.append("(item_id = ? OR (canonical_url != '' AND canonical_url = ?))")
            params.extend([item_id, canonical_url])
        else:
            clauses.append("item_id = ?")
            params.append(item_id)
        if profile_version is not None:
            clauses.append("profile_version >= ?")
            params.append(int(profile_version))
        sql = f"SELECT * FROM screened_rejections WHERE {' AND '.join(clauses)} ORDER BY rejected_at DESC LIMIT 1"
        with self.connect() as conn:
            row = conn.execute(sql, params).fetchone()
            return self._row_to_rejection(row) if row else None

    def is_rejected(
        self,
        item_id: str,
        canonical_url: str = "",
        *,
        profile_version: int | None = None,
    ) -> bool:
        return (
            self.get_rejection(
                item_id,
                canonical_url,
                profile_version=profile_version,
            )
            is not None
        )

    def list_rejections(
        self, limit: int = 60, source_type: str | None = None
    ) -> list[ScreenedRejection]:
        with self.connect() as conn:
            if source_type:
                rows = conn.execute(
                    """
                    SELECT * FROM screened_rejections
                    WHERE source_type = ?
                    ORDER BY rejected_at DESC
                    LIMIT ?
                    """,
                    (source_type, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM screened_rejections
                    ORDER BY rejected_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [self._row_to_rejection(r) for r in rows]

    def delete_rejection(self, item_id: str) -> ScreenedRejection | None:
        """Remove a rejection record (e.g., when user clicks Rescue) and return it."""
        existing = self.get_rejection(item_id)
        if existing is None:
            return None
        with self.connect() as conn:
            conn.execute("DELETE FROM screened_rejections WHERE item_id = ?", (item_id,))
        return existing

    # ------------------------------------------------------------------
    # Health Summary
    # ------------------------------------------------------------------

    def health_summary(self) -> dict[str, Any]:
        active_topics = self.list_topics(active_only=True)
        pending_props = self.list_proposals(status="pending", limit=200)
        latest_run = self.get_latest_discovery_run()
        return {
            "profile_version": self.get_profile_version(),
            "active_topics_count": len(active_topics),
            "pending_proposals_count": len(pending_props),
            "latest_run_id": latest_run.run_id if latest_run else "",
            "latest_run_at": (latest_run.finished_at or latest_run.started_at) if latest_run else "",
            "top_pending_names": [p.name for p in pending_props[:5]],
        }
