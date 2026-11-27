"""Self-Evolving Watchlist Engine for PaperFlow.

Covers:
1. Persistent Watchlist storage in SQLite (`watchlist_sources` + `watchlist_evolution_log`)
   with lossless YAML seed import/export (`WATCHLIST_SEED.yaml`).
2. Sanctioned pluggable X/Social ingestion (`XSocialAdapter`):
   - Official X API v2 Pay-Per-Use (`X_BEARER_TOKEN`) with <=512-char query batching & read budget cap
   - Optional user self-hosted RSSHub (`RSSHUB_BASE_URL`)
   - Official GitHub Releases Atom feeds (`github.com/<owner>/<repo>/releases.atom`)
3. Mandatory HTTP / Feed Health Checker (`SourceHealthChecker`) with `<link rel="alternate">`
   RSS auto-discovery and respectful failure handling (never bypasses CAPTCHAs or anti-bot walls).
4. Corpus Candidate Miner (`CorpusSourceMiner`) mining high-scoring ingested papers & blogs
   for newly cited lab/blog URLs, GitHub orgs/repos, X handles, and rising authors.
5. Periodic Self-Evolving Agent (`WatchlistEvolver`) using the active AI model (via PaperFlow's
   `LLMClient` or standalone `google-genai` SDK, with deterministic heuristic fallback) to evaluate
   mined candidates, discover frontier sources, health-verify before auto-promotion, auto-pause/prune
   dead or low-signal sources, and record an auditable diff in `watchlist_evolution_log`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterator, Literal, Protocol
from urllib.parse import quote, urljoin, urlparse

import feedparser
import httpx
import yaml
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Optional integration with PaperFlow models/helpers (falls back cleanly when standalone)
# ---------------------------------------------------------------------------
try:
    from paperflow.adapters.base import (
        BROWSER_HEADERS,
        extract_arxiv_ids,
        extract_github_urls,
        extract_pdf_urls,
        html_to_markdown,
    )
    from paperflow.models import RawResearchItem
except ImportError:
    BROWSER_HEADERS = {
        "User-Agent": (
            "PaperFlowWatchlist/1.0 (+https://localhost/paperflow; sanctioned RSS/API client)"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    _ARXIV_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arXiv:)\s*(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
    _GH_RE = re.compile(r"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
    _PDF_RE = re.compile(r"https?://[^\s\"'<>]+\.pdf(?:\?[^\s\"'<>]+)?", re.I)

    def extract_arxiv_ids(text: str) -> list[str]:
        return list(dict.fromkeys(m.group(1) for m in _ARXIV_RE.finditer(text)))

    def extract_github_urls(text: str) -> list[str]:
        return list(dict.fromkeys(u.rstrip(".,);]") for u in _GH_RE.findall(text)))

    def extract_pdf_urls(text: str) -> list[str]:
        return list(dict.fromkeys(_PDF_RE.findall(text)))

    def html_to_markdown(html: str) -> str:
        return " ".join(BeautifulSoup(html, "html.parser").get_text(" ").split())

    class RawResearchItem(BaseModel):  # type: ignore[no-redef]
        id: str
        source_type: str
        source_name: str
        title: str
        authors: list[str] = Field(default_factory=list)
        abstract: str = ""
        raw_content: str = ""
        published_at: str = ""
        canonical_url: str
        arxiv_id: str | None = None
        pdf_url: str | None = None
        related_pdf_url: str | None = None
        github_urls: list[str] = Field(default_factory=list)
        categories: list[str] = Field(default_factory=list)
        upvotes: int = 0
        extra: dict[str, Any] = Field(default_factory=dict)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_source_type(preferred: str) -> str:
    """Return `preferred` if accepted by PaperFlow's RawResearchItem.source_type, else 'blog'."""
    field_info = RawResearchItem.model_fields.get("source_type")
    if field_info is None:
        return preferred
    ann = field_info.annotation
    args = getattr(ann, "__args__", ())
    if not args or preferred in args:
        return preferred
    return "tech_report" if "tech_report" in args else "blog"


def _slugify(text: str, prefix: str = "") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:48]
    return f"{prefix}{slug}" if prefix else slug


def _make_social_item_id(source_id: str, canonical_url: str) -> str:
    digest = hashlib.sha1(canonical_url.strip().encode("utf-8")).hexdigest()[:12]
    return f"social_{source_id}_{digest}"


def _extract_json_block(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _parse_date(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        from paperflow.dates import parse_and_normalize_date

        return parse_and_normalize_date(raw)
    except Exception:
        try:
            return parsedate_to_datetime(raw).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            return ""


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

SourceKind = Literal[
    "rss",
    "web_index",
    "x_account",
    "x_topic",
    "github_org",
    "newsletter",
    "bluesky_account",  # legacy (disabled; retained for older SQLite DB compatibility)
    "bluesky_topic",    # legacy (disabled; retained for older SQLite DB compatibility)
]
SourceStatus = Literal["active", "candidate", "paused", "pruned"]
EvolutionAction = Literal[
    "seeded",
    "mined_candidate",
    "discovered_candidate",
    "promoted",
    "paused",
    "pruned",
    "reactivated",
    "upgraded_to_rss",
    "health_failed",
    "metrics_updated",
]


class WatchlistSource(BaseModel):
    """Persistent row in `watchlist_sources`."""

    id: str
    name: str
    kind: SourceKind
    url: str
    handle: str = ""
    fallback_urls: list[str] = Field(default_factory=list)
    link_pattern: str | None = None
    topics: list[str] = Field(default_factory=list)

    trust_score: float = Field(default=0.75, ge=0.0, le=1.0)
    signal_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    items_fetched: int = 0
    high_signal_items: int = 0
    max_items: int = 10

    last_fetched_at: str = ""
    last_health_checked_at: str = ""
    last_error: str = ""
    consecutive_failures: int = 0

    status: SourceStatus = "active"
    pinned: bool = False
    discovered_from: str = "seed"
    notes: str = ""

    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class EvolutionEvent(BaseModel):
    """Audit trail entry in `watchlist_evolution_log`."""

    id: int | None = None
    run_id: str
    timestamp: str = Field(default_factory=utc_now_iso)
    action: EvolutionAction
    source_id: str
    source_name: str
    previous_status: str = ""
    new_status: str = ""
    reason: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)


class HealthCheckResult(BaseModel):
    source_id: str
    ok: bool
    http_status: int | None = None
    final_url: str = ""
    detected_kind: str = ""
    feed_entries: int = 0
    discovered_rss_url: str | None = None
    skipped_unconfigured: bool = False
    error: str = ""
    latency_ms: int = 0


class EvolutionPolicy(BaseModel):
    high_score_threshold: float = 7.5
    promote_confidence_threshold: float = 0.78
    max_new_discoveries_per_run: int = 5
    max_promotions_per_run: int = 5
    pause_failure_threshold: int = 3
    prune_failure_threshold: int = 7
    min_items_for_signal_eval: int = 15
    low_signal_pause_threshold: float = 0.08
    low_signal_prune_threshold: float = 0.04
    min_items_for_prune: int = 25
    lookback_days: int = 60
    max_audit_checks_per_run: int = 20
    health_check_timeout_sec: float = 7.0
    health_check_concurrency: int = 10
    target_topics: list[str] = Field(
        default_factory=lambda: [
            "Robotics",
            "VLA",
            "WAM",
            "Agentic Manipulation",
            "Robotics Hand",
            "RSI",
            "Simulation",
            "Real2Sim",
            "Sim2Real",
            "RL",
            "Ego data",
            "Dexterous",
            "Humanoid",
            "World Models",
            "Frontier AI",
        ]
    )


class SocialBackendConfig(BaseModel):
    x_bearer_token: str = Field(default_factory=lambda: os.getenv("X_BEARER_TOKEN", "").strip())
    rsshub_base_url: str = Field(default_factory=lambda: os.getenv("RSSHUB_BASE_URL", "").strip().rstrip("/"))
    bluesky_enabled: bool = False
    bluesky_appview_url: str = "https://public.api.bsky.app"
    x_max_post_reads_per_run: int = 120
    x_exclude_retweets: bool = True
    x_exclude_replies: bool = True
    rsshub_delay_sec: float = 1.2
    rsshub_max_accounts_per_run: int = 16
    rsshub_max_topics_per_run: int = 4


class MinedCandidate(BaseModel):
    id: str
    name: str
    kind: SourceKind
    url: str
    handle: str = ""
    link_pattern: str | None = None
    topics: list[str] = Field(default_factory=list)
    discovered_from: str
    mention_count: int = 1
    supporting_item_ids: list[str] = Field(default_factory=list)
    notes: str = ""


class CandidateEvalDecision(BaseModel):
    source_id: str
    decision: Literal["approve", "watch", "reject"]
    confidence: float = Field(ge=0.0, le=1.0)
    topics: list[str] = Field(default_factory=list)
    rationale: str = ""


class DiscoveryProposal(BaseModel):
    id: str
    name: str
    kind: SourceKind
    url: str
    handle: str = ""
    link_pattern: str | None = None
    topics: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)
    rationale: str = ""


class EvolutionReport(BaseModel):
    run_id: str
    timestamp: str = Field(default_factory=utc_now_iso)
    dry_run: bool = False
    llm_provider: str = "heuristic"
    metrics_refreshed: int = 0
    mined_candidates: list[str] = Field(default_factory=list)
    llm_discovered: list[str] = Field(default_factory=list)
    promoted: list[str] = Field(default_factory=list)
    upgraded_to_rss: list[str] = Field(default_factory=list)
    paused: list[str] = Field(default_factory=list)
    pruned: list[str] = Field(default_factory=list)
    health_failed: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    events: list[EvolutionEvent] = Field(default_factory=list)


class SupportsGenerateText(Protocol):
    """Duck-typed protocol compatible with `paperflow.llm.client.LLMClient`."""

    provider: str

    def generate_text(
        self,
        prompt: str,
        *,
        tier: str = "tier2",
        system_instruction: str | None = None,
        pdf_bytes: bytes | None = None,
        response_mime_type: str | None = None,
    ) -> str: ...


# ---------------------------------------------------------------------------
# SQLite Store (`watchlist_sources` + `watchlist_evolution_log`)
# ---------------------------------------------------------------------------

