from __future__ import annotations

import hmac
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from paperflow.config import Settings, load_settings
from paperflow.connectors.notion import NotionConnector
from paperflow.connectors.obsidian import ObsidianConnector
from paperflow.llm.cli_auth import CLIAuthSessionManager
from paperflow.llm.client import LLMClient
from paperflow.llm.embeddings import build_embedder
from paperflow.pipeline.app_settings import AppSettingsManager
from paperflow.pipeline.auto_queue import DeepReadWorker, PRIORITY_MANUAL
from paperflow.pipeline.daily import DailyPipeline
from paperflow.pipeline.deep_read import DeepReader
from paperflow.pipeline.diagram_gen import DiagramGenerator
from paperflow.pipeline.interest_profile import (
    AntiInterestRule,
    FocusTopic,
    InterestProfileStore,
    TopicCategory,
    _slugify,
)
from paperflow.pipeline.scheduler import build_scheduler, compute_next_cron_iso
from paperflow.pipeline.semantic_filter import SemanticContentFilter
from paperflow.pipeline.topic_optimizer import (
    FocusTopicDraft,
    FocusTopicOptimizer,
    TopicOptimizationReport,
)
from paperflow.pipeline.topic_radar import TopicRadar
from paperflow.pipeline.watchlist_evolver import (
    EvolutionPolicy,
    SocialBackendConfig,
    SourceHealthChecker,
    SourceKind,
    SourceStatus,
    WatchlistEvolver,
    WatchlistSource,
    WatchlistStore,
)
from paperflow.storage.gdrive_sync import ArchiveManager
from paperflow.storage.lancedb_store import LanceDBStore
from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)


def _strip_heavy_list_fields(item_dict: dict) -> dict:
    """Keep list endpoints ultra-fast by omitting raw inline SVG blobs (loaded on item select)."""
    d = dict(item_dict)
    d["diagram_svg"] = ""
    return d


def _sort_digest_items(items: list[dict], sort_by: str | None) -> list[dict]:
    if not sort_by:
        return items
    if sort_by == "published":
        non_empty = sorted(
            [i for i in items if i.get("published_at")],
            key=lambda i: (i.get("published_at", ""), i.get("created_at", "")),
            reverse=True,
        )
        empty = sorted(
            [i for i in items if not i.get("published_at")],
            key=lambda i: i.get("created_at", ""),
            reverse=True,
        )
        return non_empty + empty
    if sort_by == "upvotes":
        return sorted(
            items,
            key=lambda i: (i.get("upvotes", 0), i.get("relevance_score", 0.0), i.get("published_at", "")),
            reverse=True,
        )
    if sort_by == "score":
        return sorted(
            items,
            key=lambda i: (i.get("relevance_score", 0.0), bool(i.get("published_at")), i.get("published_at", "")),
            reverse=True,
        )
    return items


class AppState:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.repo = SQLiteRepository(settings.sqlite_path)
        self.app_settings = AppSettingsManager(settings, self.repo)
        self.cli_auth = CLIAuthSessionManager()
        self.embedder = build_embedder(settings)
        self.vector_store = LanceDBStore(settings.lancedb_dir, self.embedder)
        self.llm = LLMClient(
            settings,
            runtime_overrides=self.app_settings.get_llm_runtime_overrides(),
        )
        self.archive = ArchiveManager(settings)
        self.diagram_gen = DiagramGenerator(settings, self.llm, self.repo, self.archive)
        self.deep_reader = DeepReader(settings, self.repo, self.vector_store, self.llm, self.archive)

        # Persistent Focus Directions, Semantic Content Filter & Weekly Topic Radar
        self.interest_profile_store = InterestProfileStore(settings.sqlite_path)
        self.llm.set_profile_provider(
            lambda: (
                self.interest_profile_store.render_interests_prompt(),
                self.interest_profile_store.render_anti_interests_prompt(),
            )
        )
        self.semantic_filter = SemanticContentFilter(
            self.interest_profile_store,
            self.llm,
            settings.config.semantic_filter,
        )
        self.topic_radar = TopicRadar(
            settings,
            self.interest_profile_store,
            self.repo,
            self.llm,
        )
        self.topic_optimizer = FocusTopicOptimizer(
            self.interest_profile_store,
            self.llm,
        )

        # Watchlist store + idempotent seed from WATCHLIST_SEED.yaml
        self.watchlist_store = WatchlistStore(settings.sqlite_path)
        if settings.config.watchlist.enabled and not self.watchlist_store.list_sources():
            seed_path = settings.watchlist_seed_path
            if seed_path.is_file():
                try:
                    inserted, _ = self.watchlist_store.seed_from_yaml(seed_path)
                    logger.info("Seeded %d initial sources from %s", inserted, seed_path.name)
                except Exception as exc:
                    logger.warning("Failed to seed watchlist: %s", exc)

        self.social_cfg = SocialBackendConfig(
            x_bearer_token=settings.env.x_bearer_token,
            rsshub_base_url=settings.env.rsshub_base_url,
        )
        self.app_settings.apply_to_runtime(self.llm, social_cfg=self.social_cfg)
        self.watchlist_evolver = WatchlistEvolver(
            self.watchlist_store,
            llm=self.llm,
            policy=EvolutionPolicy(),
            social_cfg=self.social_cfg,
            research_interests=settings.config.profile.research_interests,
            interest_profile_store=self.interest_profile_store,
        )

        # Background on-demand Deep-Reading + Diagram Worker Queue
        self.deep_read_queue = DeepReadWorker(
            settings=settings,
            repo=self.repo,
            deep_reader=self.deep_reader,
            llm=self.llm,
            diagram_hook=lambda item, force=False: self.diagram_gen.generate_for_item(
                item.id,
                style=item.diagram_style or settings.config.diagram.default_style,
                tier="tier2",
                force=force,
            ),
            has_diagram_check=lambda item: bool(item.diagram_svg and item.diagram_status == "done"),
        )

        self.pipeline = DailyPipeline(
            settings,
            self.repo,
            self.vector_store,
            self.llm,
            self.archive,
            self.deep_reader,
            auto_queue=self.deep_read_queue,
            watchlist_store=self.watchlist_store,
            interest_profile_store=self.interest_profile_store,
            semantic_filter=self.semantic_filter,
        )
        self.notion = NotionConnector(settings)
        self.obsidian = ObsidianConnector(settings)


class ItemPatchRequest(BaseModel):
    read_status: str | None = None
    user_rating: int | None = None
    quick_notes: str | None = None
    tags: list[str] | None = None


