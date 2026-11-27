from __future__ import annotations

import inspect
import logging
import sqlite3
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Protocol, Union, runtime_checkable

import yaml
from pydantic import BaseModel, Field

from paperflow.config import Settings
from paperflow.llm.client import LLMClient
from paperflow.models import ResearchItem, utc_now_iso
from paperflow.pipeline.deep_read import DeepReader
from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)

# Priority tiers (higher value runs first; ties broken by live relevance_score DESC)
PRIORITY_MANUAL = 100
PRIORITY_RECOVERY = 50
PRIORITY_MANUAL_URL = 35
PRIORITY_NEW_INGEST = 20
PRIORITY_CATCHUP = 10

PAUSE_META_KEY = "auto_deep_read_paused"
PAUSE_REASON_META_KEY = "auto_deep_read_pause_reason"
HISTORY_RETENTION_LIMIT = 500

QUEUE_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 30000;

CREATE TABLE IF NOT EXISTS meta_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deep_read_queue (
    item_id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 20,
    score_snapshot REAL NOT NULL DEFAULT 0.0,
    use_heavy_model INTEGER NOT NULL DEFAULT 0,
    force_deep_read INTEGER NOT NULL DEFAULT 0,
    generate_diagram INTEGER NOT NULL DEFAULT 1,
    force_diagram INTEGER NOT NULL DEFAULT 0,
    deep_read_status TEXT NOT NULL DEFAULT 'pending',
    diagram_status TEXT NOT NULL DEFAULT 'pending',
    current_stage TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT,
    worker_id TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    enqueued_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drq_dispatch
    ON deep_read_queue(status, next_attempt_at, priority DESC, score_snapshot DESC, enqueued_at ASC);

CREATE INDEX IF NOT EXISTS idx_drq_updated
    ON deep_read_queue(updated_at DESC);

CREATE TABLE IF NOT EXISTS deep_read_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    source_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    use_heavy_model INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 1,
    duration_sec REAL NOT NULL DEFAULT 0.0,
    error TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_drh_finished
    ON deep_read_history(finished_at DESC);

CREATE INDEX IF NOT EXISTS idx_drh_status_finished
    ON deep_read_history(status, finished_at DESC);
"""


class QueuePausedError(RuntimeError):
    """Raised when a synchronous queue call cannot proceed because the queue is paused."""


@runtime_checkable
class DiagramGeneratorProtocol(Protocol):
    """Optional Task 1 diagram generator contract plugged into DeepReadWorker."""

    def generate_for_item(self, item: ResearchItem, *, force: bool = False) -> Any: ...


DiagramHook = Union[Callable[..., Any], DiagramGeneratorProtocol]
HasDiagramCheck = Callable[[ResearchItem], bool]
CompletionCallback = Callable[[ResearchItem, dict[str, Any]], None]


class DeepReadQueueConfig(BaseModel):
    """Configuration for the background on-demand Gemini 4 deep-reading & diagram queue."""

    enabled: bool = True
    concurrency: int = Field(default=1, ge=1, le=2)
    auto_enqueue_new: bool = False
    min_score: float = Field(default=0.0, ge=0.0, le=10.0)
    catch_up_on_start: bool = False
    catch_up_include_failed: bool = False
    catch_up_include_missing_diagrams: bool = True
    startup_delay_sec: float = Field(default=8.0, ge=0.0)
    pacing_delay_sec: float = Field(default=15.0, ge=0.0)
    max_per_hour: int = Field(default=30, ge=1)
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_base_delay_sec: float = Field(default=60.0, ge=5.0)
    retry_max_delay_sec: float = Field(default=1800.0, ge=30.0)
    rate_limit_backoff_sec: float = Field(default=180.0, ge=15.0)
    idle_poll_sec: float = Field(default=5.0, ge=1.0)
    auto_diagram: bool = True
    persist_pause_state: bool = True
    skip_pacing_for_manual: bool = True

    @classmethod
    def from_settings(cls, settings: Settings) -> DeepReadQueueConfig:
        """Load from settings.config.deep_read_queue if wired, else config.yaml or defaults."""
        cfg_obj = getattr(settings.config, "deep_read_queue", None)
        if isinstance(cfg_obj, cls):
            return cfg_obj
        if isinstance(cfg_obj, BaseModel):
            return cls.model_validate(cfg_obj.model_dump())
        if isinstance(cfg_obj, dict):
            return cls.model_validate(cfg_obj)

        # Fallback: read raw section from config.yaml if config.py hasn't been updated yet
        config_path = getattr(settings, "config_path", None)
        if config_path and Path(config_path).exists():
            try:
                raw = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
                section = raw.get("deep_read_queue")
                if isinstance(section, dict):
                    return cls.model_validate(section)
            except Exception as exc:
                logger.warning("Failed to load deep_read_queue from %s: %s", config_path, exc)
        return cls()


@dataclass
class _ClaimedJob:
    item_id: str
    priority: int
    score_snapshot: float
    use_heavy_model: bool
    force_deep_read: bool
    generate_diagram: bool
    force_diagram: bool
    deep_read_status: str
    diagram_status: str
    attempts: int
    max_retries: int
    enqueued_at: str
    title: str = ""
    source_name: str = ""
    relevance_score: float = 0.0


@dataclass
class _ActiveJob:
    item_id: str
    title: str
    source_name: str
    relevance_score: float
    priority: int
    stage: str
    use_heavy_model: bool
    worker_id: str
    started_at: str
    started_mono: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "title": self.title,
            "source_name": self.source_name,
            "relevance_score": round(self.relevance_score, 2),
            "priority": self.priority,
            "stage": self.stage,
            "use_heavy_model": self.use_heavy_model,
            "worker_id": self.worker_id,
            "started_at": self.started_at,
            "elapsed_sec": round(max(0.0, time.monotonic() - self.started_mono), 1),
        }


@dataclass
class _Waiter:
    event: threading.Event = field(default_factory=threading.Event)
    status: str = ""
    error: Exception | None = None


def _iso_after(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _parse_iso_epoch(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _classify_error(exc: Exception) -> str:
    """Classify worker exceptions into permanent | auth | rate_limit | transient."""
    if isinstance(exc, ValueError):
        return "permanent"

    msg = str(exc).lower()
    auth_markers = (
        "authentication",
        "api_key",
        "api key",
        "invalid_api_key",
        "unauthorized",
        "no authenticated llm provider",
        "not logged in",
        "login required",
        "credentials",
        "permission denied",
        "401 ",
        "403 ",
    )
    if any(m in msg for m in auth_markers):
        return "auth"

    rate_markers = (
        "429",
        "rate limit",
        "rate_limit",
        "quota",
        "resource_exhausted",
        "too many requests",
        "overloaded",
        "503",
        "service unavailable",
        "temporarily unavailable",
    )
    if any(m in msg for m in rate_markers):
        return "rate_limit"

    return "transient"


class DeepReadWorker:
    """SQLite-backed, thread-safe background queue for Gemini 4 deep reading + diagrams.

    Key design guarantees:
    - Runs on 1-2 dedicated daemon threads so FastAPI HTTP endpoints and DailyPipeline never block.
    - Persists queue state, crash recovery, and rate-limit history inside PaperFlow's WAL SQLite DB.
    - Prioritizes manual clicks (`PRIORITY_MANUAL=100`) > crash recovery (`50`) > manual URL (`35`)
      > new daily ingest (`20`) > historical catch-up (`10`), ordered live by `items.relevance_score DESC`.
    - Supports both single-pass and chained two-stage execution (Tier-2 deep summary + Task 1 diagrams)
      with per-stage checkpointing so diagram failures never discard a completed deep summary.
    """

    def __init__(
        self,
        settings: Settings,
        repo: SQLiteRepository,
        deep_reader: DeepReader,
        llm: LLMClient | None = None,
        *,
        config: DeepReadQueueConfig | None = None,
        diagram_hook: DiagramHook | None = None,
        has_diagram_check: HasDiagramCheck | None = None,
        on_complete: CompletionCallback | None = None,
        index_lock: threading.RLock | None = None,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.deep_reader = deep_reader
        self.llm = llm or deep_reader.llm
        self.config = config or DeepReadQueueConfig.from_settings(settings)
        self.db_path: Path = repo.db_path

        self._diagram_hook: DiagramHook | None = diagram_hook
        self._has_diagram_check: HasDiagramCheck | None = has_diagram_check
        self._completion_callbacks: list[CompletionCallback] = [on_complete] if on_complete else []
        self._index_lock: threading.RLock | None = index_lock

        # Lock hierarchy (strictly non-nested to prevent deadlocks):
        # 1. _rate_lock (may run fast SQLite claim inside; never acquires _cond/_active_lock/_waiters_lock)
        # 2. _cond (leaf lock for lifecycle, pause state, worker wakeup)
        # 3. _active_lock (leaf lock for in-flight active job status)
        # 4. _waiters_lock (leaf lock for synchronous enqueue_and_wait callers)
        self._cond = threading.Condition(threading.RLock())
        self._rate_lock = threading.RLock()
        self._active_lock = threading.RLock()
        self._waiters_lock = threading.RLock()

        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._started = False
        self._started_at: str | None = None
        self._catchup_done = False
        self._last_recovery: dict[str, int] = {}

        self._paused = False
        self._pause_reason = ""

        self._dispatch_timestamps: deque[float] = deque()
        self._last_finished_epoch: float = 0.0
        self._global_backoff_until: float = 0.0

        self._active_jobs: dict[str, _ActiveJob] = {}
        self._waiters: dict[str, list[_Waiter]] = {}

        self._init_schema()
        self._load_persisted_state()
        self._seed_rate_window()

    # ------------------------------------------------------------------
    # SQLite connection & schema helpers
    # ------------------------------------------------------------------

    @contextmanager
    def _connect(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """Short-lived WAL connection; use `immediate=True` for atomic write/claim transactions."""
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.executescript(QUEUE_SCHEMA_SQL)
            conn.commit()
        finally:
            conn.close()

    def _meta_get(self, key: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta_kv WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def _meta_set(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self._connect(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO meta_kv (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    def _load_persisted_state(self) -> None:
        if not self.config.persist_pause_state:
            return
        paused_raw = self._meta_get(PAUSE_META_KEY)
        reason_raw = self._meta_get(PAUSE_REASON_META_KEY) or ""
        with self._cond:
            self._paused = paused_raw == "1"
            self._pause_reason = reason_raw if self._paused else ""

    def _seed_rate_window(self) -> None:
        """Restore the last 60 minutes of LLM runs from SQLite so restarts respect max_per_hour."""
        cutoff_iso = _iso_after(-3600.0)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT finished_at FROM deep_read_history
                WHERE finished_at >= ? AND status IN ('done', 'failed')
                ORDER BY finished_at ASC
                """,
                (cutoff_iso,),
            ).fetchall()
        now_epoch = time.time()
        with self._rate_lock:
            self._dispatch_timestamps.clear()
            for row in rows:
                ep = _parse_iso_epoch(row["finished_at"])
                if ep is not None and ep >= now_epoch - 3600.0:
                    self._dispatch_timestamps.append(ep)
            if self._dispatch_timestamps:
                self._last_finished_epoch = self._dispatch_timestamps[-1]

    # ------------------------------------------------------------------
    # Hooks & lifecycle
    # ------------------------------------------------------------------

    def set_diagram_hook(
        self,
        hook: DiagramHook | None,
        *,
        has_diagram_check: HasDiagramCheck | None = None,
    ) -> None:
        """Attach or replace the Task 1 automatic diagram generator hook at runtime."""
        self._diagram_hook = hook
        if has_diagram_check is not None:
            self._has_diagram_check = has_diagram_check

    def add_completion_callback(self, callback: CompletionCallback) -> None:
        self._completion_callbacks.append(callback)

    def start(self) -> dict[str, Any]:
        """Recover stuck items and start background daemon worker threads (idempotent)."""
        if not self.config.enabled:
            logger.info("DeepReadWorker is disabled in config.")
            return self.status()

        with self._cond:
            if self._started:
                return self.status()
            self._stop_event.clear()
            self._started = True
            self._started_at = utc_now_iso()

        # Perform fast synchronous crash recovery before workers begin claiming jobs
        self._last_recovery = self.recover_stuck_items()
        if any(self._last_recovery.values()):
            logger.info("DeepReadWorker startup recovery: %s", self._last_recovery)

        with self._cond:
            self._threads = []
            for idx in range(self.config.concurrency):
                worker_id = f"worker-{idx}"
                t = threading.Thread(
                    target=self._worker_loop,
                    args=(worker_id, idx == 0),
                    name=f"paperflow-deepread-{idx}",
                    daemon=True,
                )
                t.start()
                self._threads.append(t)

        logger.info(
            "DeepReadWorker started (concurrency=%d, min_score=%.1f, max_per_hour=%d, pacing=%.1fs, paused=%s)",
            self.config.concurrency,
            self.config.min_score,
            self.config.max_per_hour,
            self.config.pacing_delay_sec,
            self._paused,
        )
        return self.status()

    def stop(self, *, wait: bool = True, timeout: float = 5.0) -> None:
        """Signal worker threads to exit gracefully."""
        with self._cond:
            if not self._started:
                return
            self._stop_event.set()
            self._started = False
            threads = list(self._threads)
            self._cond.notify_all()

        if wait and threads:
            deadline = time.monotonic() + max(0.1, timeout)
            for t in threads:
                remaining = max(0.05, deadline - time.monotonic())
                t.join(timeout=remaining)

        with self._cond:
            self._threads = [t for t in self._threads if t.is_alive()]

        self._fail_all_waiters(RuntimeError("DeepReadWorker stopped before job completed."))
        logger.info("DeepReadWorker stopped.")

    def _wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    # ------------------------------------------------------------------
    # Crash recovery & queue mutations
    # ------------------------------------------------------------------

    def recover_stuck_items(self) -> dict[str, int]:
        """Reset interrupted `running` queue jobs and stuck `items.tier2_status = 'pending'` rows."""
        now = utc_now_iso()
        reset_running = 0
        reset_pending_items = 0
        requeued_items = 0

        with self._connect(immediate=True) as conn:
            # 1. Reset any queue entries left in 'running' state by an unclean restart
            cur = conn.execute(
                """
                UPDATE deep_read_queue
                SET status = 'queued',
                    priority = CASE WHEN priority < ? THEN ? ELSE priority END,
                    deep_read_status = CASE WHEN deep_read_status = 'running' THEN 'pending' ELSE deep_read_status END,
                    diagram_status = CASE WHEN diagram_status = 'running' THEN 'pending' ELSE diagram_status END,
                    current_stage = 'queued',
                    worker_id = '',
                    started_at = NULL,
                    next_attempt_at = NULL,
                    last_error = 'Recovered after server restart',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (PRIORITY_RECOVERY, PRIORITY_RECOVERY, now),
            )
            reset_running = cur.rowcount

            # 2. Reset any items stuck with tier2_status='pending' (including non-queue crashes)
            pending_rows = conn.execute(
                "SELECT id, relevance_score FROM items WHERE tier2_status = 'pending'"
            ).fetchall()
            reset_pending_items = len(pending_rows)

            if pending_rows:
                conn.execute(
                    "UPDATE items SET tier2_status = 'none', updated_at = ? WHERE tier2_status = 'pending'",
                    (now,),
                )
                for row in pending_rows:
                    item_id = row["id"]
                    score = float(row["relevance_score"] or 0.0)
                    existing = conn.execute(
                        "SELECT status FROM deep_read_queue WHERE item_id = ?",
                        (item_id,),
                    ).fetchone()
                    if existing and existing["status"] == "queued":
                        conn.execute(
                            """
                            UPDATE deep_read_queue
                            SET priority = MAX(priority, ?),
                                deep_read_status = 'pending',
                                next_attempt_at = NULL,
                                updated_at = ?
                            WHERE item_id = ?
                            """,
                            (PRIORITY_RECOVERY, now, item_id),
                        )
                    elif self.config.catch_up_on_start:
                        diag_status = "pending" if (self.config.auto_diagram and self._diagram_hook is not None) else "skipped"
                        conn.execute(
                            """
                            INSERT INTO deep_read_queue (
                                item_id, status, priority, score_snapshot, use_heavy_model,
                                force_deep_read, generate_diagram, force_diagram,
                                deep_read_status, diagram_status, current_stage,
                                attempts, max_retries, next_attempt_at, worker_id, last_error,
                                enqueued_at, started_at, finished_at, updated_at
                            ) VALUES (?, 'queued', ?, ?, 0, 0, ?, 0, 'pending', ?, 'queued', 0, ?, NULL, '', 'Recovered stuck pending item', ?, NULL, NULL, ?)
                            ON CONFLICT(item_id) DO UPDATE SET
                                status = 'queued',
                                priority = MAX(deep_read_queue.priority, excluded.priority),
                                score_snapshot = excluded.score_snapshot,
                                deep_read_status = 'pending',
                                diagram_status = excluded.diagram_status,
                                current_stage = 'queued',
                                next_attempt_at = NULL,
                                worker_id = '',
                                started_at = NULL,
                                finished_at = NULL,
                                last_error = excluded.last_error,
                                updated_at = excluded.updated_at
                            """,
                            (
                                item_id,
                                PRIORITY_RECOVERY,
                                score,
                                1 if self.config.auto_diagram else 0,
                                diag_status,
                                self.config.max_retries,
                                now,
                                now,
                            ),
                        )
                        requeued_items += 1

        return {
            "reset_running_jobs": reset_running,
            "reset_pending_items": reset_pending_items,
            "requeued_items": requeued_items,
        }

    def enqueue(
        self,
        item_id: str,
        *,
        priority: int = PRIORITY_NEW_INGEST,
        use_heavy_model: bool = False,
        generate_diagram: bool | None = None,
        force: bool = False,
        force_diagram: bool = False,
        bump_if_exists: bool = True,
    ) -> dict[str, Any]:
        """Enqueue a paper/blog for background deep reading (+ optional diagram generation)."""
        item = self.repo.get_item(item_id)
        if not item:
            raise ValueError(f"Item not found: {item_id}")

        want_diagram = self.config.auto_diagram if generate_diagram is None else bool(generate_diagram)
        needs_deep_read = bool(force or item.tier2_status != "done" or not item.deep_summary_md.strip())
        needs_diagram = bool(
            want_diagram
            and self._diagram_hook is not None
            and (force or force_diagram or not self._has_diagram(item))
        )

        if not needs_deep_read and not needs_diagram:
            return {
                "item_id": item_id,
                "action": "already_done",
                "status": "done",
                "priority": priority,
                "position": None,
            }

        now = utc_now_iso()
        dr_stage = "pending" if needs_deep_read else "skipped"
        dg_stage = "pending" if needs_diagram else "skipped"

        with self._connect(immediate=True) as conn:
            existing = conn.execute(
                "SELECT * FROM deep_read_queue WHERE item_id = ?",
                (item_id,),
            ).fetchone()

            if existing and existing["status"] == "running":
                action = "already_running"
                final_status = "running"
                final_priority = int(existing["priority"])
            elif existing and existing["status"] == "queued":
                if bump_if_exists:
                    new_priority = max(int(existing["priority"]), int(priority))
                    new_heavy = max(int(existing["use_heavy_model"]), 1 if use_heavy_model else 0)
                    new_force_dr = max(int(existing["force_deep_read"]), 1 if force else 0)
                    new_gen_dg = max(int(existing["generate_diagram"]), 1 if want_diagram else 0)
                    new_force_dg = max(int(existing["force_diagram"]), 1 if (force or force_diagram) else 0)
                    new_dr_stage = "pending" if (needs_deep_read or existing["deep_read_status"] == "pending") else existing["deep_read_status"]
                    new_dg_stage = "pending" if (needs_diagram or existing["diagram_status"] == "pending") else existing["diagram_status"]
                    clear_backoff = priority >= PRIORITY_MANUAL or force
                    conn.execute(
                        """
                        UPDATE deep_read_queue
                        SET priority = ?,
                            score_snapshot = ?,
                            use_heavy_model = ?,
                            force_deep_read = ?,
                            generate_diagram = ?,
                            force_diagram = ?,
                            deep_read_status = ?,
                            diagram_status = ?,
                            next_attempt_at = CASE WHEN ? THEN NULL ELSE next_attempt_at END,
                            updated_at = ?
                        WHERE item_id = ?
                        """,
                        (
                            new_priority,
                            float(item.relevance_score),
                            new_heavy,
                            new_force_dr,
                            new_gen_dg,
                            new_force_dg,
                            new_dr_stage,
                            new_dg_stage,
                            1 if clear_backoff else 0,
                            now,
                            item_id,
                        ),
                    )
                    action = "bumped" if new_priority > int(existing["priority"]) or clear_backoff else "already_queued"
                    final_priority = new_priority
                else:
                    action = "already_queued"
                    final_priority = int(existing["priority"])
                final_status = "queued"
            else:
                conn.execute(
                    """
                    INSERT INTO deep_read_queue (
                        item_id, status, priority, score_snapshot, use_heavy_model,
                        force_deep_read, generate_diagram, force_diagram,
                        deep_read_status, diagram_status, current_stage,
                        attempts, max_retries, next_attempt_at, worker_id, last_error,
                        enqueued_at, started_at, finished_at, updated_at
                    ) VALUES (?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, NULL, '', '', ?, NULL, NULL, ?)
                    ON CONFLICT(item_id) DO UPDATE SET
                        status = 'queued',
                        priority = excluded.priority,
                        score_snapshot = excluded.score_snapshot,
                        use_heavy_model = excluded.use_heavy_model,
                        force_deep_read = excluded.force_deep_read,
                        generate_diagram = excluded.generate_diagram,
                        force_diagram = excluded.force_diagram,
                        deep_read_status = excluded.deep_read_status,
                        diagram_status = excluded.diagram_status,
                        current_stage = 'queued',
                        attempts = 0,
                        max_retries = excluded.max_retries,
                        next_attempt_at = NULL,
                        worker_id = '',
                        last_error = '',
                        enqueued_at = excluded.enqueued_at,
                        started_at = NULL,
                        finished_at = NULL,
                        updated_at = excluded.updated_at
                    """,
                    (
                        item_id,
                        int(priority),
                        float(item.relevance_score),
                        1 if use_heavy_model else 0,
                        1 if force else 0,
                        1 if want_diagram else 0,
                        1 if (force or force_diagram) else 0,
                        dr_stage,
                        dg_stage,
                        self.config.max_retries,
                        now,
                        now,
                    ),
                )
                action = "enqueued"
                final_status = "queued"
                final_priority = int(priority)

            position = self._queue_position_locked(conn, item_id) if final_status == "queued" else None

        if action in ("enqueued", "bumped"):
            self._wake()

        return {
            "item_id": item_id,
            "action": action,
            "status": final_status,
            "priority": final_priority,
            "position": position,
            "stages": {"deep_read": dr_stage, "diagram": dg_stage},
        }

    def bump_priority(
        self,
        item_id: str,
        *,
        priority: int = PRIORITY_MANUAL,
        use_heavy_model: bool = False,
        force: bool = False,
        generate_diagram: bool | None = None,
    ) -> dict[str, Any]:
        """Jump an item straight to the front of the queue (manual user trigger)."""
        return self.enqueue(
            item_id,
            priority=priority,
            use_heavy_model=use_heavy_model,
            generate_diagram=generate_diagram,
            force=force,
            bump_if_exists=True,
        )

    def enqueue_and_wait(
        self,
        item_id: str,
        *,
        priority: int = PRIORITY_MANUAL,
        use_heavy_model: bool = False,
        force: bool = False,
        generate_diagram: bool | None = None,
        timeout: float = 300.0,
    ) -> ResearchItem:
        """Priority-bump an item and block until the worker finishes it (backwards-compatible sync mode)."""
        with self._cond:
            started = self._started
            paused = self._paused
            pause_reason = self._pause_reason

        if not started:
            # Worker threads not running (e.g., CLI or tests); execute directly via DeepReader + diagram hook
            return self._execute_inline(
                item_id,
                use_heavy_model=use_heavy_model,
                force=force,
                generate_diagram=generate_diagram,
            )

        if paused:
            detail = f": {pause_reason}" if pause_reason else ""
            raise QueuePausedError(f"Auto deep-read queue is paused{detail}. Resume it first.")

        waiter = _Waiter()
        with self._waiters_lock:
            self._waiters.setdefault(item_id, []).append(waiter)

        try:
            res = self.enqueue(
                item_id,
                priority=priority,
                use_heavy_model=use_heavy_model,
                generate_diagram=generate_diagram,
                force=force,
                bump_if_exists=True,
            )
            if res["action"] == "already_done":
                item = self.repo.get_item(item_id)
                if not item:
                    raise ValueError(f"Item not found: {item_id}")
                return item

            finished = waiter.event.wait(timeout=timeout)
            if not finished:
                raise TimeoutError(f"Timed out waiting ({timeout:.0f}s) for queued deep-read of {item_id}")
            if waiter.error is not None:
                raise waiter.error

            item = self.repo.get_item(item_id)
            if not item:
                raise ValueError(f"Item not found after processing: {item_id}")
            return item
        finally:
            with self._waiters_lock:
                lst = self._waiters.get(item_id)
                if lst and waiter in lst:
                    lst.remove(waiter)
                    if not lst:
                        self._waiters.pop(item_id, None)

    def enqueue_new_items(
        self,
        items: Iterable[ResearchItem],
        *,
        priority: int = PRIORITY_NEW_INGEST,
        min_score: float | None = None,
    ) -> dict[str, Any]:
        """Enqueue newly ingested items (highest relevance_score first) without blocking ingest."""
        if not self.config.enabled or not self.config.auto_enqueue_new:
            return {
                "enqueued": 0,
                "enqueued_ids": [],
                "already_queued": 0,
                "already_done": 0,
                "skipped_below_threshold": 0,
            }

        threshold = self.config.min_score if min_score is None else float(min_score)
        sorted_items = sorted(
            items,
            key=lambda x: (x.relevance_score, x.upvotes, x.published_at),
            reverse=True,
        )

        enqueued_ids: list[str] = []
        already_queued = 0
        already_done = 0
        skipped_threshold = 0

        for item in sorted_items:
            if item.relevance_score < threshold:
                skipped_threshold += 1
                continue
            try:
                res = self.enqueue(
                    item.id,
                    priority=priority,
                    bump_if_exists=False,
                )
            except ValueError:
                continue
            act = res["action"]
            if act == "enqueued":
                enqueued_ids.append(item.id)
            elif act in ("already_queued", "bumped", "already_running"):
                already_queued += 1
            elif act == "already_done":
                already_done += 1

        return {
            "enqueued": len(enqueued_ids),
            "enqueued_ids": enqueued_ids,
            "already_queued": already_queued,
            "already_done": already_done,
            "skipped_below_threshold": skipped_threshold,
        }

    def enqueue_unprocessed(
        self,
        *,
        min_score: float | None = None,
        include_failed: bool = False,
        include_missing_diagrams: bool | None = None,
        limit: int | None = None,
        force: bool = False,
        priority: int = PRIORITY_CATCHUP,
    ) -> dict[str, Any]:
        """Scan SQLite `items` and enqueue unprocessed papers (highest score first)."""
        threshold = self.config.min_score if min_score is None else float(min_score)
        check_diagrams = (
            self.config.catch_up_include_missing_diagrams
            if include_missing_diagrams is None
            else bool(include_missing_diagrams)
        )
        has_diag_hook = self.config.auto_diagram and self._diagram_hook is not None

        with self._connect() as conn:
            failed_q_ids = {
                r["item_id"]
                for r in conn.execute("SELECT item_id FROM deep_read_queue WHERE status = 'failed'").fetchall()
            }
            if force or (check_diagrams and has_diag_hook):
                rows = conn.execute(
                    """
                    SELECT id, tier2_status FROM items
                    WHERE relevance_score >= ?
                    ORDER BY relevance_score DESC, upvotes DESC, published_at DESC
                    """,
                    (threshold,),
                ).fetchall()
            else:
                statuses = ("none", "failed") if include_failed else ("none",)
                placeholders = ",".join("?" for _ in statuses)
                rows = conn.execute(
                    f"""
                    SELECT id, tier2_status FROM items
                    WHERE relevance_score >= ? AND tier2_status IN ({placeholders})
                    ORDER BY relevance_score DESC, upvotes DESC, published_at DESC
                    """,
                    (threshold, *statuses),
                ).fetchall()

        enqueued = 0
        already_queued = 0
        already_done = 0
        skipped = 0
        enqueued_ids: list[str] = []

        for row in rows:
            if limit is not None and enqueued >= limit:
                break
            item_id = row["id"]
            t2 = row["tier2_status"]
            if not force and not include_failed and (t2 == "failed" or item_id in failed_q_ids):
                skipped += 1
                continue
            if not force and t2 == "pending":
                skipped += 1
                continue

            try:
                res = self.enqueue(
                    item_id,
                    priority=priority,
                    force=force,
                    bump_if_exists=False,
                )
            except ValueError:
                skipped += 1
                continue

            act = res["action"]
            if act == "enqueued":
                enqueued += 1
                enqueued_ids.append(item_id)
            elif act in ("already_queued", "bumped", "already_running"):
                already_queued += 1
            elif act == "already_done":
                already_done += 1

        return {
            "enqueued": enqueued,
            "enqueued_ids": enqueued_ids[:50],
            "already_queued": already_queued,
            "already_done": already_done,
            "skipped": skipped,
            "min_score": threshold,
            "include_failed": include_failed,
        }

    def cancel_item(self, item_id: str) -> dict[str, Any]:
        """Cancel a queued item (does not interrupt an already-running LLM call)."""
        now = utc_now_iso()
        with self._connect(immediate=True) as conn:
            row = conn.execute(
                "SELECT status FROM deep_read_queue WHERE item_id = ?",
                (item_id,),
            ).fetchone()
            if not row:
                return {"item_id": item_id, "cancelled": False, "reason": "not_in_queue"}
            if row["status"] == "running":
                return {"item_id": item_id, "cancelled": False, "reason": "currently_running"}
            if row["status"] != "queued":
                return {"item_id": item_id, "cancelled": False, "reason": f"status_is_{row['status']}"}

            conn.execute(
                """
                UPDATE deep_read_queue
                SET status = 'cancelled',
                    current_stage = 'cancelled',
                    finished_at = ?,
                    updated_at = ?
                WHERE item_id = ? AND status = 'queued'
                """,
                (now, now, item_id),
            )

        self._notify_waiters(item_id, status="cancelled", error=RuntimeError(f"Queued job cancelled: {item_id}"))
        return {"item_id": item_id, "cancelled": True}

    def clear_pending(self, *, reason: str = "Cleared pending queue") -> dict[str, Any]:
        """Cancel all `queued` jobs in `deep_read_queue` while leaving running jobs and done history intact."""
        now = utc_now_iso()
        clean_reason = (reason or "Cleared pending queue").strip()[:500]
        with self._connect(immediate=True) as conn:
            rows = conn.execute(
                "SELECT item_id FROM deep_read_queue WHERE status = 'queued'"
            ).fetchall()
            cleared_ids = [str(r["item_id"]) for r in rows]
            if cleared_ids:
                conn.execute(
                    """
                    UPDATE items
                    SET tier2_status = 'none',
                        updated_at = ?
                    WHERE tier2_status = 'pending'
                      AND id IN (SELECT item_id FROM deep_read_queue WHERE status = 'queued')
                    """,
                    (now,),
                )
                conn.execute(
                    """
                    UPDATE deep_read_queue
                    SET status = 'cancelled',
                        current_stage = 'cancelled',
                        next_attempt_at = NULL,
                        last_error = ?,
                        finished_at = ?,
                        updated_at = ?
                    WHERE status = 'queued'
                    """,
                    (clean_reason, now, now),
                )

        for item_id in cleared_ids:
            self._notify_waiters(item_id, status="cancelled", error=RuntimeError(f"Queued job cancelled: {item_id}"))

        logger.info("DeepReadWorker cleared %d pending queued jobs.", len(cleared_ids))
        return {
            "cleared": len(cleared_ids),
            "cleared_ids": cleared_ids[:100],
            "status": self.status(),
        }

    # ------------------------------------------------------------------
    # Pause / Resume / Status controls
    # ------------------------------------------------------------------

    def pause(self, reason: str = "Paused by user") -> dict[str, Any]:
        """Pause background dispatch (any currently running paper finishes cleanly)."""
        clean_reason = (reason or "Paused by user").strip()
        if self.config.persist_pause_state:
            self._meta_set(PAUSE_META_KEY, "1")
            self._meta_set(PAUSE_REASON_META_KEY, clean_reason)
        with self._cond:
            self._paused = True
            self._pause_reason = clean_reason
            self._cond.notify_all()
        logger.info("DeepReadWorker paused: %s", clean_reason)
        return self.status()

    def resume(self, *, clear_backoff: bool = True) -> dict[str, Any]:
        """Resume background dispatch and wake worker threads immediately."""
        if self.config.persist_pause_state:
            self._meta_set(PAUSE_META_KEY, "0")
            self._meta_set(PAUSE_REASON_META_KEY, "")
        if clear_backoff:
            with self._rate_lock:
                self._global_backoff_until = 0.0
        with self._cond:
            self._paused = False
            self._pause_reason = ""
            self._cond.notify_all()
        logger.info("DeepReadWorker resumed.")
        return self.status()

    def status(self) -> dict[str, Any]:
        """Return a thread-safe, UI-ready snapshot of queue health, active jobs, quota, and errors."""
        now_epoch = time.time()
        now_iso = utc_now_iso()

        with self._cond:
            started = self._started
            started_at = self._started_at
            paused = self._paused
            pause_reason = self._pause_reason

        with self._active_lock:
            active_items = [job.to_dict() for job in self._active_jobs.values()]

        with self._rate_lock:
            self._prune_rate_window_locked(now_epoch)
            used_last_hour = len(self._dispatch_timestamps)
            remaining_hour = max(0, self.config.max_per_hour - used_last_hour)
            oldest_ts = self._dispatch_timestamps[0] if self._dispatch_timestamps else None
            backoff_until = self._global_backoff_until

        rate_limited = used_last_hour >= self.config.max_per_hour or now_epoch < backoff_until
        next_slot_epoch: float | None = None
        if used_last_hour >= self.config.max_per_hour and oldest_ts is not None:
            next_slot_epoch = oldest_ts + 3600.0
        if now_epoch < backoff_until:
            next_slot_epoch = max(next_slot_epoch or 0.0, backoff_until)
        next_slot_at = (
            datetime.fromtimestamp(next_slot_epoch, tz=timezone.utc).isoformat()
            if next_slot_epoch is not None and next_slot_epoch > now_epoch
            else None
        )
        global_backoff_iso = (
            datetime.fromtimestamp(backoff_until, tz=timezone.utc).isoformat()
            if backoff_until > now_epoch
            else None
        )

        with self._connect() as conn:
            status_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM deep_read_queue GROUP BY status"
            ).fetchall()
            q_counts = {r["status"]: int(r["cnt"]) for r in status_rows}

            unprocessed_db = int(
                conn.execute("SELECT COUNT(*) FROM items WHERE tier2_status = 'none'").fetchone()[0]
            )
            deep_done_db = int(
                conn.execute("SELECT COUNT(*) FROM items WHERE tier2_status = 'done'").fetchone()[0]
            )
            total_items_db = int(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0])

            upcoming_rows = conn.execute(
                """
                SELECT q.item_id, q.priority, q.score_snapshot, q.use_heavy_model,
                       q.deep_read_status, q.diagram_status, q.attempts,
                       q.next_attempt_at, q.enqueued_at,
                       i.title, i.source_name, i.relevance_score
                FROM deep_read_queue q
                LEFT JOIN items i ON i.id = q.item_id
                WHERE q.status = 'queued'
                ORDER BY
                    q.priority DESC,
                    COALESCE(i.relevance_score, q.score_snapshot) DESC,
                    COALESCE(i.upvotes, 0) DESC,
                    COALESCE(i.published_at, '') DESC,
                    q.enqueued_at ASC
                LIMIT 8
                """
            ).fetchall()

            queued_id_rows = conn.execute(
                """
                SELECT q.item_id
                FROM deep_read_queue q
                LEFT JOIN items i ON i.id = q.item_id
                WHERE q.status = 'queued'
                ORDER BY
                    q.priority DESC,
                    COALESCE(i.relevance_score, q.score_snapshot) DESC,
                    COALESCE(i.upvotes, 0) DESC,
                    COALESCE(i.published_at, '') DESC,
                    q.enqueued_at ASC
                LIMIT 200
                """
            ).fetchall()

            recent_done_rows = conn.execute(
                """
                SELECT item_id, title, source_name, stage, duration_sec, finished_at
                FROM deep_read_history
                WHERE status = 'done'
                ORDER BY id DESC
                LIMIT 5
                """
            ).fetchall()

            recent_err_rows = conn.execute(
                """
                SELECT item_id, title, source_name, stage, attempts, error, finished_at
                FROM deep_read_history
                WHERE status = 'failed'
                ORDER BY id DESC
                LIMIT 10
                """
            ).fetchall()

            avg_row = conn.execute(
                """
                SELECT AVG(duration_sec) AS avg_dur FROM (
                    SELECT duration_sec FROM deep_read_history
                    WHERE status = 'done' AND duration_sec > 0
                    ORDER BY id DESC
                    LIMIT 20
                )
                """
            ).fetchone()

        queued_cnt = q_counts.get("queued", 0)
        running_cnt = len(active_items) or q_counts.get("running", 0)
        done_cnt = q_counts.get("done", 0)
        failed_cnt = q_counts.get("failed", 0)
        pending_total = queued_cnt + running_cnt

        provider_ready = self._is_provider_ready()
        if not started:
            state = "stopped"
        elif paused:
            state = "paused"
        elif not provider_ready:
            state = "waiting_provider"
        elif active_items:
            state = "running"
        elif rate_limited and queued_cnt > 0:
            state = "rate_limited"
        elif queued_cnt > 0:
            state = "running"
        else:
            state = "idle"

        avg_dur = round(float(avg_row["avg_dur"]), 1) if (avg_row and avg_row["avg_dur"]) else None
        eta_sec: int | None = None
        if avg_dur is not None and pending_total > 0:
            effective_per_item = (avg_dur + self.config.pacing_delay_sec) / max(1, self.config.concurrency)
            eta_sec = int(round(effective_per_item * pending_total))

        return {
            "enabled": self.config.enabled,
            "state": state,
            "running": state == "running",
            "paused": paused,
            "pause_reason": pause_reason,
            "llm_provider": self.llm.provider,
            "provider_ready": provider_ready,
            "diagram_hook_attached": self._diagram_hook is not None,
            "concurrency": self.config.concurrency,
            "active_count": len(active_items),
            "active_item": active_items[0] if active_items else None,
            "active_items": active_items,
            "pending_count": pending_total,
            "completed_count": done_cnt,
            "failed_count": failed_cnt,
            "counts": {
                "queued": queued_cnt,
                "running": running_cnt,
                "done": done_cnt,
                "failed": failed_cnt,
                "pending_total": pending_total,
                "unprocessed_in_db": unprocessed_db,
                "deep_summarized_total": deep_done_db,
                "library_total": total_items_db,
            },
            "rate_limit": {
                "max_per_hour": self.config.max_per_hour,
                "used_last_hour": used_last_hour,
                "remaining_this_hour": remaining_hour,
                "pacing_delay_sec": self.config.pacing_delay_sec,
                "rate_limited": rate_limited,
                "next_slot_at": next_slot_at,
                "global_backoff_until": global_backoff_iso,
            },
            "throughput": {
                "avg_duration_sec": avg_dur,
                "eta_sec": eta_sec,
            },
            "queued_ids": [r["item_id"] for r in queued_id_rows],
            "upcoming": [
                {
                    "item_id": r["item_id"],
                    "title": r["title"] or r["item_id"],
                    "source_name": r["source_name"] or "",
                    "relevance_score": round(
                        float(r["relevance_score"] if r["relevance_score"] is not None else r["score_snapshot"]),
                        2,
                    ),
                    "priority": int(r["priority"]),
                    "use_heavy_model": bool(r["use_heavy_model"]),
                    "deep_read_status": r["deep_read_status"],
                    "diagram_status": r["diagram_status"],
                    "attempts": int(r["attempts"]),
                    "next_attempt_at": r["next_attempt_at"],
                    "enqueued_at": r["enqueued_at"],
                }
                for r in upcoming_rows
            ],
            "recent_completed": [
                {
                    "item_id": r["item_id"],
                    "title": r["title"],
                    "source_name": r["source_name"],
                    "stage": r["stage"],
                    "duration_sec": round(float(r["duration_sec"]), 1),
                    "finished_at": r["finished_at"],
                }
                for r in recent_done_rows
            ],
            "recent_errors": [
                {
                    "item_id": r["item_id"],
                    "title": r["title"],
                    "source_name": r["source_name"],
                    "stage": r["stage"],
                    "attempts": int(r["attempts"]),
                    "error": r["error"],
                    "finished_at": r["finished_at"],
                }
                for r in recent_err_rows
            ],
            "config": {
                "auto_enqueue_new": self.config.auto_enqueue_new,
                "min_score": self.config.min_score,
                "catch_up_on_start": self.config.catch_up_on_start,
                "auto_diagram": self.config.auto_diagram,
                "max_retries": self.config.max_retries,
            },
            "last_recovery": self._last_recovery,
            "started_at": started_at,
            "updated_at": now_iso,
        }

    # ------------------------------------------------------------------
    # Worker loop & rate limiting
    # ------------------------------------------------------------------

    def _is_provider_ready(self) -> bool:
        return getattr(self.llm, "provider", "heuristic") != "heuristic"

    def _prune_rate_window_locked(self, now_epoch: float) -> None:
        cutoff = now_epoch - 3600.0
        while self._dispatch_timestamps and self._dispatch_timestamps[0] < cutoff:
            self._dispatch_timestamps.popleft()

    def _compute_throttle_wait_locked(self, now_epoch: float, *, is_manual: bool) -> float:
        self._prune_rate_window_locked(now_epoch)
        wait_sec = 0.0

        if now_epoch < self._global_backoff_until:
            wait_sec = max(wait_sec, self._global_backoff_until - now_epoch)

        if len(self._dispatch_timestamps) >= self.config.max_per_hour:
            oldest = self._dispatch_timestamps[0]
            wait_sec = max(wait_sec, (oldest + 3600.0) - now_epoch)

        if self._last_finished_epoch > 0.0 and self.config.pacing_delay_sec > 0.0:
            if not (is_manual and self.config.skip_pacing_for_manual):
                pacing_rem = (self._last_finished_epoch + self.config.pacing_delay_sec) - now_epoch
                wait_sec = max(wait_sec, pacing_rem)

        return max(0.0, wait_sec)

    def _peek_queue_readiness(self) -> tuple[bool, bool, float | None]:
        """Return (has_ready_job, top_is_manual, seconds_until_next_retry)."""
        now_iso = utc_now_iso()
        with self._connect() as conn:
            ready = conn.execute(
                """
                SELECT priority FROM deep_read_queue
                WHERE status = 'queued'
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                ORDER BY priority DESC
                LIMIT 1
                """,
                (now_iso,),
            ).fetchone()
            if ready:
                return True, int(ready["priority"]) >= PRIORITY_MANUAL, 0.0

            soonest = conn.execute(
                """
                SELECT MIN(next_attempt_at) AS ts FROM deep_read_queue
                WHERE status = 'queued' AND next_attempt_at IS NOT NULL
                """
            ).fetchone()
            if soonest and soonest["ts"]:
                ep = _parse_iso_epoch(soonest["ts"])
                if ep is not None:
                    return False, False, max(0.5, ep - time.time())
        return False, False, None

    def _claim_next_job(self, worker_id: str) -> tuple[_ClaimedJob | None, float]:
        """Atomically check rate limits and claim the highest-priority ready job."""
        now_epoch = time.time()
        now_iso = utc_now_iso()

        with self._rate_lock:
            has_ready, top_is_manual, retry_wait = self._peek_queue_readiness()
            if not has_ready:
                wait = min(self.config.idle_poll_sec, retry_wait) if retry_wait is not None else self.config.idle_poll_sec
                return None, max(0.2, wait)

            throttle_wait = self._compute_throttle_wait_locked(now_epoch, is_manual=top_is_manual)
            if throttle_wait > 0.0:
                return None, min(throttle_wait, self.config.idle_poll_sec)

            with self._connect(immediate=True) as conn:
                row = conn.execute(
                    """
                    SELECT q.item_id, q.priority, q.score_snapshot, q.use_heavy_model,
                           q.force_deep_read, q.generate_diagram, q.force_diagram,
                           q.deep_read_status, q.diagram_status, q.attempts, q.max_retries,
                           q.enqueued_at,
                           i.title, i.source_name, i.relevance_score
                    FROM deep_read_queue q
                    LEFT JOIN items i ON i.id = q.item_id
                    WHERE q.status = 'queued'
                      AND (q.next_attempt_at IS NULL OR q.next_attempt_at <= ?)
                    ORDER BY
                        q.priority DESC,
                        COALESCE(i.relevance_score, q.score_snapshot) DESC,
                        COALESCE(i.upvotes, 0) DESC,
                        COALESCE(i.published_at, '') DESC,
                        q.enqueued_at ASC
                    LIMIT 1
                    """,
                    (now_iso,),
                ).fetchone()
                if not row:
                    return None, self.config.idle_poll_sec

                cur = conn.execute(
                    """
                    UPDATE deep_read_queue
                    SET status = 'running',
                        worker_id = ?,
                        started_at = ?,
                        updated_at = ?
                    WHERE item_id = ? AND status = 'queued'
                    """,
                    (worker_id, now_iso, now_iso, row["item_id"]),
                )
                if cur.rowcount == 0:
                    return None, 0.2

            self._dispatch_timestamps.append(now_epoch)
            return (
                _ClaimedJob(
                    item_id=row["item_id"],
                    priority=int(row["priority"]),
                    score_snapshot=float(row["score_snapshot"]),
                    use_heavy_model=bool(row["use_heavy_model"]),
                    force_deep_read=bool(row["force_deep_read"]),
                    generate_diagram=bool(row["generate_diagram"]),
                    force_diagram=bool(row["force_diagram"]),
                    deep_read_status=str(row["deep_read_status"]),
                    diagram_status=str(row["diagram_status"]),
                    attempts=int(row["attempts"]),
                    max_retries=int(row["max_retries"]),
                    enqueued_at=str(row["enqueued_at"]),
                    title=str(row["title"] or row["item_id"]),
                    source_name=str(row["source_name"] or ""),
                    relevance_score=float(
                        row["relevance_score"] if row["relevance_score"] is not None else row["score_snapshot"]
                    ),
                ),
                0.0,
            )

    def _worker_loop(self, worker_id: str, is_primary: bool) -> None:
        logger.debug("Worker %s started.", worker_id)

        # Give FastAPI a brief startup window before heavy background catch-up begins
        if self.config.startup_delay_sec > 0.0:
            deadline = time.monotonic() + self.config.startup_delay_sec
            while not self._stop_event.is_set():
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    break
                # Wake immediately if a manual high-priority click arrives right after boot
                has_ready, top_is_manual, _ = self._peek_queue_readiness()
                if has_ready and top_is_manual:
                    break
                with self._cond:
                    if not self._stop_event.is_set():
                        self._cond.wait(timeout=min(rem, 1.0))

        # Primary worker runs initial background catch-up once after startup delay
        if is_primary and self.config.catch_up_on_start and not self._catchup_done and not self._stop_event.is_set():
            self._catchup_done = True
            try:
                res = self.enqueue_unprocessed(
                    min_score=self.config.min_score,
                    include_failed=self.config.catch_up_include_failed,
                    include_missing_diagrams=self.config.catch_up_include_missing_diagrams,
                    priority=PRIORITY_CATCHUP,
                )
                if res["enqueued"] > 0:
                    logger.info(
                        "Startup catch-up enqueued %d unprocessed items (min_score=%.1f).",
                        res["enqueued"],
                        self.config.min_score,
                    )
            except Exception as exc:
                logger.exception("Startup catch-up scan failed: %s", exc)

        while not self._stop_event.is_set():
            with self._cond:
                if self._paused:
                    self._cond.wait(timeout=self.config.idle_poll_sec)
                    continue

            if not self._is_provider_ready():
                with self._cond:
                    if not self._stop_event.is_set():
                        self._cond.wait(timeout=self.config.idle_poll_sec)
                continue

            try:
                job, wait_sec = self._claim_next_job(worker_id)
            except Exception as exc:
                logger.exception("Worker %s failed to claim job: %s", worker_id, exc)
                with self._cond:
                    if not self._stop_event.is_set():
                        self._cond.wait(timeout=self.config.idle_poll_sec)
                continue

            if job is None:
                with self._cond:
                    if not self._stop_event.is_set():
                        self._cond.wait(timeout=max(0.2, wait_sec))
                continue

            self._process_job(job, worker_id)

        logger.debug("Worker %s exited.", worker_id)

    # ------------------------------------------------------------------
    # Two-stage execution (Tier-2 deep summary + Task 1 diagram hook)
    # ------------------------------------------------------------------

    def _process_job(self, job: _ClaimedJob, worker_id: str) -> None:
        start_mono = time.monotonic()
        started_iso = utc_now_iso()
        current_stage = "deep_read"
        dr_status = job.deep_read_status
        dg_status = job.diagram_status

        active = _ActiveJob(
            item_id=job.item_id,
            title=job.title,
            source_name=job.source_name,
            relevance_score=job.relevance_score,
            priority=job.priority,
            stage=current_stage,
            use_heavy_model=job.use_heavy_model,
            worker_id=worker_id,
            started_at=started_iso,
            started_mono=start_mono,
        )
        with self._active_lock:
            self._active_jobs[worker_id] = active

        try:
            item = self.repo.get_item(job.item_id)
            if item is None:
                self._mark_cancelled(job, "Item no longer exists in database", time.monotonic() - start_mono)
                self._notify_waiters(job.item_id, status="cancelled", error=ValueError(f"Item not found: {job.item_id}"))
                return

            active.title = item.title
            active.source_name = item.source_name
            active.relevance_score = item.relevance_score

            # --- Stage 1: Tier-2 Deep Summary ---
            need_deep_read = (
                job.force_deep_read
                or (dr_status != "done" and (item.tier2_status != "done" or not item.deep_summary_md.strip()))
            )
            if need_deep_read:
                current_stage = "deep_read"
                active.stage = current_stage
                self._update_stage(job.item_id, current_stage="deep_read", deep_read_status="running")
                logger.info(
                    "[%s] Deep-reading %s (score=%.1f, prio=%d, heavy=%s)",
                    worker_id,
                    item.id,
                    item.relevance_score,
                    job.priority,
                    job.use_heavy_model,
                )
                item = self._run_deep_read(item.id, use_heavy_model=job.use_heavy_model)
                dr_status = "done"
                self._update_stage(job.item_id, current_stage="deep_read", deep_read_status="done")
            else:
                dr_status = "done" if dr_status == "done" else "skipped"
                self._update_stage(job.item_id, current_stage="deep_read", deep_read_status=dr_status)

            # --- Stage 2: Automatic Diagram Generation (Task 1 Hook) ---
            diagram_result: Any = None
            need_diagram = (
                job.generate_diagram
                and self.config.auto_diagram
                and self._diagram_hook is not None
                and (job.force_diagram or (dg_status != "done" and not self._has_diagram(item)))
            )
            if need_diagram:
                current_stage = "diagram"
                active.stage = current_stage
                self._update_stage(job.item_id, current_stage="diagram", diagram_status="running")
                logger.info("[%s] Generating diagram for %s", worker_id, item.id)
                diagram_result = self._invoke_diagram_hook(item, force=job.force_diagram)
                dg_status = "done"
                self._update_stage(job.item_id, current_stage="diagram", diagram_status="done")
                # Refresh item in case diagram hook persisted metadata into SQLite
                refreshed = self.repo.get_item(item.id)
                if refreshed is not None:
                    item = refreshed
            else:
                dg_status = "done" if dg_status == "done" else "skipped"
                self._update_stage(job.item_id, current_stage="diagram", diagram_status=dg_status)

            duration = time.monotonic() - start_mono
            self._mark_done(job, item, dr_status, dg_status, duration)

            # Fire optional completion callbacks without letting callback bugs fail the job
            meta = {
                "worker_id": worker_id,
                "duration_sec": round(duration, 2),
                "deep_read_status": dr_status,
                "diagram_status": dg_status,
                "diagram_result": diagram_result,
            }
            for cb in list(self._completion_callbacks):
                try:
                    cb(item, meta)
                except Exception as cb_exc:
                    logger.warning("Completion callback error for %s: %s", item.id, cb_exc)

            self._notify_waiters(job.item_id, status="done", error=None)
            logger.info(
                "[%s] Completed %s in %.1fs (deep_read=%s, diagram=%s)",
                worker_id,
                item.id,
                duration,
                dr_status,
                dg_status,
            )

        except Exception as exc:
            duration = time.monotonic() - start_mono
            self._handle_job_error(job, active, current_stage, dr_status, dg_status, exc, duration)
        finally:
            with self._active_lock:
                self._active_jobs.pop(worker_id, None)
            with self._rate_lock:
                self._last_finished_epoch = time.time()

    def _run_deep_read(self, item_id: str, *, use_heavy_model: bool) -> ResearchItem:
        if self._index_lock is not None:
            with self._index_lock:
                return self.deep_reader.summarize_item(item_id, use_heavy_model=use_heavy_model)
        return self.deep_reader.summarize_item(item_id, use_heavy_model=use_heavy_model)

    def _execute_inline(
        self,
        item_id: str,
        *,
        use_heavy_model: bool,
        force: bool,
        generate_diagram: bool | None,
    ) -> ResearchItem:
        item = self.repo.get_item(item_id)
        if not item:
            raise ValueError(f"Item not found: {item_id}")
        if force or item.tier2_status != "done" or not item.deep_summary_md.strip():
            item = self._run_deep_read(item_id, use_heavy_model=use_heavy_model)
        want_diag = self.config.auto_diagram if generate_diagram is None else bool(generate_diagram)
        if want_diag and self._diagram_hook is not None and (force or not self._has_diagram(item)):
            self._invoke_diagram_hook(item, force=force)
            item = self.repo.get_item(item_id) or item
        return item

    def _invoke_diagram_hook(self, item: ResearchItem, *, force: bool = False) -> Any:
        hook = self._diagram_hook
        if hook is None:
            return None

        fn: Callable[..., Any] | None = None
        if isinstance(hook, DiagramGeneratorProtocol):
            fn = hook.generate_for_item
        else:
            for attr in ("generate_for_item", "generate_diagrams", "generate_diagram", "generate"):
                cand = getattr(hook, attr, None)
                if callable(cand):
                    fn = cand
                    break
            if fn is None and callable(hook):
                fn = hook

        if fn is None:
            raise TypeError(f"Invalid diagram hook: {hook!r}")

        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            accepts_force = "force" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            accepts_force = False

        if accepts_force:
            return fn(item, force=force)
        return fn(item)

    def _has_diagram(self, item: ResearchItem) -> bool:
        if self._has_diagram_check is not None:
            try:
                return bool(self._has_diagram_check(item))
            except Exception as exc:
                logger.debug("has_diagram_check failed for %s: %s", item.id, exc)
                return False

        if self._diagram_hook is not None:
            method = getattr(self._diagram_hook, "has_diagram", None)
            if callable(method):
                try:
                    return bool(method(item))
                except Exception as exc:
                    logger.debug("diagram_hook.has_diagram failed for %s: %s", item.id, exc)
                    return False

        # Conservative fallback detection when no explicit check is provided
        if item.local_dir:
            folder = Path(item.local_dir)
            if folder.exists():
                for pattern in ("diagram*.svg", "diagram*.png", "diagram*.mmd", "diagrams.json"):
                    if any(folder.glob(pattern)):
                        return True
        if item.deep_summary_md and "```mermaid" in item.deep_summary_md.lower():
            return True
        return False

    # ------------------------------------------------------------------
    # State transitions, retries & error handling
    # ------------------------------------------------------------------

    def _update_stage(
        self,
        item_id: str,
        *,
        current_stage: str,
        deep_read_status: str | None = None,
        diagram_status: str | None = None,
    ) -> None:
        sets = ["current_stage = ?", "updated_at = ?"]
        params: list[Any] = [current_stage, utc_now_iso()]
        if deep_read_status is not None:
            sets.append("deep_read_status = ?")
            params.append(deep_read_status)
            if deep_read_status == "done":
                sets.append("force_deep_read = 0")
        if diagram_status is not None:
            sets.append("diagram_status = ?")
            params.append(diagram_status)
            if diagram_status == "done":
                sets.append("force_diagram = 0")
        params.append(item_id)
        with self._connect(immediate=True) as conn:
            conn.execute(f"UPDATE deep_read_queue SET {', '.join(sets)} WHERE item_id = ?", params)

    def _mark_done(
        self,
        job: _ClaimedJob,
        item: ResearchItem,
        dr_status: str,
        dg_status: str,
        duration_sec: float,
    ) -> None:
        now = utc_now_iso()
        with self._connect(immediate=True) as conn:
            conn.execute(
                """
                UPDATE deep_read_queue
                SET status = 'done',
                    deep_read_status = ?,
                    diagram_status = ?,
                    current_stage = 'done',
                    force_deep_read = 0,
                    force_diagram = 0,
                    worker_id = '',
                    last_error = '',
                    next_attempt_at = NULL,
                    finished_at = ?,
                    updated_at = ?
                WHERE item_id = ?
                """,
                (dr_status, dg_status, now, now, job.item_id),
            )
            self._append_history_locked(
                conn,
                item_id=job.item_id,
                title=item.title,
                source_name=item.source_name,
                status="done",
                stage="done",
                use_heavy_model=job.use_heavy_model,
                attempts=job.attempts + 1,
                duration_sec=duration_sec,
                error="",
                finished_at=now,
            )

    def _mark_cancelled(self, job: _ClaimedJob, reason: str, duration_sec: float) -> None:
        now = utc_now_iso()
        with self._connect(immediate=True) as conn:
            conn.execute(
                """
                UPDATE deep_read_queue
                SET status = 'cancelled',
                    current_stage = 'cancelled',
                    worker_id = '',
                    last_error = ?,
                    finished_at = ?,
                    updated_at = ?
                WHERE item_id = ?
                """,
                (reason[:500], now, now, job.item_id),
            )
            self._append_history_locked(
                conn,
                item_id=job.item_id,
                title=job.title,
                source_name=job.source_name,
                status="cancelled",
                stage="cancelled",
                use_heavy_model=job.use_heavy_model,
                attempts=job.attempts + 1,
                duration_sec=duration_sec,
                error=reason[:500],
                finished_at=now,
            )

    def _handle_job_error(
        self,
        job: _ClaimedJob,
        active: _ActiveJob,
        stage: str,
        dr_status: str,
        dg_status: str,
        exc: Exception,
        duration_sec: float,
    ) -> None:
        err_kind = _classify_error(exc)
        err_msg = f"[{stage}] {exc}"[:600]
        now = utc_now_iso()
        next_attempts = job.attempts + 1

        logger.warning(
            "DeepReadWorker error for %s (stage=%s, kind=%s, attempt=%d/%d): %s",
            job.item_id,
            stage,
            err_kind,
            next_attempts,
            job.max_retries,
            err_msg,
        )

        # Auth failure: auto-pause the entire queue so we don't burn through and fail all queued papers
        if err_kind == "auth":
            with self._connect(immediate=True) as conn:
                conn.execute(
                    """
                    UPDATE deep_read_queue
                    SET status = 'queued',
                        deep_read_status = ?,
                        diagram_status = ?,
                        current_stage = 'queued',
                        worker_id = '',
                        started_at = NULL,
                        last_error = ?,
                        updated_at = ?
                    WHERE item_id = ?
                    """,
                    (
                        "pending" if stage == "deep_read" else dr_status,
                        "pending" if stage == "diagram" else dg_status,
                        err_msg,
                        now,
                        job.item_id,
                    ),
                )
                if stage == "deep_read":
                    conn.execute(
                        "UPDATE items SET tier2_status = 'none', updated_at = ? WHERE id = ? AND tier2_status IN ('pending', 'failed')",
                        (now, job.item_id),
                    )
                self._append_history_locked(
                    conn,
                    item_id=job.item_id,
                    title=active.title,
                    source_name=active.source_name,
                    status="failed",
                    stage=stage,
                    use_heavy_model=job.use_heavy_model,
                    attempts=next_attempts,
                    duration_sec=duration_sec,
                    error=err_msg,
                    finished_at=now,
                )
            self.pause(reason=f"Auto-paused due to LLM auth error: {str(exc)[:180]}")
            self._notify_waiters(job.item_id, status="failed", error=exc)
            return

        can_retry = err_kind in ("transient", "rate_limit") and next_attempts <= job.max_retries

        if err_kind == "rate_limit":
            backoff = min(
                self.config.retry_max_delay_sec,
                self.config.rate_limit_backoff_sec * (2 ** max(0, next_attempts - 1)),
            )
            with self._rate_lock:
                self._global_backoff_until = max(self._global_backoff_until, time.time() + backoff)
        else:
            backoff = min(
                self.config.retry_max_delay_sec,
                self.config.retry_base_delay_sec * (2 ** max(0, next_attempts - 1)),
            )

        next_dr_stage = ("pending" if can_retry else "failed") if stage == "deep_read" else dr_status
        next_dg_stage = ("pending" if can_retry else "failed") if stage == "diagram" else dg_status

        with self._connect(immediate=True) as conn:
            if can_retry:
                retry_at = _iso_after(backoff)
                conn.execute(
                    """
                    UPDATE deep_read_queue
                    SET status = 'queued',
                        deep_read_status = ?,
                        diagram_status = ?,
                        current_stage = 'queued',
                        attempts = ?,
                        next_attempt_at = ?,
                        worker_id = '',
                        started_at = NULL,
                        last_error = ?,
                        updated_at = ?
                    WHERE item_id = ?
                    """,
                    (next_dr_stage, next_dg_stage, next_attempts, retry_at, err_msg, now, job.item_id),
                )
                # Keep items.tier2_status='none' while retry is pending (never revert an already-done deep summary!)
                if stage == "deep_read":
                    conn.execute(
                        "UPDATE items SET tier2_status = 'none', updated_at = ? WHERE id = ? AND tier2_status != 'done'",
                        (now, job.item_id),
                    )
            else:
                conn.execute(
                    """
                    UPDATE deep_read_queue
                    SET status = 'failed',
                        deep_read_status = ?,
                        diagram_status = ?,
                        current_stage = 'failed',
                        attempts = ?,
                        next_attempt_at = NULL,
                        worker_id = '',
                        last_error = ?,
                        finished_at = ?,
                        updated_at = ?
                    WHERE item_id = ?
                    """,
                    (next_dr_stage, next_dg_stage, next_attempts, err_msg, now, now, job.item_id),
                )
                # Notice: if stage == "diagram", items.tier2_status remains 'done' so deep summary is preserved!

            self._append_history_locked(
                conn,
                item_id=job.item_id,
                title=active.title,
                source_name=active.source_name,
                status="failed",
                stage=stage,
                use_heavy_model=job.use_heavy_model,
                attempts=next_attempts,
                duration_sec=duration_sec,
                error=err_msg,
                finished_at=now,
            )

        if not can_retry:
            self._notify_waiters(job.item_id, status="failed", error=exc)

    def _append_history_locked(
        self,
        conn: sqlite3.Connection,
        *,
        item_id: str,
        title: str,
        source_name: str,
        status: str,
        stage: str,
        use_heavy_model: bool,
        attempts: int,
        duration_sec: float,
        error: str,
        finished_at: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO deep_read_history (
                item_id, title, source_name, status, stage, use_heavy_model,
                attempts, duration_sec, error, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                title[:240],
                source_name,
                status,
                stage,
                1 if use_heavy_model else 0,
                attempts,
                round(float(duration_sec), 2),
                error[:600],
                finished_at,
            ),
        )
        # Keep history table bounded so SQLite never grows unboundedly
        conn.execute(
            """
            DELETE FROM deep_read_history
            WHERE id NOT IN (
                SELECT id FROM deep_read_history ORDER BY id DESC LIMIT ?
            )
            """,
            (HISTORY_RETENTION_LIMIT,),
        )

    def _queue_position_locked(self, conn: sqlite3.Connection, item_id: str) -> int | None:
        rows = conn.execute(
            """
            SELECT q.item_id
            FROM deep_read_queue q
            LEFT JOIN items i ON i.id = q.item_id
            WHERE q.status = 'queued'
            ORDER BY
                q.priority DESC,
                COALESCE(i.relevance_score, q.score_snapshot) DESC,
                COALESCE(i.upvotes, 0) DESC,
                COALESCE(i.published_at, '') DESC,
                q.enqueued_at ASC
            """
        ).fetchall()
        for idx, r in enumerate(rows, start=1):
            if r["item_id"] == item_id:
                return idx
        return None

    # ------------------------------------------------------------------
    # Synchronous waiter notifications
    # ------------------------------------------------------------------

    def _notify_waiters(self, item_id: str, *, status: str, error: Exception | None) -> None:
        with self._waiters_lock:
            waiters = self._waiters.pop(item_id, [])
        for w in waiters:
            w.status = status
            w.error = error
            w.event.set()

    def _fail_all_waiters(self, error: Exception) -> None:
        with self._waiters_lock:
            all_waiters = list(self._waiters.values())
            self._waiters.clear()
        for lst in all_waiters:
            for w in lst:
                w.status = "stopped"
                w.error = error
                w.event.set()