WATCHLIST_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS watchlist_sources (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    url TEXT NOT NULL,
    handle TEXT NOT NULL DEFAULT '',
    fallback_urls_json TEXT NOT NULL DEFAULT '[]',
    link_pattern TEXT,
    topics_json TEXT NOT NULL DEFAULT '[]',

    trust_score REAL NOT NULL DEFAULT 0.75,
    signal_rate REAL NOT NULL DEFAULT 0.0,
    items_fetched INTEGER NOT NULL DEFAULT 0,
    high_signal_items INTEGER NOT NULL DEFAULT 0,
    max_items INTEGER NOT NULL DEFAULT 10,

    last_fetched_at TEXT NOT NULL DEFAULT '',
    last_health_checked_at TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    consecutive_failures INTEGER NOT NULL DEFAULT 0,

    status TEXT NOT NULL DEFAULT 'active',
    pinned INTEGER NOT NULL DEFAULT 0,
    discovered_from TEXT NOT NULL DEFAULT 'seed',
    notes TEXT NOT NULL DEFAULT '',

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_wl_status ON watchlist_sources(status);
CREATE INDEX IF NOT EXISTS idx_wl_kind ON watchlist_sources(kind);
CREATE INDEX IF NOT EXISTS idx_wl_signal ON watchlist_sources(signal_rate DESC, trust_score DESC);

CREATE TABLE IF NOT EXISTS watchlist_evolution_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    action TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    previous_status TEXT NOT NULL DEFAULT '',
    new_status TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_wl_log_ts ON watchlist_evolution_log(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_wl_log_run ON watchlist_evolution_log(run_id);
CREATE INDEX IF NOT EXISTS idx_wl_log_src ON watchlist_evolution_log(source_id);
"""


class WatchlistStore:
    """SQLite persistence layer sharing `paperflow.db` (or any standalone SQLite DB)."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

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
            conn.executescript(WATCHLIST_SCHEMA_SQL)

    @staticmethod
    def _row_to_source(row: sqlite3.Row) -> WatchlistSource:
        return WatchlistSource(
            id=row["id"],
            name=row["name"],
            kind=row["kind"],
            url=row["url"],
            handle=row["handle"],
            fallback_urls=json.loads(row["fallback_urls_json"] or "[]"),
            link_pattern=row["link_pattern"],
            topics=json.loads(row["topics_json"] or "[]"),
            trust_score=float(row["trust_score"]),
            signal_rate=float(row["signal_rate"]),
            items_fetched=int(row["items_fetched"]),
            high_signal_items=int(row["high_signal_items"]),
            max_items=int(row["max_items"]),
            last_fetched_at=row["last_fetched_at"],
            last_health_checked_at=row["last_health_checked_at"],
            last_error=row["last_error"],
            consecutive_failures=int(row["consecutive_failures"]),
            status=row["status"],
            pinned=bool(row["pinned"]),
            discovered_from=row["discovered_from"],
            notes=row["notes"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def upsert_source(self, source: WatchlistSource) -> WatchlistSource:
        source.updated_at = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO watchlist_sources (
                    id, name, kind, url, handle, fallback_urls_json, link_pattern, topics_json,
                    trust_score, signal_rate, items_fetched, high_signal_items, max_items,
                    last_fetched_at, last_health_checked_at, last_error, consecutive_failures,
                    status, pinned, discovered_from, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    kind=excluded.kind,
                    url=excluded.url,
                    handle=excluded.handle,
                    fallback_urls_json=excluded.fallback_urls_json,
                    link_pattern=excluded.link_pattern,
                    topics_json=excluded.topics_json,
                    trust_score=excluded.trust_score,
                    signal_rate=excluded.signal_rate,
                    items_fetched=excluded.items_fetched,
                    high_signal_items=excluded.high_signal_items,
                    max_items=excluded.max_items,
                    last_fetched_at=excluded.last_fetched_at,
                    last_health_checked_at=excluded.last_health_checked_at,
                    last_error=excluded.last_error,
                    consecutive_failures=excluded.consecutive_failures,
                    status=excluded.status,
                    pinned=excluded.pinned,
                    discovered_from=excluded.discovered_from,
                    notes=excluded.notes,
                    updated_at=excluded.updated_at
                """,
                (
                    source.id,
                    source.name,
                    source.kind,
                    source.url,
                    source.handle,
                    json.dumps(source.fallback_urls, ensure_ascii=False),
                    source.link_pattern,
                    json.dumps(source.topics, ensure_ascii=False),
                    source.trust_score,
                    source.signal_rate,
                    source.items_fetched,
                    source.high_signal_items,
                    source.max_items,
                    source.last_fetched_at,
                    source.last_health_checked_at,
                    source.last_error,
                    source.consecutive_failures,
                    source.status,
                    int(source.pinned),
                    source.discovered_from,
                    source.notes,
                    source.created_at,
                    source.updated_at,
                ),
            )
        return source

    def get_source(self, source_id: str) -> WatchlistSource | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM watchlist_sources WHERE id = ?", (source_id,)).fetchone()
            return self._row_to_source(row) if row else None

    def find_by_url_or_handle(self, url: str = "", handle: str = "") -> WatchlistSource | None:
        norm_url = url.strip().rstrip("/").lower()
        norm_handle = handle.strip().lstrip("@").lower()
        for src in self.list_sources():
            if norm_url and src.url.strip().rstrip("/").lower() == norm_url:
                return src
            if norm_handle and src.handle.strip().lstrip("@").lower() == norm_handle:
                return src
        return None

    def list_sources(
        self,
        *,
        status: SourceStatus | None = None,
        kind: SourceKind | None = None,
        topic: str | None = None,
    ) -> list[WatchlistSource]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if topic:
            clauses.append("LOWER(topics_json) LIKE ?")
            params.append(f'%"{topic.lower()}"%')
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM watchlist_sources {where} ORDER BY pinned DESC, trust_score DESC, signal_rate DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_source(r) for r in rows]

    def seed_from_yaml(self, yaml_path: Path, *, overwrite: bool = False) -> tuple[int, int]:
        """Idempotently load sources from WATCHLIST_SEED.yaml. Returns (inserted, skipped)."""
        raw = yaml.safe_load(Path(yaml_path).read_text(encoding="utf-8")) or {}
        entries = raw.get("sources", [])
        inserted = 0
        skipped = 0
        run_id = f"seed_{uuid.uuid4().hex[:8]}"

        for entry in entries:
            src = WatchlistSource.model_validate(
                {
                    **entry,
                    "discovered_from": entry.get("discovered_from", "seed"),
                    "status": entry.get("status", "active"),
                }
            )
            existing = self.get_source(src.id)
            if existing and not overwrite:
                skipped += 1
                continue
            self.upsert_source(src)
            self.log_event(
                EvolutionEvent(
                    run_id=run_id,
                    action="seeded",
                    source_id=src.id,
                    source_name=src.name,
                    previous_status=existing.status if existing else "",
                    new_status=src.status,
                    reason=f"Seeded from {Path(yaml_path).name}",
                    evidence={"kind": src.kind, "url": src.url},
                )
            )
            inserted += 1
        return inserted, skipped

    def export_to_yaml(self, yaml_path: Path, *, include_pruned: bool = False) -> Path:
        sources = self.list_sources()
        if not include_pruned:
            sources = [s for s in sources if s.status != "pruned"]
        payload = {
            "version": "1.0",
            "exported_at": utc_now_iso(),
            "sources": [s.model_dump() for s in sources],
        }
        Path(yaml_path).write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return Path(yaml_path)

    def record_fetch_outcome(
        self,
        source_id: str,
        *,
        ok: bool,
        error: str = "",
        fetched_count: int = 0,
    ) -> WatchlistSource | None:
        src = self.get_source(source_id)
        if not src:
            return None
        now = utc_now_iso()
        if ok:
            src.last_fetched_at = now
            src.consecutive_failures = 0
            src.last_error = ""
            if fetched_count > 0:
                src.items_fetched += fetched_count
        else:
            src.consecutive_failures += 1
            src.last_error = error[:400]
        return self.upsert_source(src)

    def recompute_signal_metrics(
        self,
        *,
        high_score_threshold: float = 7.5,
        lookback_days: int = 60,
    ) -> int:
        """Recompute empirical `signal_rate` & Bayesian `trust_score` from PaperFlow's `items` table."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).isoformat()
        updated = 0
        with self.connect() as conn:
            # Verify PaperFlow's `items` table exists in this SQLite DB
            has_items = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'"
            ).fetchone()
            if not has_items:
                return 0

            rows = conn.execute(
                """
                SELECT
                    source_name,
                    COUNT(*) AS total_cnt,
                    SUM(
                        CASE
                            WHEN relevance_score >= ?
                              OR read_status = 'starred'
                              OR tier2_status = 'done'
                              OR COALESCE(user_rating, 0) >= 4
                            THEN 1 ELSE 0
                        END
                    ) AS high_cnt,
                    SUM(CASE WHEN read_status = 'dismissed' THEN 1 ELSE 0 END) AS dismissed_cnt
                FROM items
                WHERE created_at >= ?
                GROUP BY source_name
                """,
                (high_score_threshold, cutoff),
            ).fetchall()

        stats_by_src = {r["source_name"]: dict(r) for r in rows}
        for src in self.list_sources():
            # Match direct source_name or prefixed social/blog ids
            st = stats_by_src.get(src.id)
            if not st:
                continue
            total = int(st["total_cnt"] or 0)
            high = int(st["high_cnt"] or 0)
            dismissed = int(st["dismissed_cnt"] or 0)
            effective_high = max(0, high - int(0.5 * dismissed))
            # Smoothed signal rate: raw ratio when >=5 items, Beta(1, 3) prior smoothing when sparse
            raw_rate = effective_high / max(total, 1)
            smoothed_rate = (effective_high + 1.0) / (total + 4.0) if total < 5 else raw_rate

            # Bayesian trust update: blend prior trust with empirical signal (bounded [0.15, 0.99])
            weight = min(0.65, total / 30.0)
            new_trust = round(min(0.99, max(0.15, (1.0 - weight) * src.trust_score + weight * min(1.0, smoothed_rate * 1.4))), 3)

            src.items_fetched = total
            src.high_signal_items = effective_high
            src.signal_rate = round(raw_rate, 4)
            src.trust_score = new_trust
            self.upsert_source(src)
            updated += 1
        return updated

    def log_event(self, event: EvolutionEvent) -> EvolutionEvent:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO watchlist_evolution_log (
                    run_id, timestamp, action, source_id, source_name,
                    previous_status, new_status, reason, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.run_id,
                    event.timestamp,
                    event.action,
                    event.source_id,
                    event.source_name,
                    event.previous_status,
                    event.new_status,
                    event.reason,
                    json.dumps(event.evidence, ensure_ascii=False),
                ),
            )
            event.id = int(cur.lastrowid or 0)
        return event

    def list_evolution_log(self, *, limit: int = 100, run_id: str | None = None) -> list[EvolutionEvent]:
        with self.connect() as conn:
            if run_id:
                rows = conn.execute(
                    "SELECT * FROM watchlist_evolution_log WHERE run_id = ? ORDER BY id DESC LIMIT ?",
                    (run_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM watchlist_evolution_log ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                EvolutionEvent(
                    id=r["id"],
                    run_id=r["run_id"],
                    timestamp=r["timestamp"],
                    action=r["action"],
                    source_id=r["source_id"],
                    source_name=r["source_name"],
                    previous_status=r["previous_status"],
                    new_status=r["new_status"],
                    reason=r["reason"],
                    evidence=json.loads(r["evidence_json"] or "{}"),
                )
                for r in rows
            ]

    def active_blog_feeds_as_dicts(self) -> list[dict[str, Any]]:
        """Return active RSS/newsletter/web_index/github_org sources shaped for PaperFlow's `BlogsAdapter`."""
        feeds: list[dict[str, Any]] = []
        for src in self.list_sources(status="active"):
            if src.kind in ("rss", "newsletter", "github_org"):
                feeds.append(
                    {
                        "id": src.id,
                        "name": src.name,
                        "kind": "rss",
                        "url": src.url,
                        "fallback_urls": src.fallback_urls,
                        "link_pattern": src.link_pattern,
                        "max_items": src.max_items,
                    }
                )
            elif src.kind == "web_index":
                feeds.append(
                    {
                        "id": src.id,
                        "name": src.name,
                        "kind": "web_index",
                        "url": src.url,
                        "fallback_urls": src.fallback_urls,
                        "link_pattern": src.link_pattern or "/blog/",
                        "max_items": src.max_items,
                    }
                )
        return feeds


# ---------------------------------------------------------------------------
# Pluggable Sanctioned X & Social Adapter
# ---------------------------------------------------------------------------

class XApiV2Backend:
    """Official X API v2 Pay-Per-Use client with <=512-char query batching & read budget cap."""

    API_BASE = "https://api.x.com/2"

    def __init__(self, cfg: SocialBackendConfig) -> None:
        self.cfg = cfg

    @property
    def configured(self) -> bool:
        return bool(self.cfg.x_bearer_token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.cfg.x_bearer_token}",
            "User-Agent": "PaperFlowWatchlist/1.0",
        }

    @staticmethod
    def batch_account_queries(
        handles: list[str],
        *,
        exclude_retweets: bool = True,
        exclude_replies: bool = True,
        max_query_len: int = 500,
    ) -> list[tuple[list[str], str]]:
        """Pack multiple `from:handle` clauses into <=512-char official X API v2 search queries."""
        suffix_parts: list[str] = []
        if exclude_retweets:
            suffix_parts.append("-is:retweet")
        if exclude_replies:
            suffix_parts.append("-is:reply")
        suffix = (" " + " ".join(suffix_parts)) if suffix_parts else ""

        batches: list[tuple[list[str], str]] = []
        cur_handles: list[str] = []
        for raw_h in handles:
            h = raw_h.strip().lstrip("@")
            if not h:
                continue
            cand_handles = cur_handles + [h]
            core = "(" + " OR ".join(f"from:{x}" for x in cand_handles) + ")"
            if len(core) + len(suffix) <= max_query_len:
                cur_handles = cand_handles
            else:
                if cur_handles:
                    prev_core = "(" + " OR ".join(f"from:{x}" for x in cur_handles) + ")"
                    batches.append((cur_handles, prev_core + suffix))
                cur_handles = [h]
        if cur_handles:
            core = "(" + " OR ".join(f"from:{x}" for x in cur_handles) + ")"
            batches.append((cur_handles, core + suffix))
        return batches

    def fetch(
        self,
        client: httpx.Client,
        account_sources: list[WatchlistSource],
        topic_sources: list[WatchlistSource],
    ) -> tuple[list[RawResearchItem], list[str]]:
        if not self.configured:
            return [], []

        items: list[RawResearchItem] = []
        warnings: list[str] = []
        remaining_budget = max(10, self.cfg.x_max_post_reads_per_run)

        by_handle = {s.handle.strip().lstrip("@").lower(): s for s in account_sources if s.handle}
        batches = self.batch_account_queries(
            list(by_handle.keys()),
            exclude_retweets=self.cfg.x_exclude_retweets,
            exclude_replies=self.cfg.x_exclude_replies,
        )

        # 1) Batched account timeline fetch via official /2/tweets/search/recent
        for batch_handles, query in batches:
            if remaining_budget < 10:
                warnings.append("X API v2 per-run post read budget reached; stopping further X calls.")
                break
            max_res = min(max(10, len(batch_handles) * 3), min(100, remaining_budget))
            fetched, warns = self._search_recent(client, query, max_results=max_res, by_handle=by_handle)
            remaining_budget -= len(fetched)
            items.extend(fetched)
            warnings.extend(warns)

        # 2) Topic queries
        for src in topic_sources:
            if remaining_budget < 10:
                break
            q = src.handle.strip()
            if not q:
                continue
            max_res = min(max(10, src.max_items), min(100, remaining_budget))
            fetched, warns = self._search_recent(
                client, q, max_results=max_res, default_source=src
            )
            remaining_budget -= len(fetched)
            items.extend(fetched)
            warnings.extend(warns)

        return items, warnings

    def _search_recent(
        self,
        client: httpx.Client,
        query: str,
        *,
        max_results: int = 20,
        by_handle: dict[str, WatchlistSource] | None = None,
        default_source: WatchlistSource | None = None,
    ) -> tuple[list[RawResearchItem], list[str]]:
        params = {
            "query": query,
            "max_results": max(10, min(100, max_results)),
            "tweet.fields": "created_at,author_id,public_metrics,entities,lang",
            "expansions": "author_id",
            "user.fields": "username,name",
        }
        try:
            resp = client.get(f"{self.API_BASE}/tweets/search/recent", params=params, headers=self._headers())
            if resp.status_code in (401, 402, 403, 429):
                return [], [f"X API v2 HTTP {resp.status_code}: {resp.text[:200]}"]
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            return [], [f"X API v2 query error: {exc}"]

        users = {
            u["id"]: u
            for u in payload.get("includes", {}).get("users", [])
            if isinstance(u, dict) and "id" in u
        }
        out: list[RawResearchItem] = []
        stype = _safe_source_type("social")

        for tw in payload.get("data", []):
            tid = str(tw.get("id", ""))
            text = (tw.get("text") or "").strip()
            if not tid or not text:
                continue
            user = users.get(tw.get("author_id"), {})
            username = user.get("username", "unknown")
            display_name = user.get("name", username)

            # Expand t.co URLs using official tweet entities
            expanded_urls: list[str] = []
            for uent in tw.get("entities", {}).get("urls", []):
                exp = uent.get("expanded_url") or uent.get("unwound_url") or ""
                if exp:
                    expanded_urls.append(exp)
            full_text = text + ("\n\nLinks:\n" + "\n".join(expanded_urls) if expanded_urls else "")

            matched_src = (by_handle or {}).get(username.lower()) or default_source
            src_id = matched_src.id if matched_src else f"x_{username.lower()}"
            topics = list(matched_src.topics) if matched_src else ["X"]

            metrics = tw.get("public_metrics") or {}
            engagement = int(metrics.get("like_count", 0)) + 2 * int(metrics.get("retweet_count", 0))
            arxiv_ids = extract_arxiv_ids(full_text)
            pdf_urls = extract_pdf_urls(full_text)
            github_urls = extract_github_urls(full_text)
            canonical_url = f"https://x.com/{username}/status/{tid}"
            headline = text.splitlines()[0][:140]

            out.append(
                RawResearchItem(
                    id=_make_social_item_id(src_id, canonical_url),
                    source_type=stype,
                    source_name=src_id,
                    title=f"@{username}: {headline}",
                    authors=[f"{display_name} (@{username})"],
                    abstract=text[:1500],
                    raw_content=full_text,
                    published_at=_parse_date(tw.get("created_at")),
                    canonical_url=canonical_url,
                    arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                    related_pdf_url=pdf_urls[0] if pdf_urls else (f"https://arxiv.org/pdf/{arxiv_ids[0]}.pdf" if arxiv_ids else None),
                    github_urls=github_urls,
                    categories=topics[:6],
                    upvotes=engagement,
                    extra={"platform": "x", "backend": "x_api_v2", "metrics": metrics},
                )
            )
        return out, []


class RSSHubBackend:
    """Optional user self-hosted RSSHub backend (`RSSHUB_BASE_URL`, e.g., http://127.0.0.1:1200)."""

    def __init__(self, cfg: SocialBackendConfig) -> None:
        self.cfg = cfg

    @property
    def configured(self) -> bool:
        return bool(self.cfg.rsshub_base_url)

    @staticmethod
    def _is_missing_twitter_config(status_code: int, body: str) -> bool:
        low = (body or "").lower()
        return status_code in (503, 401, 403) and any(
            tok in low
            for tok in (
                "lack of relevant config",
                "twitter_auth_token",
                "twitter_username",
                "auth_token",
                "confignotfounderror",
            )
        )

    def fetch(
        self,
        client: httpx.Client,
        account_sources: list[WatchlistSource],
        topic_sources: list[WatchlistSource],
    ) -> tuple[list[RawResearchItem], list[str]]:
        if not self.configured:
            return [], []
        items: list[RawResearchItem] = []
        warnings: list[str] = []
        stype = _safe_source_type("social")

        # Rotate across runs so a single X auth_token is never burst-flooded:
        # oldest fetched first, breaking ties with pinned & higher trust_score.
        ordered_accounts = sorted(
            account_sources,
            key=lambda s: (s.last_fetched_at or "", 0 if s.pinned else 1, -s.trust_score),
        )[: max(1, self.cfg.rsshub_max_accounts_per_run)]
        ordered_topics = sorted(
            topic_sources,
            key=lambda s: (s.last_fetched_at or "", 0 if s.pinned else 1, -s.trust_score),
        )[: max(1, self.cfg.rsshub_max_topics_per_run)]

        targets: list[tuple[WatchlistSource, str]] = []
        for s in ordered_accounts:
            h = s.handle.strip().lstrip("@")
            if h:
                targets.append((s, f"{self.cfg.rsshub_base_url}/twitter/user/{quote(h)}"))
        for s in ordered_topics:
            q = s.handle.strip()
            if q:
                targets.append((s, f"{self.cfg.rsshub_base_url}/twitter/keyword/{quote(q)}"))

        consecutive_backend_errs = 0
        for idx, (src, feed_url) in enumerate(targets):
            if idx > 0 and self.cfg.rsshub_delay_sec > 0:
                time.sleep(self.cfg.rsshub_delay_sec)
            try:
                resp = client.get(feed_url)
                if self._is_missing_twitter_config(resp.status_code, resp.text):
                    warnings.append(
                        "RSSHub X backend awaiting TWITTER_AUTH_TOKEN in ~/paperflow/deploy/rsshub/.env"
                    )
                    break
                if resp.status_code == 429:
                    warnings.append("RSSHub X backend rate-limited (HTTP 429); stopping remaining X fetches for this run.")
                    break
                if resp.status_code != 200:
                    warnings.append(f"RSSHub [{src.id}] HTTP {resp.status_code}")
                    consecutive_backend_errs += 1
                    if consecutive_backend_errs >= 3:
                        warnings.append("RSSHub X backend returned 3 consecutive errors; stopping remaining X fetches.")
                        break
                    continue
                consecutive_backend_errs = 0
                parsed = feedparser.parse(resp.text)
                for entry in parsed.entries[: src.max_items]:
                    link = (entry.get("link") or "").strip()
                    title = " ".join((entry.get("title") or "").split())[:180]
                    if not link or not title:
                        continue
                    summary_html = entry.get("summary") or ""
                    md = html_to_markdown(summary_html)
                    arxiv_ids = extract_arxiv_ids(f"{summary_html} {md}")
                    pdf_urls = extract_pdf_urls(f"{summary_html} {md}")
                    github_urls = extract_github_urls(f"{summary_html} {md}")
                    items.append(
                        RawResearchItem(
                            id=_make_social_item_id(src.id, link),
                            source_type=stype,
                            source_name=src.id,
                            title=title,
                            authors=[entry.get("author") or src.name],
                            abstract=md[:1500],
                            raw_content=md,
                            published_at=_parse_date(entry.get("published") or entry.get("updated")),
                            canonical_url=link,
                            arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                            related_pdf_url=pdf_urls[0] if pdf_urls else (f"https://arxiv.org/pdf/{arxiv_ids[0]}.pdf" if arxiv_ids else None),
                            github_urls=github_urls,
                            categories=src.topics[:6],
                            extra={"platform": "x", "backend": "rsshub"},
                        )
                    )
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                warnings.append(f"RSSHub X backend unreachable: {exc}")
                break
            except Exception as exc:
                warnings.append(f"RSSHub [{src.id}] error: {exc}")
        return items, warnings


class BlueskyBackend:
    """Zero-cost, zero-auth official Bluesky ATProto RSS + Public AppView backend."""

    def __init__(self, cfg: SocialBackendConfig) -> None:
        self.cfg = cfg

    @property
    def configured(self) -> bool:
        return self.cfg.bluesky_enabled

    def fetch(
        self,
        client: httpx.Client,
        account_sources: list[WatchlistSource],
        topic_sources: list[WatchlistSource],
    ) -> tuple[list[RawResearchItem], list[str]]:
        if not self.configured:
            return [], []

        items: list[RawResearchItem] = []
        warnings: list[str] = []
        stype = _safe_source_type("social")

        # 1) Account feeds via native official RSS (`https://bsky.app/profile/<handle>/rss`)
        consecutive_net_errs = 0
        for src in account_sources:
            if consecutive_net_errs >= 2:
                warnings.append("Bluesky RSS unreachable on current network; skipping remaining bsky.app accounts.")
                break
            rss_url = src.url if src.url.endswith("/rss") else f"https://bsky.app/profile/{src.handle.lstrip('@')}/rss"
            try:
                resp = client.get(rss_url)
                consecutive_net_errs = 0
                if resp.status_code != 200:
                    warnings.append(f"Bluesky RSS [{src.id}] HTTP {resp.status_code}")
                    continue
                parsed = feedparser.parse(resp.text)
                for entry in parsed.entries[: src.max_items]:
                    link = (entry.get("link") or "").strip()
                    desc = html_to_markdown(entry.get("summary") or entry.get("description") or "")
                    if not link or not desc:
                        continue
                    headline = desc.splitlines()[0][:140]
                    arxiv_ids = extract_arxiv_ids(desc)
                    pdf_urls = extract_pdf_urls(desc)
                    github_urls = extract_github_urls(desc)
                    items.append(
                        RawResearchItem(
                            id=_make_social_item_id(src.id, link),
                            source_type=stype,
                            source_name=src.id,
                            title=f"@{src.handle}: {headline}",
                            authors=[src.name],
                            abstract=desc[:1500],
                            raw_content=desc,
                            published_at=_parse_date(entry.get("published") or entry.get("updated")),
                            canonical_url=link,
                            arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                            related_pdf_url=pdf_urls[0] if pdf_urls else (f"https://arxiv.org/pdf/{arxiv_ids[0]}.pdf" if arxiv_ids else None),
                            github_urls=github_urls,
                            categories=src.topics[:6],
                            extra={"platform": "bluesky", "backend": "bsky_rss"},
                        )
                    )
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                consecutive_net_errs += 1
                warnings.append(f"Bluesky RSS [{src.id}] network error: {exc}")
            except Exception as exc:
                warnings.append(f"Bluesky RSS [{src.id}] error: {exc}")

        # 2) Topic search via public unauthenticated ATProto AppView (`app.bsky.feed.searchPosts`)
        base = self.cfg.bluesky_appview_url.rstrip("/")
        appview_net_errs = 0
        for src in topic_sources:
            if appview_net_errs >= 2:
                warnings.append("Bluesky AppView unreachable on current network; skipping remaining topic queries.")
                break
            q = src.handle.strip()
            if not q:
                continue
            try:
                resp = client.get(
                    f"{base}/xrpc/app.bsky.feed.searchPosts",
                    params={"q": q, "sort": "top", "limit": min(25, src.max_items)},
                )
                appview_net_errs = 0
                if resp.status_code != 200:
                    warnings.append(f"Bluesky AppView [{src.id}] HTTP {resp.status_code}")
                    continue
                posts = resp.json().get("posts", [])
                for post in posts[: src.max_items]:
                    author = post.get("author") or {}
                    handle = author.get("handle", "unknown")
                    record = post.get("record") or {}
                    text = (record.get("text") or "").strip()
                    uri = post.get("uri", "")
                    rkey = uri.rsplit("/", 1)[-1] if "/" in uri else ""
                    if not text or not rkey:
                        continue
                    canonical_url = f"https://bsky.app/profile/{handle}/post/{rkey}"
                    # Include embedded external link card if present
                    embed = post.get("embed") or {}
                    ext_uri = (embed.get("external") or {}).get("uri", "")
                    full_text = f"{text}\n\nLink: {ext_uri}" if ext_uri else text
                    arxiv_ids = extract_arxiv_ids(full_text)
                    pdf_urls = extract_pdf_urls(full_text)
                    github_urls = extract_github_urls(full_text)
                    likes = int(post.get("likeCount") or 0) + 2 * int(post.get("repostCount") or 0)

                    items.append(
                        RawResearchItem(
                            id=_make_social_item_id(src.id, canonical_url),
                            source_type=stype,
                            source_name=src.id,
                            title=f"@{handle}: {text.splitlines()[0][:140]}",
                            authors=[f"{author.get('displayName') or handle} (@{handle})"],
                            abstract=text[:1500],
                            raw_content=full_text,
                            published_at=_parse_date(record.get("createdAt")),
                            canonical_url=canonical_url,
                            arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                            related_pdf_url=pdf_urls[0] if pdf_urls else (f"https://arxiv.org/pdf/{arxiv_ids[0]}.pdf" if arxiv_ids else None),
                            github_urls=github_urls,
                            categories=src.topics[:6],
                            upvotes=likes,
                            extra={"platform": "bluesky", "backend": "bsky_appview"},
                        )
                    )
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                appview_net_errs += 1
                warnings.append(f"Bluesky AppView [{src.id}] network error: {exc}")
            except Exception as exc:
                warnings.append(f"Bluesky AppView [{src.id}] error: {exc}")

        return items, warnings


class XSocialAdapter:
    """Unified sanctioned social adapter routing X watchlist sources to configured backends."""

    def __init__(self, store: WatchlistStore, cfg: SocialBackendConfig | None = None) -> None:
        self.store = store
        self.cfg = cfg or SocialBackendConfig()
        self.x_api = XApiV2Backend(self.cfg)
        self.rsshub = RSSHubBackend(self.cfg)

    def fetch(self) -> tuple[list[RawResearchItem], list[str]]:
        active = self.store.list_sources(status="active")
        x_accounts = [s for s in active if s.kind == "x_account"]
        x_topics = [s for s in active if s.kind == "x_topic"]

        items: list[RawResearchItem] = []
        warnings: list[str] = []

        with httpx.Client(
            timeout=httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0),
            headers=BROWSER_HEADERS,
            follow_redirects=True,
        ) as client:
            # Route X sources: Official X API v2 first -> self-hosted RSSHub second -> graceful notice
            if x_accounts or x_topics:
                if self.x_api.configured:
                    x_items, x_warns = self.x_api.fetch(client, x_accounts, x_topics)
                    items.extend(x_items)
                    warnings.extend(x_warns)
                    backend_failed = any(
                        "X API v2 HTTP" in w or "X API v2 query error" in w for w in x_warns
                    )
                    if not backend_failed:
                        self._record_social_outcomes(x_accounts + x_topics, x_items, x_warns)
                elif self.rsshub.configured:
                    r_items, r_warns = self.rsshub.fetch(client, x_accounts, x_topics)
                    items.extend(r_items)
                    warnings.extend(r_warns)
                    backend_failed = any(
                        "RSSHub X backend" in w for w in r_warns
                    )
                    if not backend_failed:
                        self._record_social_outcomes(x_accounts + x_topics, r_items, r_warns)
                else:
                    warnings.append(
                        "X sources skipped: neither X_BEARER_TOKEN (official X API v2) nor "
                        "RSSHUB_BASE_URL (self-hosted RSSHub) is configured. Blogs/RSS/GitHub feeds remain active."
                    )

        return items, warnings

    def _record_social_outcomes(
        self,
        sources: list[WatchlistSource],
        fetched_items: list[RawResearchItem],
        warnings: list[str],
    ) -> None:
        counts = Counter(i.source_name for i in fetched_items)
        warn_by_id = {}
        for w in warnings:
            m = re.search(r"\[([a-z0-9_]+)\]", w)
            if m:
                warn_by_id[m.group(1)] = w
        for s in sources:
            if s.id in warn_by_id:
                self.store.record_fetch_outcome(s.id, ok=False, error=warn_by_id[s.id])
            else:
                self.store.record_fetch_outcome(s.id, ok=True, fetched_count=counts.get(s.id, 0))


# ---------------------------------------------------------------------------
# Mandatory HTTP / Feed Health Checker (Hallucination Guard + RSS Auto-Discovery)
# ---------------------------------------------------------------------------

class SourceHealthChecker:
    """Validates sources via official HTTP/RSS/API checks without bypassing anti-bot protections."""

    def __init__(self, social_cfg: SocialBackendConfig | None = None, timeout: float = 15.0) -> None:
        self.social_cfg = social_cfg or SocialBackendConfig()
        self.timeout = timeout

    def check(self, source: WatchlistSource, client: httpx.Client | None = None) -> HealthCheckResult:
        t0 = time.monotonic()
        own = client is None
        if own:
            client = httpx.Client(timeout=self.timeout, headers=BROWSER_HEADERS, follow_redirects=True)
        try:
            if source.kind in ("rss", "newsletter", "github_org"):
                return self._check_rss(source, client, t0)
            if source.kind == "web_index":
                return self._check_web_index(source, client, t0)
            if source.kind in ("bluesky_account", "bluesky_topic"):
                return HealthCheckResult(
                    source_id=source.id,
                    ok=False,
                    skipped_unconfigured=True,
                    error="Bluesky tracking is disabled",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                )
            if source.kind in ("x_account", "x_topic"):
                return self._check_x(source, client, t0)
            return HealthCheckResult(
                source_id=source.id,
                ok=False,
                error=f"Unsupported kind: {source.kind}",
                latency_ms=int((time.monotonic() - t0) * 1000),
            )
        finally:
            if own:
                client.close()

    def _check_rss(self, source: WatchlistSource, client: httpx.Client, t0: float) -> HealthCheckResult:
        urls = [source.url] + list(source.fallback_urls)
        last_err = ""
        last_status: int | None = None
        for u in urls:
            try:
                resp = client.get(u)
                last_status = resp.status_code
                if resp.status_code >= 400:
                    last_err = f"HTTP {resp.status_code} at {u}"
                    continue
                parsed = feedparser.parse(resp.text)
                is_feed = bool(parsed.entries) or bool(parsed.feed.get("title"))
                if is_feed:
                    return HealthCheckResult(
                        source_id=source.id,
                        ok=True,
                        http_status=resp.status_code,
                        final_url=str(resp.url),
                        detected_kind=source.kind,
                        feed_entries=len(parsed.entries),
                        latency_ms=int((time.monotonic() - t0) * 1000),
                    )
                last_err = f"Response at {u} is not valid RSS/Atom"
            except Exception as exc:
                last_err = f"{u}: {exc}"
        return HealthCheckResult(
            source_id=source.id,
            ok=False,
            http_status=last_status,
            error=last_err or "RSS health check failed",
            latency_ms=int((time.monotonic() - t0) * 1000),
        )

    def _check_web_index(self, source: WatchlistSource, client: httpx.Client, t0: float) -> HealthCheckResult:
        urls = [source.url] + list(source.fallback_urls)
        last_err = ""
        last_status: int | None = None
        for u in urls:
            try:
                resp = client.get(u)
                last_status = resp.status_code
                if resp.status_code >= 400:
                    last_err = f"HTTP {resp.status_code} at {u}"
                    continue
                html = resp.text
                if len(html) < 400:
                    last_err = f"Page too short ({len(html)} bytes) at {u}"
                    continue
                soup = BeautifulSoup(html, "html.parser")
                # Check for native RSS/Atom auto-discovery link (skip comments feeds)
                discovered_rss: str | None = None
                for alt in soup.find_all(
                    "link",
                    attrs={
                        "rel": lambda v: v and "alternate" in (v if isinstance(v, list) else [v]),
                        "type": re.compile(r"application/(rss|atom)\+xml", re.I),
                    },
                ):
                    href = (alt.get("href") or "").strip()
                    title_attr = (alt.get("title") or "").lower()
                    if not href or "comment" in href.lower() or "comment" in title_attr:
                        continue
                    cand_rss = urljoin(str(resp.url), href)
                    try:
                        r_rss = client.get(cand_rss)
                        if r_rss.status_code == 200:
                            p_rss = feedparser.parse(r_rss.text)
                            if p_rss.entries or p_rss.feed.get("title"):
                                discovered_rss = str(r_rss.url)
                                break
                    except Exception:
                        continue

                pattern = source.link_pattern or "/blog/"
                matches = [
                    a["href"]
                    for a in soup.find_all("a", href=True)
                    if pattern in a["href"] and urljoin(str(resp.url), a["href"]).rstrip("/") != str(resp.url).rstrip("/")
                ]
                return HealthCheckResult(
                    source_id=source.id,
                    ok=bool(matches) or bool(discovered_rss),
                    http_status=resp.status_code,
                    final_url=str(resp.url),
                    detected_kind="rss" if discovered_rss else "web_index",
                    feed_entries=len(set(matches)),
                    discovered_rss_url=discovered_rss,
                    error="" if (matches or discovered_rss) else f"No links matching '{pattern}' at {u}",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                )
            except Exception as exc:
                last_err = f"{u}: {exc}"
        return HealthCheckResult(
            source_id=source.id,
            ok=False,
            http_status=last_status,
            error=last_err or "Web index health check failed",
            latency_ms=int((time.monotonic() - t0) * 1000),
        )

    def _check_bluesky_topic(self, source: WatchlistSource, client: httpx.Client, t0: float) -> HealthCheckResult:
        q = source.handle.strip()
        if not q:
            return HealthCheckResult(source_id=source.id, ok=False, error="Empty Bluesky topic query")
        try:
            resp = client.get(
                f"{self.social_cfg.bluesky_appview_url.rstrip('/')}/xrpc/app.bsky.feed.searchPosts",
                params={"q": q, "limit": 5},
            )
            ok = resp.status_code == 200
            cnt = len(resp.json().get("posts", [])) if ok else 0
            return HealthCheckResult(
                source_id=source.id,
                ok=ok,
                http_status=resp.status_code,
                final_url=str(resp.url),
                detected_kind="bluesky_topic",
                feed_entries=cnt,
                error="" if ok else f"Bluesky AppView HTTP {resp.status_code}",
                latency_ms=int((time.monotonic() - t0) * 1000),
            )
        except Exception as exc:
            return HealthCheckResult(
                source_id=source.id,
                ok=False,
                error=str(exc),
                latency_ms=int((time.monotonic() - t0) * 1000),
            )

    def _check_x(self, source: WatchlistSource, client: httpx.Client, t0: float) -> HealthCheckResult:
        handle = source.handle.strip().lstrip("@")
        if source.kind == "x_account" and not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
            return HealthCheckResult(source_id=source.id, ok=False, error=f"Invalid X handle syntax: {source.handle}")
        if source.kind == "x_topic" and (not handle or len(handle) > 512):
            return HealthCheckResult(source_id=source.id, ok=False, error="Invalid X topic query length (1..512)")

        # If official X API v2 token is configured, verify via official endpoint
        if self.social_cfg.x_bearer_token:
            headers = {"Authorization": f"Bearer {self.social_cfg.x_bearer_token}"}
            try:
                if source.kind == "x_account":
                    resp = client.get(f"{XApiV2Backend.API_BASE}/users/by/username/{handle}", headers=headers)
                    ok = resp.status_code == 200 and "data" in resp.json()
                    return HealthCheckResult(
                        source_id=source.id,
                        ok=ok,
                        http_status=resp.status_code,
                        final_url=f"https://x.com/{handle}",
                        detected_kind="x_account",
                        error="" if ok else f"X API v2 lookup failed (HTTP {resp.status_code})",
                        latency_ms=int((time.monotonic() - t0) * 1000),
                    )
                resp = client.get(
                    f"{XApiV2Backend.API_BASE}/tweets/search/recent",
                    params={"query": handle, "max_results": 10},
                    headers=headers,
                )
                ok = resp.status_code == 200
                cnt = len(resp.json().get("data", [])) if ok else 0
                return HealthCheckResult(
                    source_id=source.id,
                    ok=ok,
                    http_status=resp.status_code,
                    detected_kind="x_topic",
                    feed_entries=cnt,
                    error="" if ok else f"X API v2 search failed (HTTP {resp.status_code})",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                )
            except Exception as exc:
                return HealthCheckResult(source_id=source.id, ok=False, error=str(exc))

        # Else if user configured self-hosted RSSHub, probe its route
        if self.social_cfg.rsshub_base_url:
            route = (
                f"/twitter/user/{quote(handle)}"
                if source.kind == "x_account"
                else f"/twitter/keyword/{quote(handle)}"
            )
            url = f"{self.social_cfg.rsshub_base_url}{route}"
            try:
                resp = client.get(url)
                if RSSHubBackend._is_missing_twitter_config(resp.status_code, resp.text):
                    return HealthCheckResult(
                        source_id=source.id,
                        ok=True,
                        skipped_unconfigured=True,
                        http_status=resp.status_code,
                        final_url=url,
                        detected_kind=source.kind,
                        error="RSSHub awaiting TWITTER_AUTH_TOKEN",
                        latency_ms=int((time.monotonic() - t0) * 1000),
                    )
                parsed = feedparser.parse(resp.text) if resp.status_code == 200 else None
                ok = resp.status_code == 200 and parsed is not None and (bool(parsed.entries) or bool(parsed.feed.get("title")))
                return HealthCheckResult(
                    source_id=source.id,
                    ok=ok,
                    http_status=resp.status_code,
                    final_url=url,
                    detected_kind=source.kind,
                    feed_entries=len(parsed.entries) if parsed else 0,
                    error="" if ok else f"RSSHub HTTP {resp.status_code}",
                    latency_ms=int((time.monotonic() - t0) * 1000),
                )
            except Exception as exc:
                return HealthCheckResult(source_id=source.id, ok=False, error=str(exc))

        # Neither X backend configured: syntax passed, mark skipped rather than hard failure
        return HealthCheckResult(
            source_id=source.id,
            ok=True,
            skipped_unconfigured=True,
            final_url=source.url,
            detected_kind=source.kind,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )


# ---------------------------------------------------------------------------
# Corpus Candidate Miner (Extracts new labs, GitHub repos, X handles)
# ---------------------------------------------------------------------------

_IGNORED_DOMAINS = {
    "arxiv.org",
    "export.arxiv.org",
    "github.com",
    "raw.githubusercontent.com",
    "huggingface.co",
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "twitter.com",
    "x.com",
    "bsky.app",
    "linkedin.com",
    "google.com",
    "drive.google.com",
    "colab.research.google.com",
    "doi.org",
    "ieee.org",
    "acm.org",
    "openreview.net",
    "proceedings.mlr.press",
    "papers.nips.cc",
    "semanticscholar.org",
    "wikipedia.org",
    "t.co",
    "bit.ly",
}

_URL_RE = re.compile(r"https?://[^\s)\"'<>]+")
_X_LINK_RE = re.compile(r"https?://(?:x\.com|twitter\.com)/([A-Za-z0-9_]{2,15})(?:/|\b)", re.I)
_GH_REPO_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
_X_RESERVED = {"home", "search", "explore", "i", "intent", "share", "hashtag", "status", "settings"}


class CorpusSourceMiner:
    """Mines newly ingested high-scoring papers & blogs for candidate watchlist sources."""

    def __init__(self, store: WatchlistStore) -> None:
        self.store = store

    def mine(
        self,
        *,
        high_score_threshold: float = 7.5,
        lookback_days: int = 30,
        limit_items: int = 120,
    ) -> tuple[list[MinedCandidate], list[str], list[str]]:
        """Return (candidates, top_recent_titles, recurring_authors)."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).isoformat()
        with self.store.connect() as conn:
            has_items = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'"
            ).fetchone()
            if not has_items:
                return [], [], []
            rows = conn.execute(
                """
                SELECT id, title, authors_json, abstract, canonical_url, github_urls_json,
                       tags_json, deep_summary_md, parsed_text_path, relevance_score
                FROM items
                WHERE (relevance_score >= ? OR read_status = 'starred' OR tier2_status = 'done')
                  AND created_at >= ?
                ORDER BY relevance_score DESC, created_at DESC
                LIMIT ?
                """,
                (high_score_threshold, cutoff, limit_items),
            ).fetchall()

        existing_sources = self.store.list_sources()
        known_urls = {s.url.strip().rstrip("/").lower() for s in existing_sources}
        known_handles = {s.handle.strip().lstrip("@").lower() for s in existing_sources if s.handle}
        known_domains = {urlparse(s.url).netloc.lower().removeprefix("www.") for s in existing_sources}

        gh_hits: dict[str, list[str]] = {}
        x_hits: dict[str, list[str]] = {}
        domain_hits: dict[str, list[tuple[str, str]]] = {}
        author_counts: Counter[str] = Counter()
        top_titles: list[str] = []

        for r in rows:
            item_id = r["id"]
            top_titles.append(f"[{r['relevance_score']:.1f}] {r['title']}")
            for a in json.loads(r["authors_json"] or "[]")[:8]:
                if isinstance(a, str) and len(a.strip()) >= 3:
                    author_counts[a.strip()] += 1

            corpus_text = "\n".join(
                [
                    r["abstract"] or "",
                    r["deep_summary_md"] or "",
                    " ".join(json.loads(r["github_urls_json"] or "[]")),
                ]
            )
            parsed_path = r["parsed_text_path"] or ""
            if parsed_path and Path(parsed_path).exists():
                try:
                    corpus_text += "\n" + Path(parsed_path).read_text(encoding="utf-8", errors="ignore")[:15000]
                except Exception:
                    pass

            # 1) GitHub repos
            for org, repo in _GH_REPO_RE.findall(corpus_text):
                repo_clean = repo.rstrip(".,);]").removesuffix(".git")
                if org.lower() in ("topics", "orgs", "features", "marketplace", "explore"):
                    continue
                slug = f"{org}/{repo_clean}"
                if slug.lower() in known_handles:
                    continue
                gh_hits.setdefault(slug, []).append(item_id)

            # 2) X handles linked in paper/blog
            for handle in _X_LINK_RE.findall(corpus_text):
                hl = handle.lower()
                if hl in _X_RESERVED or hl in known_handles:
                    continue
                x_hits.setdefault(handle, []).append(item_id)

            # 3) Lab / company blog or project domains
            for raw_u in _URL_RE.findall(corpus_text):
                u = raw_u.rstrip(".,);]")
                parsed = urlparse(u)
                host = parsed.netloc.lower().removeprefix("www.")
                if not host or "." not in host or any(host == d or host.endswith("." + d) for d in _IGNORED_DOMAINS):
                    continue
                if host in known_domains or u.lower().rstrip("/") in known_urls:
                    continue
                # Prioritize URLs that look like lab blogs/research pages or github.io labs
                path_low = parsed.path.lower()
                if any(tok in path_low for tok in ("/blog", "/research", "/news", "/insights")) or host.endswith(".github.io"):
                    domain_hits.setdefault(host, []).append((u, item_id))

        candidates: list[MinedCandidate] = []

        for slug, iids in sorted(gh_hits.items(), key=lambda kv: len(set(kv[1])), reverse=True)[:12]:
            uniq = list(dict.fromkeys(iids))
            candidates.append(
                MinedCandidate(
                    id=_slugify(slug, prefix="gh_"),
                    name=f"GitHub: {slug}",
                    kind="github_org",
                    url=f"https://github.com/{slug}/releases.atom",
                    handle=slug,
                    discovered_from=f"mined:{uniq[0]}",
                    mention_count=len(uniq),
                    supporting_item_ids=uniq[:5],
                    notes=f"Cited in {len(uniq)} high-scoring item(s).",
                )
            )

        for handle, iids in sorted(x_hits.items(), key=lambda kv: len(set(kv[1])), reverse=True)[:10]:
            uniq = list(dict.fromkeys(iids))
            candidates.append(
                MinedCandidate(
                    id=_slugify(handle, prefix="x_"),
                    name=f"X: @{handle}",
                    kind="x_account",
                    url=f"https://x.com/{handle}",
                    handle=handle,
                    discovered_from=f"mined:{uniq[0]}",
                    mention_count=len(uniq),
                    supporting_item_ids=uniq[:5],
                    notes=f"Mentioned in {len(uniq)} high-scoring item(s).",
                )
            )

        for host, pairs in sorted(domain_hits.items(), key=lambda kv: len({p[1] for p in kv[1]}), reverse=True)[:10]:
            sample_url = pairs[0][0]
            uniq = list(dict.fromkeys(p[1] for p in pairs))
            parsed = urlparse(sample_url)
            root_path = "/blog/" if "/blog" in parsed.path.lower() else ("/research/" if "/research" in parsed.path.lower() else "/")
            index_url = f"{parsed.scheme}://{parsed.netloc}{root_path}"
            candidates.append(
                MinedCandidate(
                    id=_slugify(host, prefix="web_"),
                    name=f"Lab/Blog: {host}",
                    kind="web_index",
                    url=index_url,
                    link_pattern=root_path,
                    discovered_from=f"mined:{uniq[0]}",
                    mention_count=len(uniq),
                    supporting_item_ids=uniq[:5],
                    notes=f"Linked from {len(uniq)} high-scoring item(s): {sample_url}",
                )
            )

        recurring_authors = [a for a, cnt in author_counts.most_common(15) if cnt >= 2]
        return candidates, top_titles[:25], recurring_authors


# ---------------------------------------------------------------------------
# Standalone Gemini 4 Adapter (when running outside PaperFlow's LLMClient)
# ---------------------------------------------------------------------------

class StandaloneGeminiClient:
    """Minimal fallback wrapper over `google-genai` when PaperFlow's `LLMClient` is not passed."""

    def __init__(self, api_key: str | None = None, model: str = "gemini-4-neon") -> None:
        self.api_key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
        self.model = model
        self.provider = "gemini_api" if self.api_key else "heuristic"
        self._client = None
        if self.api_key:
            from google import genai

            self._client = genai.Client(api_key=self.api_key)

    def generate_text(
        self,
        prompt: str,
        *,
        tier: str = "tier2",
        system_instruction: str | None = None,
        pdf_bytes: bytes | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        if not self._client:
            raise RuntimeError("GEMINI_API_KEY not set")
        from google.genai import types

        cfg_kwargs: dict[str, Any] = {}
        if system_instruction:
            cfg_kwargs["system_instruction"] = system_instruction
        if response_mime_type:
            cfg_kwargs["response_mime_type"] = response_mime_type
        resp = self._client.models.generate_content(
            model=self.model,
            contents=[prompt],
            config=types.GenerateContentConfig(**cfg_kwargs) if cfg_kwargs else None,
        )
        return (resp.text or "").strip()


# ---------------------------------------------------------------------------
# Self-Evolving Watchlist Agent (`WatchlistEvolver`)
# ---------------------------------------------------------------------------

class WatchlistEvolver:
    """Periodic self-evolving watchlist agent with AI evaluation, health gates & audit log."""

    def __init__(
        self,
        store: WatchlistStore,
        *,
        llm: SupportsGenerateText | None = None,
        policy: EvolutionPolicy | None = None,
        social_cfg: SocialBackendConfig | None = None,
        health_checker: SourceHealthChecker | None = None,
        research_interests: str = "",
        interest_profile_store: Any | None = None,
    ) -> None:
        self.store = store
        self.llm = llm or StandaloneGeminiClient()
        self.policy = policy or EvolutionPolicy()
        self.social_cfg = social_cfg or SocialBackendConfig()
        self.health_checker = health_checker or SourceHealthChecker(self.social_cfg)
        self.miner = CorpusSourceMiner(store)
        self.interest_profile_store = interest_profile_store
        self.research_interests = research_interests or (
            "Robotics foundation models (VLA, WAM / World Action Models), Agentic Manipulation, "
            "Robotics Hand (dexterous/tactile manipulation), RSI (Robot Self-Improvement / physical self-play), "
            "Physics Simulation (Isaac Lab, MuJoCo, Genesis), Real2Sim, Sim2Real, RL, "
            "Ego data & human-to-robot transfer, humanoid manipulation, and frontier AI research."
        )

    def evolve(
        self,
        *,
        dry_run: bool = False,
        run_health_audit: bool = True,
        run_llm_discovery: bool = True,
    ) -> EvolutionReport:
        """Execute one full 5-stage self-evolution cycle."""
        run_id = f"evolve_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        report = EvolutionReport(
            run_id=run_id,
            dry_run=dry_run,
            llm_provider=getattr(self.llm, "provider", "heuristic"),
        )

        # Stage 1: Refresh empirical signal rates from PaperFlow's `items` table
        if not dry_run:
            report.metrics_refreshed = self.store.recompute_signal_metrics(
                high_score_threshold=self.policy.high_score_threshold,
                lookback_days=self.policy.lookback_days,
            )

        # Stage 2: Mine corpus for newly cited GitHub repos, lab blogs, X handles
        mined, top_titles, recurring_authors = self.miner.mine(
            high_score_threshold=self.policy.high_score_threshold,
            lookback_days=30,
        )
        for cand in mined:
            report.mined_candidates.append(cand.id)
            if not dry_run and not self.store.get_source(cand.id) and not self.store.find_by_url_or_handle(cand.url, cand.handle):
                src = WatchlistSource(
                    id=cand.id,
                    name=cand.name,
                    kind=cand.kind,
                    url=cand.url,
                    handle=cand.handle,
                    link_pattern=cand.link_pattern,
                    topics=cand.topics,
                    trust_score=0.65,
                    status="candidate",
                    discovered_from=cand.discovered_from,
                    notes=cand.notes,
                )
                self.store.upsert_source(src)
                ev = EvolutionEvent(
                    run_id=run_id,
                    action="mined_candidate",
                    source_id=src.id,
                    source_name=src.name,
                    previous_status="",
                    new_status="candidate",
                    reason=cand.notes,
                    evidence={"mention_count": cand.mention_count, "items": cand.supporting_item_ids},
                )
                self.store.log_event(ev)
                report.events.append(ev)

        # Stage 3: AI evaluation of candidates + frontier discovery
        existing_candidates = [
            c
            for c in self.store.list_sources(status="candidate")
            if not c.kind.startswith("bluesky_")
        ]
        existing_cand_ids = {c.id for c in existing_candidates}
        preview_sources: list[WatchlistSource] = []
        if dry_run:
            for cand in mined:
                if cand.id not in existing_cand_ids and not self.store.get_source(cand.id) and not self.store.find_by_url_or_handle(cand.url, cand.handle):
                    preview_sources.append(
                        WatchlistSource(
                            id=cand.id,
                            name=cand.name,
                            kind=cand.kind,
                            url=cand.url,
                            handle=cand.handle,
                            link_pattern=cand.link_pattern,
                            topics=cand.topics,
                            trust_score=0.65,
                            status="candidate",
                            discovered_from=cand.discovered_from,
                            notes=cand.notes,
                        )
                    )
        all_candidates = existing_candidates + preview_sources

        decisions, proposals, llm_warn = self._evaluate_and_discover_with_llm(
            candidates=all_candidates,
            mined_preview=[],
            top_titles=top_titles,
            recurring_authors=recurring_authors,
            allow_discovery=run_llm_discovery,
        )
        if llm_warn:
            report.warnings.append(llm_warn)

        # Register LLM-proposed frontier discoveries as candidates prior to health verification
        approved_pool: list[tuple[WatchlistSource, float, str]] = []
        decision_map = {d.source_id: d for d in decisions}

        for cand_src in all_candidates:
            dec = decision_map.get(cand_src.id)
            if not dec:
                continue
            if dec.topics:
                cand_src.topics = list(dict.fromkeys(cand_src.topics + dec.topics))[:6]
            if dec.decision == "approve" and dec.confidence >= self.policy.promote_confidence_threshold:
                approved_pool.append((cand_src, dec.confidence, dec.rationale))
            elif dec.decision == "reject" and not dry_run:
                prev = cand_src.status
                cand_src.status = "pruned"
                cand_src.notes = f"Rejected by AI: {dec.rationale}"
                self.store.upsert_source(cand_src)
                ev = EvolutionEvent(
                    run_id=run_id,
                    action="pruned",
                    source_id=cand_src.id,
                    source_name=cand_src.name,
                    previous_status=prev,
                    new_status="pruned",
                    reason=dec.rationale,
                    evidence={"confidence": dec.confidence},
                )
                self.store.log_event(ev)
                report.events.append(ev)

        for prop in proposals[: self.policy.max_new_discoveries_per_run]:
            if self.store.get_source(prop.id) or self.store.find_by_url_or_handle(prop.url, prop.handle):
                continue
            new_src = WatchlistSource(
                id=prop.id,
                name=prop.name,
                kind=prop.kind,
                url=prop.url,
                handle=prop.handle,
                link_pattern=prop.link_pattern,
                topics=prop.topics[:6],
                trust_score=round(min(0.92, prop.confidence), 3),
                status="candidate",
                discovered_from=f"ai_discovery:{datetime.now(timezone.utc).strftime('%Y-%m-%d')}",
                notes=prop.rationale,
            )
            report.llm_discovered.append(new_src.id)
            if not dry_run:
                self.store.upsert_source(new_src)
                ev = EvolutionEvent(
                    run_id=run_id,
                    action="discovered_candidate",
                    source_id=new_src.id,
                    source_name=new_src.name,
                    previous_status="",
                    new_status="candidate",
                    reason=prop.rationale,
                    evidence={"confidence": prop.confidence, "url": new_src.url, "kind": new_src.kind},
                )
                self.store.log_event(ev)
                report.events.append(ev)
            if prop.confidence >= self.policy.promote_confidence_threshold:
                approved_pool.append((new_src, prop.confidence, prop.rationale))

        # Stage 4: Mandatory Health Check Gate & Auto-Promotion (hallucination-proof!)
        promoted_cnt = 0
        with httpx.Client(
            timeout=self.policy.health_check_timeout_sec,
            headers=BROWSER_HEADERS,
            follow_redirects=True,
        ) as client:
            for cand_src, conf, rationale in sorted(approved_pool, key=lambda x: x[1], reverse=True):
                if promoted_cnt >= self.policy.max_promotions_per_run:
                    break
                hc = self.health_checker.check(cand_src, client=client)
                if not hc.ok:
                    report.health_failed.append(cand_src.id)
                    ev = EvolutionEvent(
                        run_id=run_id,
                        action="health_failed",
                        source_id=cand_src.id,
                        source_name=cand_src.name,
                        previous_status=cand_src.status,
                        new_status=cand_src.status,
                        reason=f"Blocked promotion: {hc.error}",
                        evidence=hc.model_dump(),
                    )
                    report.events.append(ev)
                    if not dry_run:
                        cand_src.last_health_checked_at = utc_now_iso()
                        cand_src.last_error = hc.error
                        cand_src.consecutive_failures += 1
                        self.store.upsert_source(cand_src)
                        self.store.log_event(ev)
                    continue

                # Auto-upgrade web_index -> rss if official <link rel="alternate"> RSS found!
                upgraded = False
                if cand_src.kind == "web_index" and hc.discovered_rss_url:
                    cand_src.fallback_urls = list(dict.fromkeys([cand_src.url] + cand_src.fallback_urls))
                    cand_src.url = hc.discovered_rss_url
                    cand_src.kind = "rss"
                    upgraded = True
                    report.upgraded_to_rss.append(cand_src.id)

                prev = cand_src.status
                cand_src.status = "active"
                cand_src.trust_score = round(max(cand_src.trust_score, min(0.92, conf)), 3)
                cand_src.last_health_checked_at = utc_now_iso()
                cand_src.consecutive_failures = 0
                cand_src.last_error = ""

                ev = EvolutionEvent(
                    run_id=run_id,
                    action="promoted",
                    source_id=cand_src.id,
                    source_name=cand_src.name,
                    previous_status=prev,
                    new_status="active",
                    reason=f"Verified & promoted (conf={conf:.2f}): {rationale}",
                    evidence={"health": hc.model_dump(), "upgraded_to_rss": upgraded},
                )
                report.promoted.append(cand_src.id)
                report.events.append(ev)
                promoted_cnt += 1
                if not dry_run:
                    self.store.upsert_source(cand_src)
                    self.store.log_event(ev)

            # Stage 5: Audit active/paused sources -> Auto-Pause / Auto-Prune / RSS Upgrade
            if run_health_audit:
                self._audit_and_gc_sources(run_id, report, client=client, dry_run=dry_run)

        return report

    def _audit_and_gc_sources(
        self,
        run_id: str,
        report: EvolutionReport,
        *,
        client: httpx.Client,
        dry_run: bool,
    ) -> None:
        """Health-audit a bounded rolling batch in parallel and apply failure & signal-rate GC rules."""
        all_sources = [
            s
            for s in self.store.list_sources()
            if s.status in ("active", "paused") and not s.kind.startswith("bluesky_")
        ]

        # Identify sources needing a fresh HTTP/feed health check (errors first, then oldest/unchecked)
        to_check: list[WatchlistSource] = []
        for src in all_sources:
            needs_check = src.consecutive_failures > 0 or not src.last_health_checked_at
            if not needs_check:
                try:
                    last_dt = datetime.fromisoformat(src.last_health_checked_at.replace("Z", "+00:00"))
                    needs_check = (datetime.now(timezone.utc) - last_dt) >= timedelta(days=7)
                except Exception:
                    needs_check = True
            if needs_check:
                to_check.append(src)

        # Prioritize failing sources, then non-social web/rss feeds, then oldest checked
        to_check.sort(
            key=lambda s: (
                0 if s.consecutive_failures > 0 else 1,
                1 if s.kind in ("x_account", "x_topic") else 0,
                s.last_health_checked_at or "",
            )
        )
        batch = to_check[: max(1, self.policy.max_audit_checks_per_run)]

        hc_results: dict[str, HealthCheckResult] = {}
        if batch:
            timeout_sec = self.policy.health_check_timeout_sec
            max_workers = max(1, min(self.policy.health_check_concurrency, len(batch)))

            def _check_one(source: WatchlistSource) -> tuple[str, HealthCheckResult]:
                with httpx.Client(
                    timeout=timeout_sec,
                    headers=BROWSER_HEADERS,
                    follow_redirects=True,
                ) as thread_client:
                    return source.id, self.health_checker.check(source, client=thread_client)

            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = [pool.submit(_check_one, s) for s in batch]
                for fut in as_completed(futs):
                    try:
                        sid, hc = fut.result()
                        hc_results[sid] = hc
                    except Exception as exc:
                        logger.debug("Parallel health check failed: %s", exc)

        for src in all_sources:
            hc = hc_results.get(src.id)
            if hc is not None:
                if hc.ok and not hc.skipped_unconfigured:
                    if src.kind == "web_index" and hc.discovered_rss_url:
                        report.upgraded_to_rss.append(src.id)
                        ev = EvolutionEvent(
                            run_id=run_id,
                            action="upgraded_to_rss",
                            source_id=src.id,
                            source_name=src.name,
                            previous_status=src.status,
                            new_status=src.status,
                            reason=f"Auto-discovered native RSS feed: {hc.discovered_rss_url}",
                            evidence={"old_url": src.url, "rss_url": hc.discovered_rss_url},
                        )
                        report.events.append(ev)
                        if not dry_run:
                            src.fallback_urls = list(dict.fromkeys([src.url] + src.fallback_urls))
                            src.url = hc.discovered_rss_url
                            src.kind = "rss"
                            self.store.log_event(ev)
                    if src.status == "paused" and src.consecutive_failures >= self.policy.pause_failure_threshold:
                        # Source recovered after transient outage -> auto-reactivate!
                        ev = EvolutionEvent(
                            run_id=run_id,
                            action="reactivated",
                            source_id=src.id,
                            source_name=src.name,
                            previous_status="paused",
                            new_status="active",
                            reason="Source passed health check after previous outage.",
                            evidence=hc.model_dump(),
                        )
                        report.events.append(ev)
                        if not dry_run:
                            src.status = "active"
                            self.store.log_event(ev)
                    if not dry_run:
                        src.consecutive_failures = 0
                        src.last_error = ""
                        src.last_health_checked_at = utc_now_iso()
                        self.store.upsert_source(src)
                elif not hc.ok:
                    src.consecutive_failures += 1
                    src.last_error = hc.error
                    src.last_health_checked_at = utc_now_iso()
                    report.health_failed.append(src.id)
                    if not dry_run:
                        self.store.upsert_source(src)

            # Apply auto-prune / auto-pause rules (pinned sources are strictly protected from pruning)
            if src.pinned:
                continue

            # Rule A: Consecutive failure threshold
            if src.consecutive_failures >= self.policy.prune_failure_threshold:
                ev = EvolutionEvent(
                    run_id=run_id,
                    action="pruned",
                    source_id=src.id,
                    source_name=src.name,
                    previous_status=src.status,
                    new_status="pruned",
                    reason=f"Consecutive failures ({src.consecutive_failures}) >= {self.policy.prune_failure_threshold}: {src.last_error}",
                    evidence={"consecutive_failures": src.consecutive_failures, "last_error": src.last_error},
                )
                report.pruned.append(src.id)
                report.events.append(ev)
                if not dry_run:
                    src.status = "pruned"
                    self.store.upsert_source(src)
                    self.store.log_event(ev)
                continue

            if src.status == "active" and src.consecutive_failures >= self.policy.pause_failure_threshold:
                ev = EvolutionEvent(
                    run_id=run_id,
                    action="paused",
                    source_id=src.id,
                    source_name=src.name,
                    previous_status="active",
                    new_status="paused",
                    reason=f"Consecutive failures ({src.consecutive_failures}) >= {self.policy.pause_failure_threshold}: {src.last_error}",
                    evidence={"consecutive_failures": src.consecutive_failures, "last_error": src.last_error},
                )
                report.paused.append(src.id)
                report.events.append(ev)
                if not dry_run:
                    src.status = "paused"
                    self.store.upsert_source(src)
                    self.store.log_event(ev)
                continue

            # Rule B: Consistently low signal rate over sufficient sample size
            if src.items_fetched >= self.policy.min_items_for_prune and src.signal_rate < self.policy.low_signal_prune_threshold:
                ev = EvolutionEvent(
                    run_id=run_id,
                    action="pruned",
                    source_id=src.id,
                    source_name=src.name,
                    previous_status=src.status,
                    new_status="pruned",
                    reason=(
                        f"Persistently low signal_rate ({src.signal_rate:.1%} over {src.items_fetched} items, "
                        f"threshold {self.policy.low_signal_prune_threshold:.1%})."
                    ),
                    evidence={"signal_rate": src.signal_rate, "items_fetched": src.items_fetched},
                )
                report.pruned.append(src.id)
                report.events.append(ev)
                if not dry_run:
                    src.status = "pruned"
                    self.store.upsert_source(src)
                    self.store.log_event(ev)
            elif (
                src.status == "active"
                and src.items_fetched >= self.policy.min_items_for_signal_eval
                and src.signal_rate < self.policy.low_signal_pause_threshold
            ):
                ev = EvolutionEvent(
                    run_id=run_id,
                    action="paused",
                    source_id=src.id,
                    source_name=src.name,
                    previous_status="active",
                    new_status="paused",
                    reason=(
                        f"Low signal_rate ({src.signal_rate:.1%} over {src.items_fetched} items, "
                        f"threshold {self.policy.low_signal_pause_threshold:.1%})."
                    ),
                    evidence={"signal_rate": src.signal_rate, "items_fetched": src.items_fetched},
                )
                report.paused.append(src.id)
                report.events.append(ev)
                if not dry_run:
                    src.status = "paused"
                    self.store.upsert_source(src)
                    self.store.log_event(ev)

    def _evaluate_and_discover_with_llm(
        self,
        *,
        candidates: list[WatchlistSource],
        mined_preview: list[MinedCandidate],
        top_titles: list[str],
        recurring_authors: list[str],
        allow_discovery: bool,
    ) -> tuple[list[CandidateEvalDecision], list[DiscoveryProposal], str]:
        """Ask the active AI model to vet mined candidates & suggest verifiable frontier robotics/AI sources."""
        all_cands_payload = [
            {
                "source_id": c.id,
                "name": c.name,
                "kind": c.kind,
                "url": c.url,
                "handle": c.handle,
                "discovered_from": c.discovered_from,
                "notes": c.notes,
            }
            for c in candidates[:25]
        ] + [
            {
                "source_id": m.id,
                "name": m.name,
                "kind": m.kind,
                "url": m.url,
                "handle": m.handle,
                "discovered_from": m.discovered_from,
                "notes": m.notes,
            }
            for m in mined_preview[:15]
        ]

        if getattr(self.llm, "provider", "heuristic") == "heuristic":
            return self._heuristic_eval(candidates), [], "LLM provider is heuristic; skipped AI frontier discovery."

        active_summary = [
            f"{s.id} ({s.kind}: {s.handle or s.url})"
            for s in self.store.list_sources(status="active")
            if not s.kind.startswith("bluesky_")
        ][:60]

        live_interests = self.research_interests
        live_target_topics = list(self.policy.target_topics)
        if self.interest_profile_store is not None:
            try:
                rendered = self.interest_profile_store.render_interests_prompt()
                if rendered:
                    live_interests = rendered
                active_focus = self.interest_profile_store.list_topics(active_only=True)
                if active_focus:
                    live_target_topics = list(
                        dict.fromkeys([t.name for t in active_focus] + live_target_topics)
                    )
            except Exception as exc:
                logger.warning("Failed reading live InterestProfileStore in WatchlistEvolver: %s", exc)

        prompt = f"""You are PaperFlow's Self-Evolving Watchlist Curator for frontier Robotics & AI research.
Your job has two parts:
1. Evaluate each candidate source mined from recent high-scoring papers/blogs.
2. {"Propose up to " + str(self.policy.max_new_discoveries_per_run) + " NEW, REAL, VERIFIABLE frontier robotics/AI blogs, GitHub release Atom feeds, or X handles NOT already in the active watchlist." if allow_discovery else "Do not propose new discoveries (return empty list)."}

User Research Focus:
{live_interests}

Target Topics (choose tags from this taxonomy):
{", ".join(live_target_topics)}

Recently High-Scoring / Starred Papers & Blogs:
{chr(10).join(top_titles[:20]) or "(No recent items yet)"}

Recurring Authors Across High-Scoring Papers:
{", ".join(recurring_authors) or "(None yet)"}

Already Active Watchlist (DO NOT duplicate these):
{chr(10).join(active_summary)}

Candidate Sources to Evaluate:
{json.dumps(all_cands_payload, ensure_ascii=False, indent=2)}

STRICT RULES:
- Only approve or propose REAL, publicly accessible URLs/handles (official RSS/Atom, clean lab blog index, GitHub releases.atom, real researcher X handles).
- Never invent fake URLs or suggest scraping/CAPTCHA-bypassing mirrors.
- Return STRICT JSON matching this exact schema (no markdown commentary outside JSON):
{{
  "candidate_decisions": [
    {{
      "source_id": "string matching input source_id",
      "decision": "approve" | "watch" | "reject",
      "confidence": 0.0 to 1.0,
      "topics": ["VLA", "WAM", "..."],
      "rationale": "Concise 1-sentence reason"
    }}
  ],
  "new_discoveries": [
    {{
      "id": "lowercase_snake_id",
      "name": "Human readable source name",
      "kind": "rss" | "web_index" | "x_account" | "x_topic" | "github_org" | "newsletter",
      "url": "https://...",
      "handle": "handle or owner/repo or query (empty if blog)",
      "link_pattern": "/blog/ or null",
      "topics": ["VLA", "..."],
      "confidence": 0.0 to 1.0,
      "rationale": "Why this source adds high signal for the user's evolving topics"
    }}
  ]
}}
"""
        try:
            raw = self.llm.generate_text(
                prompt,
                tier="tier2",
                response_mime_type="application/json",
            )
            data = _extract_json_block(raw)
            decisions = [
                CandidateEvalDecision.model_validate(d)
                for d in data.get("candidate_decisions", [])
            ]
            proposals: list[DiscoveryProposal] = []
            for p in data.get("new_discoveries", []):
                if not isinstance(p, dict):
                    continue
                p_kind = str(p.get("kind", "")).lower()
                p_url = str(p.get("url", "")).lower()
                if p_kind.startswith("bluesky") or "bsky.app" in p_url or "bsky.social" in p_url:
                    continue
                proposals.append(DiscoveryProposal.model_validate(p))
            return decisions, proposals, ""
        except Exception as exc:
            logger.warning("AI watchlist evolution failed (%s); using heuristic candidate vetting.", exc)
            return self._heuristic_eval(candidates), [], f"AI evolution fallback: {exc}"

    def _heuristic_eval(self, candidates: list[WatchlistSource]) -> list[CandidateEvalDecision]:
        """Deterministic zero-LLM vetting based on robotics/AI keyword affinity & mention counts."""
        kws = {
            "vla", "robot", "humanoid", "dexterous", "mujoco", "isaac", "sim2real",
            "real2sim", "world", "cosmos", "lerobot", "openpi", "manipulation", "embodied",
            "genesis", "groot", "ego", "diffusion", "agent",
        }
        out: list[CandidateEvalDecision] = []
        for c in candidates:
            hay = f"{c.name} {c.url} {c.handle} {c.notes}".lower()
            hits = [k for k in kws if k in hay]
            mentions_m = re.search(r"(\d+)\s+high-scoring", c.notes)
            mentions = int(mentions_m.group(1)) if mentions_m else 1
            conf = min(0.95, 0.55 + 0.12 * len(hits) + 0.08 * min(mentions, 3))
            decision: Literal["approve", "watch", "reject"] = (
                "approve" if conf >= self.policy.promote_confidence_threshold else ("watch" if hits else "reject")
            )
            out.append(
                CandidateEvalDecision(
                    source_id=c.id,
                    decision=decision,
                    confidence=round(conf, 2),
                    topics=[t for t in self.policy.target_topics if t.lower() in hay][:4],
                    rationale=f"Heuristic match ({len(hits)} keywords, {mentions} citations).",
                )
            )
        return out


# ---------------------------------------------------------------------------
# Standalone CLI (also directly wired into `paperflow watchlist ...`)
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PaperFlow Self-Evolving Watchlist CLI")
    parser.add_argument("--db", default="./data/paperflow.db", help="Path to SQLite database")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_seed = sub.add_parser("seed", help="Seed watchlist from YAML")
    p_seed.add_argument("yaml_path", help="Path to WATCHLIST_SEED.yaml")
    p_seed.add_argument("--overwrite", action="store_true")

    p_list = sub.add_parser("list", help="List watchlist sources")
    p_list.add_argument("--status", default=None)
    p_list.add_argument("--kind", default=None)
    p_list.add_argument("--topic", default=None)

    p_evolve = sub.add_parser("evolve", help="Run one self-evolution cycle")
    p_evolve.add_argument("--dry-run", action="store_true")
    p_evolve.add_argument("--no-health", action="store_true")
    p_evolve.add_argument("--no-llm-discovery", action="store_true")

    p_log = sub.add_parser("log", help="Show watchlist evolution audit log")
    p_log.add_argument("--limit", type=int, default=30)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    store = WatchlistStore(Path(args.db))

    if args.cmd == "seed":
        ins, skp = store.seed_from_yaml(Path(args.yaml_path), overwrite=args.overwrite)
        print(json.dumps({"inserted": ins, "skipped": skp}, indent=2))
        return 0

    if args.cmd == "list":
        rows = store.list_sources(status=args.status, kind=args.kind, topic=args.topic)
        print(json.dumps([r.model_dump() for r in rows], ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "evolve":
        evolver = WatchlistEvolver(store)
        rep = evolver.evolve(
            dry_run=args.dry_run,
            run_health_audit=not args.no_health,
            run_llm_discovery=not args.no_llm_discovery,
        )
        print(rep.model_dump_json(indent=2))
        return 0

    if args.cmd == "log":
        events = store.list_evolution_log(limit=args.limit)
        print(json.dumps([e.model_dump() for e in events], ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