class IngestRequest(BaseModel):
    sources: list[str] | None = None
    auto_deep_read: bool = False
    max_new_items: int | None = None


class AddUrlRequest(BaseModel):
    url: str
    deep_read: bool = False


class AskRequest(BaseModel):
    question: str
    scope: str = "library"  # library | paper
    item_id: str | None = None
    top_k: int = 8
    history: list[dict] = []


class DeepReadRequest(BaseModel):
    heavy_model: bool = False
    force: bool = True
    async_mode: bool = False


class DiagramRequest(BaseModel):
    style: Literal["paper-figure", "sketchnote"] = "paper-figure"
    force: bool = False
    tier: Literal["tier1", "tier2", "deep"] = "tier2"


class BackfillDiagramsRequest(BaseModel):
    limit: int = 10
    style: Literal["paper-figure", "sketchnote"] = "paper-figure"
    tier: Literal["tier1", "tier2"] = "tier1"


class RescoreRequest(BaseModel):
    limit: int = 16
    only_placeholders: bool = True
    sort_by: Literal["published", "score"] = "published"


class QueuePauseRequest(BaseModel):
    reason: str = "Paused by user"


class QueueResumeRequest(BaseModel):
    clear_backoff: bool = True


class QueueEnqueueAllRequest(BaseModel):
    min_score: float | None = None
    include_failed: bool = False
    include_missing_diagrams: bool | None = None
    limit: int | None = None
    force: bool = False


class WatchlistCreateRequest(BaseModel):
    id: str = ""
    name: str
    kind: SourceKind = "rss"
    url: str
    handle: str = ""
    link_pattern: str | None = None
    topics: list[str] = []
    pinned: bool = False
    max_items: int = 10
    notes: str = ""


class WatchlistPatchRequest(BaseModel):
    status: SourceStatus | None = None
    pinned: bool | None = None
    topics: list[str] | None = None
    max_items: int | None = None
    notes: str | None = None


class WatchlistEvolveRequest(BaseModel):
    dry_run: bool = False


class FocusTopicCreateRequest(BaseModel):
    id: str = ""
    name: str
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    arxiv_terms: list[str] = Field(default_factory=list)
    x_query_terms: list[str] = Field(default_factory=list)
    category: TopicCategory = "emerging"
    active: bool = True
    auto_optimize: bool = True


class FocusTopicOptimizeRequest(BaseModel):
    id: str = ""
    name: str = ""
    description: str | None = None
    aliases: list[str] | None = None
    arxiv_terms: list[str] | None = None
    x_query_terms: list[str] | None = None
    category: TopicCategory | None = None
    active: bool | None = None


class FocusTopicPatchRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    aliases: list[str] | None = None
    arxiv_terms: list[str] | None = None
    x_query_terms: list[str] | None = None
    category: TopicCategory | None = None
    active: bool | None = None
    auto_optimize: bool = False


class AntiRuleCreateRequest(BaseModel):
    id: str = ""
    label: str
    description: str = ""
    active: bool = True


class AntiRulePatchRequest(BaseModel):
    label: str | None = None
    description: str | None = None
    active: bool | None = None


class DiscoverTopicsRequest(BaseModel):
    force: bool = True
    max_proposals: int | None = None
    dry_run: bool = False
    scan_live: bool | None = None


class ReviewProposalsRequest(BaseModel):
    accept_ids: list[str] = Field(default_factory=list)
    dismiss_ids: list[str] = Field(default_factory=list)


class RescueRejectionRequest(BaseModel):
    ingest: bool = True


class AuditExistingRequest(BaseModel):
    source_types: list[str] = Field(default_factory=lambda: ["social", "blog"])
    dry_run: bool = True
    preserve_starred: bool = True


class LLMSettingsRequest(BaseModel):
    provider: str
    api_key: str | None = None
    base_url: str | None = None
    cli_bin: str | None = None
    tier1_model: str | None = None
    tier2_model: str | None = None
    deep_model: str | None = None


class LLMTestRequest(BaseModel):
    provider: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    cli_bin: str | None = None
    tier1_model: str | None = None
    tier2_model: str | None = None
    deep_model: str | None = None


class CLIAuthStartRequest(BaseModel):
    provider: str
    cli_bin: str | None = None
    force_reauth: bool = False
    method: Literal["browser", "device_auth"] = "browser"


class CLIAuthInputRequest(BaseModel):
    code: str


class CLIInstallRequest(BaseModel):
    provider: str


class PreferencesRequest(BaseModel):
    pet_enabled: bool | None = None
    x_enabled: bool | None = None
    onboarding_completed: bool | None = None


class StorageSettingsRequest(BaseModel):
    mode: Literal["local", "local_with_gdrive"]
    gdrive_rclone_remote: str | None = None


class RSSHubConfigureRequest(BaseModel):
    auth_token: str | None = None
    proxy_uri: str | None = None
    rsshub_base_url: str | None = None
    start_docker: bool = False
    x_bearer_token: str | None = None
    x_enabled: bool | None = None


class CompleteOnboardingRequest(BaseModel):
    pet_enabled: bool | None = None
    x_enabled: bool | None = None


def create_app(
    root_dir: Path | None = None,
    enable_scheduler: bool = True,
    ipc_token: str | None = None,
) -> FastAPI:
    settings = load_settings(root_dir=root_dir)
    state = AppState(settings)
    expected_ipc_token = (
        ipc_token if ipc_token is not None else os.getenv("PAPERFLOW_IPC_TOKEN", "")
    ).strip()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        scheduler = None
        if enable_scheduler:
            state.deep_read_queue.start()
            if settings.config.schedule.enabled:
                scheduler = build_scheduler(
                    settings,
                    state.pipeline,
                    state.repo,
                    watchlist_evolver=state.watchlist_evolver,
                    topic_radar=state.topic_radar,
                )
                scheduler.start()
        try:
            yield
        finally:
            state.cli_auth.shutdown_all()
            if enable_scheduler:
                state.deep_read_queue.stop(wait=True, timeout=5.0)
            if scheduler:
                scheduler.shutdown(wait=False)

    app = FastAPI(title="PaperFlow Desktop Local Engine", version="0.3.0", lifespan=lifespan)
    app.state.paperflow = state

    if expected_ipc_token:
        @app.middleware("http")
        async def _verify_desktop_ipc_token(request: Request, call_next):
            if request.method != "OPTIONS" and request.url.path.startswith("/api/"):
                provided = request.headers.get("X-PaperFlow-Token", "")
                if not hmac.compare_digest(provided, expected_ipc_token):
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Unauthorized local IPC request"},
                    )
            return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["app://paperflow"],
        allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$",
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health():
        q = state.deep_read_queue.status()
        wl_all = [s for s in state.watchlist_store.list_sources() if not s.kind.startswith("bluesky_")]
        wl_active = sum(1 for s in wl_all if s.status == "active")
        return {
            "status": "ok",
            "llm_provider": state.llm.provider,
            "llm": state.llm.provider_info(),
            "app_settings": state.app_settings.get_health_summary(state.llm),
            "embedding_provider": settings.env.paperflow_embedding_provider,
            "chunks": state.vector_store.count_chunks(),
            "stats": state.repo.stats(),
            "queue": {
                "state": q["state"],
                "paused": q["paused"],
                "pending_count": q["pending_count"],
                "active_count": q["active_count"],
            },
            "watchlist": {
                "total": len(wl_all),
                "active": wl_active,
                "pinned_ids": [s.id for s in wl_all if s.pinned and s.status == "active"],
                "x_api_configured": bool(settings.env.x_bearer_token),
                "rsshub_configured": bool(settings.env.rsshub_base_url),
            },
            "interests": state.interest_profile_store.health_summary(),
            "connectors": {
                "notion_configured": state.notion.configured,
                "obsidian_vault": str(state.obsidian.vault_path),
            },
        }

    # --- Runtime App Settings, Multi-Provider LLM & Onboarding APIs ---

    @app.get("/api/settings/app")
    def get_app_settings():
        return state.app_settings.get_app_settings(state.llm)

    @app.get("/api/settings/detect")
    def detect_settings_environment():
        return state.app_settings.detect_environment()

    @app.post("/api/settings/llm")
    def update_llm_settings(body: LLMSettingsRequest):
        try:
            return state.app_settings.save_llm_settings(state.llm, body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/settings/llm/test")
    def test_llm_settings(body: LLMTestRequest | None = None):
        payload = body.model_dump(exclude_none=True) if body is not None else None
        return state.app_settings.test_llm_settings(state.llm, payload)

    @app.post("/api/settings/llm/auth/start")
    def start_cli_auth(body: CLIAuthStartRequest):
        try:
            return state.cli_auth.start_login(
                body.provider,
                cli_bin=(body.cli_bin or "").strip(),
                settings_env=settings.env,
                force_reauth=body.force_reauth,
                method=body.method,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/settings/llm/auth/{session_id}")
    def get_cli_auth_status(session_id: str):
        info = state.cli_auth.get_session(session_id)
        if info is None:
            raise HTTPException(status_code=404, detail="验证会话不存在或已过期")
        return info

    @app.post("/api/settings/llm/auth/{session_id}/input")
    def submit_cli_auth_input(session_id: str, body: CLIAuthInputRequest):
        try:
            return state.cli_auth.submit_input(session_id, body.code)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/settings/llm/auth/{session_id}/cancel")
    def cancel_cli_auth(session_id: str):
        info = state.cli_auth.cancel_session(session_id)
        if info is None:
            raise HTTPException(status_code=404, detail="验证会话不存在")
        return info

    @app.post("/api/settings/llm/cli/install")
    def start_cli_install(body: CLIInstallRequest):
        try:
            return state.cli_auth.start_install(body.provider, settings_env=settings.env)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/settings/llm/cli/install/{session_id}")
    def get_cli_install_status(session_id: str):
        info = state.cli_auth.get_session(session_id)
        if info is None:
            raise HTTPException(status_code=404, detail="安装任务不存在或已过期")
        return info

    @app.post("/api/settings/preferences")
    def update_preferences(body: PreferencesRequest):
        return state.app_settings.save_preferences(
            state.llm,
            body.model_dump(exclude_none=True),
            social_cfg=state.social_cfg,
        )

    @app.post("/api/settings/storage")
    def update_storage_settings(body: StorageSettingsRequest):
        try:
            return state.app_settings.save_storage_settings(
                state.llm,
                body.model_dump(exclude_none=True),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/settings/rsshub/configure")
    def configure_rsshub(body: RSSHubConfigureRequest):
        return state.app_settings.configure_rsshub(
            state.llm,
            body.model_dump(exclude_none=True),
            social_cfg=state.social_cfg,
        )

    @app.post("/api/settings/complete-onboarding")
    def complete_onboarding(body: CompleteOnboardingRequest | None = None):
        payload = body.model_dump(exclude_none=True) if body is not None else None
        return state.app_settings.complete_onboarding(
            state.llm,
            payload,
            social_cfg=state.social_cfg,
        )

    # --- Digests & Items ---

    @app.get("/api/digests")
    def list_digests(limit: int = 30):
        return [d.model_dump() for d in state.repo.list_digests(limit=limit)]

    @app.get("/api/digests/latest")
    def get_latest_digest(sort_by: str | None = None):
        digests = state.repo.list_digests(limit=1)
        if not digests:
            return {"digest": None, "items": []}
        digest = digests[0]
        items = [_strip_heavy_list_fields(it.model_dump()) for iid in digest.item_ids if (it := state.repo.get_item(iid))]
        return {"digest": digest.model_dump(), "items": _sort_digest_items(items, sort_by)}

    @app.get("/api/digests/{date_str}")
    def get_digest(date_str: str, sort_by: str | None = None):
        digest = state.repo.get_digest(date_str)
        if not digest:
            raise HTTPException(status_code=404, detail="Digest not found")
        items = [_strip_heavy_list_fields(it.model_dump()) for iid in digest.item_ids if (it := state.repo.get_item(iid))]
        return {"digest": digest.model_dump(), "items": _sort_digest_items(items, sort_by)}

    @app.get("/api/items")
    def list_items(
        source_name: str | None = None,
        source_type: str | None = None,
        source_group: str | None = None,
        read_status: str | None = None,
        recommendation: str | None = None,
        tag: str | None = None,
        min_score: float | None = None,
        sort_by: str = "published",
        limit: int = Query(default=50, le=200),
        offset: int = 0,
    ):
        items = state.repo.list_items(
            source_name=source_name,
            source_type=source_type,
            source_group=source_group,
            read_status=read_status,
            recommendation=recommendation,
            tag=tag,
            min_score=min_score,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )
        return [_strip_heavy_list_fields(i.model_dump()) for i in items]

    @app.get("/api/items/{item_id}")
    def get_item(item_id: str):
        item = state.repo.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        return item.model_dump()

    @app.patch("/api/items/{item_id}")
    def patch_item(item_id: str, body: ItemPatchRequest):
        updates = {k: v for k, v in body.model_dump().items() if v is not None}
        updated = state.repo.update_fields(item_id, **updates)
        if not updated:
            raise HTTPException(status_code=404, detail="Item not found")
        state.archive.write_item_bundle(updated)
        return updated.model_dump()

    # --- Deep Read & Auto Queue ---

    @app.post("/api/items/{item_id}/deep-read")
    def trigger_deep_read(item_id: str, body: DeepReadRequest):
        try:
            if body.async_mode:
                job = state.deep_read_queue.bump_priority(
                    item_id,
                    priority=PRIORITY_MANUAL,
                    use_heavy_model=body.heavy_model,
                    force=body.force,
                )
                item = state.repo.get_item(item_id)
                return {"queued": True, "job": job, "item": item.model_dump() if item else None}
            item = state.deep_read_queue.enqueue_and_wait(
                item_id,
                priority=PRIORITY_MANUAL,
                use_heavy_model=body.heavy_model,
                force=body.force,
            )
            return item.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/queue/status")
    def queue_status():
        return state.deep_read_queue.status()

    @app.post("/api/queue/pause")
    def queue_pause(body: QueuePauseRequest | None = None):
        reason = body.reason if body else "Paused by user"
        return state.deep_read_queue.pause(reason=reason)

    @app.post("/api/queue/resume")
    def queue_resume(body: QueueResumeRequest | None = None):
        clear = body.clear_backoff if body else True
        return state.deep_read_queue.resume(clear_backoff=clear)

    @app.post("/api/queue/enqueue-all")
    def queue_enqueue_all(body: QueueEnqueueAllRequest | None = None):
        req = body or QueueEnqueueAllRequest()
        res = state.deep_read_queue.enqueue_unprocessed(
            min_score=req.min_score,
            include_failed=req.include_failed,
            include_missing_diagrams=req.include_missing_diagrams,
            limit=req.limit,
            force=req.force,
        )
        return {**res, "status": state.deep_read_queue.status()}

    @app.post("/api/queue/bump/{item_id}")
    def queue_bump(item_id: str, body: DeepReadRequest | None = None):
        req = body or DeepReadRequest(force=False, async_mode=True)
        try:
            return state.deep_read_queue.bump_priority(
                item_id,
                priority=PRIORITY_MANUAL,
                use_heavy_model=req.heavy_model,
                force=req.force,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/queue/items/{item_id}")
    def queue_cancel(item_id: str):
        return state.deep_read_queue.cancel_item(item_id)

    @app.post("/api/queue/clear")
    def queue_clear():
        return state.deep_read_queue.clear_pending()

    # --- Diagrams (zsyggg/paper-craft-skills) ---

    @app.post("/api/items/{item_id}/diagram")
    def generate_diagram(item_id: str, body: DiagramRequest):
        try:
            item = state.diagram_gen.generate_for_item(
                item_id,
                style=body.style,
                tier=body.tier,
                force=body.force,
            )
            return item.model_dump()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/items/{item_id}/diagram.svg")
    def get_diagram_svg(item_id: str, style: str | None = None):
        item = state.repo.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        svg = state.diagram_gen.get_cached_svg(item, style=style) or item.diagram_svg
        if not svg:
            raise HTTPException(status_code=404, detail="Diagram not generated yet")
        return Response(
            content=svg,
            media_type="image/svg+xml; charset=utf-8",
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
                "Cache-Control": "private, max-age=300",
            },
        )

    @app.post("/api/items/backfill-diagrams")
    def backfill_diagrams(body: BackfillDiagramsRequest):
        candidates = [
            it
            for it in state.repo.list_items(sort_by="score", limit=200)
            if not it.diagram_svg or it.diagram_status != "done"
        ][: max(1, min(body.limit, 30))]
        generated = 0
        for it in candidates:
            try:
                state.diagram_gen.generate_for_item(it.id, style=body.style, tier=body.tier, force=False)
                generated += 1
            except Exception as exc:
                logger.warning("Backfill diagram failed for %s: %s", it.id, exc)
        return {"requested": len(candidates), "generated": generated, "style": body.style}

    # --- Note Connectors ---

    @app.post("/api/items/{item_id}/export/{target}")
    def export_note(item_id: str, target: str):
        item = state.repo.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")
        try:
            if target == "notion":
                res = state.notion.export_item(item)
                state.repo.update_fields(
                    item_id, notion_page_id=res["notion_page_id"], notion_url=res["notion_url"]
                )
                return res
            if target == "obsidian":
                res = state.obsidian.export_item(item)
                state.repo.update_fields(item_id, obsidian_rel_path=res["obsidian_rel_path"])
                return res
            raise HTTPException(status_code=400, detail="Unsupported target (use notion or obsidian)")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # --- Search, Ask & Rescore ---

    @app.get("/api/search")
    def search(q: str, limit: int = 15, mode: str = "hybrid"):
        hits = state.vector_store.search(q, limit=limit, mode=mode)
        out = []
        seen = set()
        for h in hits:
            item = state.repo.get_item(h.item_id)
            if item:
                seen.add(item.id)
                out.append({**h.model_dump(), "item": _strip_heavy_list_fields(item.model_dump())})
        for item, fts_score in state.repo.fts_search(q, limit=limit):
            if item.id not in seen and len(out) < limit:
                seen.add(item.id)
                out.append(
                    {
                        "item_id": item.id,
                        "title": item.title,
                        "source_name": item.source_name,
                        "score": round(fts_score, 4),
                        "snippet": item.tldr_zh or item.abstract[:300],
                        "section_title": "FTS5",
                        "item": _strip_heavy_list_fields(item.model_dump()),
                    }
                )
        return out

    @app.post("/api/ask")
    def ask_library(body: AskRequest):
        if body.scope == "paper" and body.item_id:
            item = state.repo.get_item(body.item_id)
            if not item:
                raise HTTPException(status_code=404, detail="Item not found")
            full_text = ""
            if item.parsed_text_path and Path(item.parsed_text_path).exists():
                full_text = Path(item.parsed_text_path).read_text(encoding="utf-8")
            try:
                answer = state.llm.answer_paper_question(
                    item,
                    body.question,
                    full_text=full_text,
                    history=body.history,
                )
            except Exception as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            return {
                "answer": answer,
                "scope": "paper",
                "sources": [
                    {
                        "item_id": item.id,
                        "title": item.title,
                        "source_name": item.source_name,
                        "score": item.relevance_score,
                        "snippet": item.tldr_zh or item.abstract[:220],
                        "section_title": "Current Paper",
                    }
                ],
            }

        hits = state.vector_store.search(body.question, limit=body.top_k, mode="hybrid")
        contexts = [h.model_dump() for h in hits]
        if not contexts:
            return {"answer": "知识库中暂未检索到相关内容。", "scope": "library", "sources": []}
        try:
            answer = state.llm.answer_library_question(body.question, contexts, history=body.history)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"answer": answer, "scope": "library", "sources": contexts}

    @app.post("/api/items/{item_id}/rescore")
    def rescore_single_item(item_id: str):
        from paperflow.adapters.blogs import enrich_raw_item_from_linked_artifacts, fetch_article_with_meta
        from paperflow.dates import parse_and_normalize_date
        from paperflow.models import RawResearchItem
        from paperflow.storage.lancedb_store import chunk_markdown

        item = state.repo.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="Item not found")

        def _load_cached_md(it) -> str:
            for cand in (
                Path(it.parsed_text_path) if it.parsed_text_path else None,
                Path(it.local_dir) / "parsed.md" if it.local_dir else None,
            ):
                if cand and cand.is_file():
                    try:
                        return cand.read_text(encoding="utf-8")
                    except Exception:
                        pass
            return ""

        cached_md = _load_cached_md(item)
        raw = RawResearchItem(
            id=item.id,
            source_type=item.source_type,
            source_name=item.source_name,
            title=item.title,
            authors=list(item.authors),
            abstract=item.abstract,
            raw_content=cached_md,
            published_at=item.published_at,
            canonical_url=item.canonical_url,
            arxiv_id=item.arxiv_id,
            pdf_url=item.pdf_url,
            related_pdf_url=item.related_pdf_url,
            github_urls=list(item.github_urls),
            categories=list(item.categories),
            upvotes=item.upvotes,
            extra={
                "hf_urls": list((item.score_breakdown or {}).get("hf_urls") or []),
                "enrichment_sources": list((item.score_breakdown or {}).get("enrichment_sources") or []),
            },
        )

        # Auto-heal truncated blog/project-page extractions & enrich linked arXiv/GitHub artifacts on rescore
        refreshed_content = False
        if item.source_type in ("blog", "tech_report") and item.canonical_url:
            body_too_short = len(cached_md.strip()) < 600
            missing_arxiv_ctx = bool(raw.arxiv_id) and "## Linked arXiv Paper" not in cached_md
            missing_gh_ctx = bool(raw.github_urls) and "## Linked GitHub Repository" not in cached_md
            if body_too_short:
                try:
                    art = fetch_article_with_meta(item.canonical_url)
                    if len(art.markdown.strip()) > len(cached_md.strip()):
                        raw.raw_content = art.markdown
                        raw.abstract = art.markdown[:2400]
                        if art.page_title and (not raw.title or raw.title == item.canonical_url):
                            raw.title = art.page_title[:180]
                        if not raw.published_at and art.published_at:
                            raw.published_at = parse_and_normalize_date(art.published_at)
                        if not raw.arxiv_id and art.arxiv_ids:
                            raw.arxiv_id = art.arxiv_ids[0]
                        if not raw.related_pdf_url and (art.pdf_urls or raw.arxiv_id):
                            raw.related_pdf_url = (
                                art.pdf_urls[0] if art.pdf_urls else f"https://arxiv.org/pdf/{raw.arxiv_id}.pdf"
                            )
                        raw.github_urls = list(dict.fromkeys(raw.github_urls + art.github_urls))
                        raw.extra["hf_urls"] = list(dict.fromkeys(list(raw.extra.get("hf_urls") or []) + art.hf_urls))
                        refreshed_content = True
                except Exception as exc:
                    logger.warning("Re-fetching webpage during rescore failed for %s: %s", item.id, exc)

            if refreshed_content or missing_arxiv_ctx or missing_gh_ctx or raw.arxiv_id or raw.github_urls:
                try:
                    enriched = enrich_raw_item_from_linked_artifacts(raw)
                    if (
                        len(enriched.raw_content) > len(raw.raw_content)
                        or enriched.authors != raw.authors
                        or enriched.abstract != raw.abstract
                        or enriched.published_at != raw.published_at
                    ):
                        raw = enriched
                        refreshed_content = True
                except Exception as exc:
                    logger.warning("Linked artifact enrichment during rescore failed for %s: %s", item.id, exc)

        ev = state.llm.evaluate_tier1(raw)
        if ev.tldr_zh.startswith("[待配置"):
            raise HTTPException(
                status_code=503,
                detail=f"AI 模型（{state.llm.provider_info()['display_name']}）暂时不可用，请检查账号登录或 API Key 配置",
            )

        score_breakdown = {
            "tier": ev.tier,
            "auto_deep_read": ev.auto_deep_read,
            "confidence": ev.confidence,
            "one_line_rationale": ev.one_line_rationale,
            "input_completeness": ev.input_completeness,
            "cap_applied": ev.cap_applied,
            "sub_scores": ev.sub_scores,
            "red_flags": ev.red_flags,
            "evidence_audit": ev.evidence_audit,
            "enrichment_sources": raw.extra.get("enrichment_sources", []),
            "hf_urls": raw.extra.get("hf_urls", []),
        }
        update_kwargs: dict = {
            "relevance_score": ev.relevance_score,
            "recommendation": ev.recommendation,
            "tldr_zh": ev.tldr_zh,
            "why_it_matters": ev.why_it_matters,
            "tags": ev.tags,
            "score_breakdown": score_breakdown,
        }
        if refreshed_content:
            update_kwargs.update(
                {
                    "authors": raw.authors,
                    "abstract": raw.abstract,
                    "published_at": parse_and_normalize_date(raw.published_at) or item.published_at,
                    "arxiv_id": raw.arxiv_id,
                    "related_pdf_url": raw.related_pdf_url,
                    "github_urls": raw.github_urls,
                    "categories": raw.categories,
                }
            )

        updated = state.repo.update_fields(item.id, **update_kwargs) or item
        if refreshed_content and raw.raw_content:
            try:
                folder = state.archive.write_item_bundle(updated, parsed_md=raw.raw_content)
                parsed_path = str(folder / "parsed.md") if (folder / "parsed.md").exists() else updated.parsed_text_path
                updated = (
                    state.repo.update_fields(
                        item.id,
                        local_dir=str(folder),
                        parsed_text_path=parsed_path,
                    )
                    or updated
                )
                chunks = chunk_markdown(
                    item_id=updated.id,
                    title=updated.title,
                    source_name=updated.source_name,
                    text=f"{updated.tldr_zh}\n\n{updated.abstract}\n\n{raw.raw_content[:12000]}",
                )
                state.vector_store.index_chunks(chunks, rebuild_fts=True)
            except Exception as exc:
                logger.warning("Failed to refresh local archive/index during rescore for %s: %s", item.id, exc)
        return updated.model_dump()

    @app.post("/api/items/rescore")
    def rescore_items(body: RescoreRequest):
        from paperflow.models import RawResearchItem

        candidates = state.repo.list_items(sort_by=body.sort_by, limit=200)
        if body.only_placeholders:
            candidates = [i for i in candidates if i.tldr_zh.startswith("[待配置") or not i.score_breakdown]
        targets = candidates[: max(1, min(body.limit, 60))]

        raw_list = []
        for item in targets:
            cached_md = ""
            for cand in (
                Path(item.parsed_text_path) if item.parsed_text_path else None,
                Path(item.local_dir) / "parsed.md" if item.local_dir else None,
            ):
                if cand and cand.is_file():
                    try:
                        cached_md = cand.read_text(encoding="utf-8")
                        break
                    except Exception:
                        pass
            raw_list.append(
                RawResearchItem(
                    id=item.id,
                    source_type=item.source_type,
                    source_name=item.source_name,
                    title=item.title,
                    authors=item.authors,
                    abstract=item.abstract,
                    raw_content=cached_md,
                    published_at=item.published_at,
                    canonical_url=item.canonical_url,
                    arxiv_id=item.arxiv_id,
                    pdf_url=item.pdf_url,
                    related_pdf_url=item.related_pdf_url,
                    github_urls=item.github_urls,
                    categories=item.categories,
                    upvotes=item.upvotes,
                    extra={
                        "hf_urls": list((item.score_breakdown or {}).get("hf_urls") or []),
                        "enrichment_sources": list((item.score_breakdown or {}).get("enrichment_sources") or []),
                    },
                )
            )
        eval_map = state.llm.evaluate_tier1_batch(raw_list, batch_size=8)

        updated = 0
        for item in targets:
            ev = eval_map.get(item.id)
            if ev and not ev.tldr_zh.startswith("[待配置"):
                state.repo.update_fields(
                    item.id,
                    relevance_score=ev.relevance_score,
                    recommendation=ev.recommendation,
                    tldr_zh=ev.tldr_zh,
                    why_it_matters=ev.why_it_matters,
                    tags=ev.tags,
                    score_breakdown={
                        "tier": ev.tier,
                        "auto_deep_read": ev.auto_deep_read,
                        "confidence": ev.confidence,
                        "one_line_rationale": ev.one_line_rationale,
                        "input_completeness": ev.input_completeness,
                        "cap_applied": ev.cap_applied,
                        "sub_scores": ev.sub_scores,
                        "red_flags": ev.red_flags,
                        "evidence_audit": ev.evidence_audit,
                        "enrichment_sources": list((item.score_breakdown or {}).get("enrichment_sources") or []),
                        "hf_urls": list((item.score_breakdown or {}).get("hf_urls") or []),
                    },
                )
                updated += 1
        return {"requested": len(targets), "updated": updated, "llm_provider": state.llm.provider}

    # --- Self-Evolving Watchlist APIs ---

    @app.get("/api/watchlist")
    def list_watchlist(
        status: SourceStatus | None = None,
        kind: SourceKind | None = None,
        topic: str | None = None,
    ):
        if kind and kind.startswith("bluesky_"):
            return []
        sources = [
            s
            for s in state.watchlist_store.list_sources(status=status, kind=kind, topic=topic)
            if not s.kind.startswith("bluesky_")
        ]
        return [s.model_dump() for s in sources]

    @app.post("/api/watchlist")
    def add_watchlist_source(body: WatchlistCreateRequest):
        import re

        if body.kind.startswith("bluesky_"):
            raise HTTPException(status_code=400, detail="Bluesky sources are disabled")
        src_id = body.id.strip() or re.sub(r"[^a-z0-9]+", "_", body.name.lower()).strip("_")[:48]
        src = WatchlistSource(
            id=src_id,
            name=body.name,
            kind=body.kind,
            url=body.url,
            handle=body.handle,
            link_pattern=body.link_pattern,
            topics=body.topics,
            pinned=body.pinned,
            max_items=body.max_items,
            discovered_from="manual",
            notes=body.notes,
        )
        checker = SourceHealthChecker(state.social_cfg)
        health_res = checker.check(src)
        if health_res.discovered_rss_url and src.kind == "web_index":
            src.kind = "rss"
            src.url = health_res.discovered_rss_url
        state.watchlist_store.upsert_source(src)
        return {"source": src.model_dump(), "health": health_res.model_dump()}

    @app.patch("/api/watchlist/{source_id}")
    def patch_watchlist_source(source_id: str, body: WatchlistPatchRequest):
        src = state.watchlist_store.get_source(source_id)
        if not src:
            raise HTTPException(status_code=404, detail="Watchlist source not found")
        updates = {k: v for k, v in body.model_dump().items() if v is not None}
        updated = src.model_copy(update=updates)
        state.watchlist_store.upsert_source(updated)
        return updated.model_dump()

    @app.post("/api/watchlist/{source_id}/health-check")
    def check_watchlist_source(source_id: str):
        src = state.watchlist_store.get_source(source_id)
        if not src:
            raise HTTPException(status_code=404, detail="Watchlist source not found")
        checker = SourceHealthChecker(state.social_cfg)
        res = checker.check(src)
        return res.model_dump()

    @app.post("/api/watchlist/evolve")
    def evolve_watchlist(body: WatchlistEvolveRequest | None = None):
        dry = body.dry_run if body else False
        report = state.watchlist_evolver.evolve(dry_run=dry)
        return report.model_dump()

    @app.get("/api/watchlist/evolution-log")
    def watchlist_evolution_log(limit: int = 50):
        events = state.watchlist_store.list_evolution_log(limit=limit)
        return [e.model_dump() for e in events]

    # --- Focus Directions, Semantic Filter & Weekly Topic Radar APIs ---

    @app.get("/api/interests/profile")
    def get_focus_profile():
        cron = settings.config.topic_discovery.cron
        tz_name = settings.config.schedule.timezone
        latest_run = state.interest_profile_store.get_latest_discovery_run()
        pending = state.interest_profile_store.list_proposals(status="pending", limit=200)
        return {
            "profile_version": state.interest_profile_store.get_profile_version(),
            "topics": [t.model_dump() for t in state.interest_profile_store.list_topics(active_only=False)],
            "anti_rules": [
                r.model_dump() for r in state.interest_profile_store.list_anti_rules(active_only=False)
            ],
            "schedule": {
                "cron": cron,
                "timezone": tz_name,
                "next_run_at": compute_next_cron_iso(cron, tz_name),
                "last_run": latest_run.model_dump() if latest_run else None,
            },
            "pending_proposals_count": len(pending),
        }

    @app.post("/api/interests/topics/optimize")
    def optimize_focus_topic_draft(body: FocusTopicOptimizeRequest):
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Topic name is required")
        draft = FocusTopicDraft(
            id=body.id.strip(),
            name=name,
            description=(body.description or "").strip(),
            aliases=list(body.aliases or []),
            arxiv_terms=list(body.arxiv_terms or []),
            x_query_terms=list(body.x_query_terms or []),
            category=body.category or "emerging",
            active=True if body.active is None else body.active,
        )
        outcome = state.topic_optimizer.optimize(
            draft,
            preserve_id=draft.id or None,
            existing_source="user",
        )
        return {
            "topic": outcome.topic.model_dump(),
            "optimization": outcome.optimization.model_dump(),
        }

    @app.post("/api/interests/topics")
    def create_focus_topic(body: FocusTopicCreateRequest):
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Topic name is required")
        if body.auto_optimize:
            draft = FocusTopicDraft(
                id=body.id.strip(),
                name=name,
                description=body.description.strip(),
                aliases=list(body.aliases),
                arxiv_terms=list(body.arxiv_terms),
                x_query_terms=list(body.x_query_terms),
                category=body.category,
                active=body.active,
            )
            outcome = state.topic_optimizer.optimize(draft, existing_source="user")
            topic = outcome.topic
            opt_report = outcome.optimization
        else:
            topic_id = _slugify(body.id or name)
            topic = FocusTopic(
                id=topic_id,
                name=name,
                description=body.description.strip(),
                aliases=body.aliases,
                arxiv_terms=body.arxiv_terms,
                x_query_terms=body.x_query_terms,
                category=body.category,
                active=body.active,
                source="user",
            )
            opt_report = TopicOptimizationReport(
                optimized=False,
                mode="skipped",
                provider=state.llm.provider,
                summary_zh="已按原始输入保存关注方向（未启用自动语义优化）。",
                arxiv_query_preview=state.interest_profile_store.build_topic_arxiv_query(topic),
                x_query_preview=state.interest_profile_store._build_focus_x_query(topic),
            )
        saved = state.interest_profile_store.upsert_topic(topic, bump_version=True)
        scope_sync = state.interest_profile_store.sync_scopes(
            watchlist_store=state.watchlist_store,
            config_path=settings.config_path,
        )
        # Refresh query previews against the persisted normalized topic
        opt_report = opt_report.model_copy(
            update={
                "arxiv_query_preview": state.interest_profile_store.build_topic_arxiv_query(saved),
                "x_query_preview": state.interest_profile_store._build_focus_x_query(saved),
            }
        )
        return {
            "topic": saved.model_dump(),
            "profile_version": state.interest_profile_store.get_profile_version(),
            "scope_sync": scope_sync,
            "optimization": opt_report.model_dump(),
        }

    @app.post("/api/interests/topics/{topic_id}/optimize")
    def optimize_existing_focus_topic(
        topic_id: str,
        body: FocusTopicOptimizeRequest | None = None,
    ):
        existing = state.interest_profile_store.get_topic(topic_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Focus topic not found")
        req = body or FocusTopicOptimizeRequest()
        draft = FocusTopicDraft(
            id=existing.id,
            name=(req.name.strip() if req.name and req.name.strip() else existing.name),
            description=(
                req.description.strip()
                if req.description is not None
                else existing.description
            ),
            aliases=(list(req.aliases) if req.aliases is not None else list(existing.aliases)),
            arxiv_terms=(
                list(req.arxiv_terms)
                if req.arxiv_terms is not None
                else list(existing.arxiv_terms)
            ),
            x_query_terms=(
                list(req.x_query_terms)
                if req.x_query_terms is not None
                else list(existing.x_query_terms)
            ),
            category=req.category or existing.category,
            active=existing.active if req.active is None else req.active,
        )
        outcome = state.topic_optimizer.optimize(
            draft,
            preserve_id=existing.id,
            existing_source=existing.source,
        )
        saved = state.interest_profile_store.upsert_topic(outcome.topic, bump_version=True)
        scope_sync = state.interest_profile_store.sync_scopes(
            watchlist_store=state.watchlist_store,
            config_path=settings.config_path,
        )
        opt_report = outcome.optimization.model_copy(
            update={
                "arxiv_query_preview": state.interest_profile_store.build_topic_arxiv_query(saved),
                "x_query_preview": state.interest_profile_store._build_focus_x_query(saved),
            }
        )
        return {
            "topic": saved.model_dump(),
            "profile_version": state.interest_profile_store.get_profile_version(),
            "scope_sync": scope_sync,
            "optimization": opt_report.model_dump(),
        }

    @app.patch("/api/interests/topics/{topic_id}")
    def patch_focus_topic(topic_id: str, body: FocusTopicPatchRequest):
        existing = state.interest_profile_store.get_topic(topic_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Focus topic not found")
        updates = {
            k: v
            for k, v in body.model_dump().items()
            if v is not None and k != "auto_optimize"
        }
        updated = existing.model_copy(update=updates)
        opt_report: TopicOptimizationReport | None = None
        if body.auto_optimize:
            draft = FocusTopicDraft(
                id=updated.id,
                name=updated.name,
                description=updated.description,
                aliases=list(updated.aliases),
                arxiv_terms=list(updated.arxiv_terms),
                x_query_terms=list(updated.x_query_terms),
                category=updated.category,
                active=updated.active,
            )
            outcome = state.topic_optimizer.optimize(
                draft,
                preserve_id=existing.id,
                existing_source=existing.source,
            )
            updated = outcome.topic
            opt_report = outcome.optimization
        saved = state.interest_profile_store.upsert_topic(updated, bump_version=True)
        scope_sync = state.interest_profile_store.sync_scopes(
            watchlist_store=state.watchlist_store,
            config_path=settings.config_path,
        )
        resp: dict = {
            "topic": saved.model_dump(),
            "profile_version": state.interest_profile_store.get_profile_version(),
            "scope_sync": scope_sync,
        }
        if opt_report is not None:
            opt_report = opt_report.model_copy(
                update={
                    "arxiv_query_preview": state.interest_profile_store.build_topic_arxiv_query(saved),
                    "x_query_preview": state.interest_profile_store._build_focus_x_query(saved),
                }
            )
            resp["optimization"] = opt_report.model_dump()
        return resp

    @app.delete("/api/interests/topics/{topic_id}")
    def delete_focus_topic(topic_id: str):
        deleted = state.interest_profile_store.delete_topic(topic_id, bump_version=True)
        if not deleted:
            raise HTTPException(status_code=404, detail="Focus topic not found")
        scope_sync = state.interest_profile_store.sync_scopes(
            watchlist_store=state.watchlist_store,
            config_path=settings.config_path,
        )
        return {
            "deleted": True,
            "profile_version": state.interest_profile_store.get_profile_version(),
            "scope_sync": scope_sync,
        }

    @app.post("/api/interests/anti-rules")
    def create_anti_rule(body: AntiRuleCreateRequest):
        label = body.label.strip()
        if not label:
            raise HTTPException(status_code=400, detail="Anti-rule label is required")
        rule_id = _slugify(body.id or label)
        rule = AntiInterestRule(
            id=rule_id,
            label=label,
            description=body.description.strip(),
            active=body.active,
            source="user",
        )
        saved = state.interest_profile_store.upsert_anti_rule(rule, bump_version=True)
        state.interest_profile_store.sync_scopes(
            watchlist_store=None,
            config_path=settings.config_path,
        )
        return {
            "rule": saved.model_dump(),
            "profile_version": state.interest_profile_store.get_profile_version(),
        }

    @app.patch("/api/interests/anti-rules/{rule_id}")
    def patch_anti_rule(rule_id: str, body: AntiRulePatchRequest):
        existing = state.interest_profile_store.get_anti_rule(rule_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="Anti-interest rule not found")
        updates = {k: v for k, v in body.model_dump().items() if v is not None}
        updated = existing.model_copy(update=updates)
        saved = state.interest_profile_store.upsert_anti_rule(updated, bump_version=True)
        state.interest_profile_store.sync_scopes(
            watchlist_store=None,
            config_path=settings.config_path,
        )
        return {
            "rule": saved.model_dump(),
            "profile_version": state.interest_profile_store.get_profile_version(),
        }

    @app.delete("/api/interests/anti-rules/{rule_id}")
    def delete_anti_rule(rule_id: str):
        deleted = state.interest_profile_store.delete_anti_rule(rule_id, bump_version=True)
        if not deleted:
            raise HTTPException(status_code=404, detail="Anti-interest rule not found")
        state.interest_profile_store.sync_scopes(
            watchlist_store=None,
            config_path=settings.config_path,
        )
        return {
            "deleted": True,
            "profile_version": state.interest_profile_store.get_profile_version(),
        }

    @app.get("/api/interests/proposals")
    def list_topic_proposals(
        status: str = "pending",
        limit: int = Query(default=50, le=200),
    ):
        props = state.interest_profile_store.list_proposals(status=status, limit=limit)
        return [p.model_dump() for p in props]

    @app.post("/api/interests/discover")
    def discover_topics(body: DiscoverTopicsRequest | None = None):
        req = body or DiscoverTopicsRequest()
        try:
            run, proposals = state.topic_radar.run_weekly_discovery(
                force=req.force,
                max_proposals=req.max_proposals,
                dry_run=req.dry_run,
                scan_live=req.scan_live,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {
            "run": run.model_dump(),
            "proposals": [p.model_dump() for p in proposals],
        }

    @app.post("/api/interests/proposals/review")
    def review_topic_proposals(body: ReviewProposalsRequest):
        return state.interest_profile_store.review_proposals(
            accept_ids=body.accept_ids,
            dismiss_ids=body.dismiss_ids,
            watchlist_store=state.watchlist_store,
            config_path=settings.config_path,
        )

    @app.get("/api/interests/rejections")
    def list_screened_rejections(
        limit: int = Query(default=60, le=500),
        source_type: str | None = None,
    ):
        clean_type = None if (not source_type or source_type.strip().lower() == "all") else source_type.strip()
        rejs = state.interest_profile_store.list_rejections(limit=limit, source_type=clean_type)
        return [r.model_dump() for r in rejs]

    @app.post("/api/interests/rejections/{item_id}/rescue")
    def rescue_screened_rejection(item_id: str, body: RescueRejectionRequest | None = None):
        req = body or RescueRejectionRequest()
        rej = state.interest_profile_store.delete_rejection(item_id)
        if rej is None:
            raise HTTPException(status_code=404, detail="Screened rejection not found")
        rescued_item = None
        if req.ingest and rej.canonical_url:
            try:
                rescued_item = state.pipeline.ingest_url(rej.canonical_url, deep_read=False)
            except Exception as exc:
                logger.warning(
                    "Rescued rejection %s from cache, but live URL ingest failed (%s): %s",
                    item_id,
                    rej.canonical_url,
                    exc,
                )
        return {
            "rescued": True,
            "item": rescued_item.model_dump() if rescued_item else None,
        }

    @app.post("/api/interests/audit-existing")
    def audit_existing_items(body: AuditExistingRequest | None = None):
        req = body or AuditExistingRequest()
        return state.semantic_filter.audit_existing_items(
            state.repo,
            state.vector_store,
            source_types=tuple(req.source_types),
            dry_run=req.dry_run,
            preserve_starred=req.preserve_starred,
        )

    # --- Ingest & Drive Sync ---

    @app.post("/api/ingest/run")
    def run_ingest(body: IngestRequest, background_tasks: BackgroundTasks, sync: bool = True):
        if sync:
            return state.pipeline.run_daily(
                sources=body.sources,
                auto_deep_read=body.auto_deep_read,
                max_new_items=body.max_new_items,
            )
        background_tasks.add_task(
            state.pipeline.run_daily,
            sources=body.sources,
            auto_deep_read=body.auto_deep_read,
            max_new_items=body.max_new_items,
        )
        return {"status": "scheduled"}

    @app.post("/api/ingest/url")
    def add_url(body: AddUrlRequest):
        try:
            item = state.pipeline.ingest_url(body.url, deep_read=body.deep_read)
            return item.model_dump()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sync/gdrive")
    def sync_gdrive(dry_run: bool = False):
        return state.archive.sync_to_gdrive(repo=state.repo, dry_run=dry_run)

    return app
