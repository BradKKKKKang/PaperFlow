from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServer

from paperflow.config import load_settings
from paperflow.connectors.notion import NotionConnector
from paperflow.connectors.obsidian import ObsidianConnector
from paperflow.llm.client import LLMClient
from paperflow.llm.embeddings import build_embedder
from paperflow.pipeline.app_settings import AppSettingsManager
from paperflow.pipeline.daily import DailyPipeline
from paperflow.pipeline.deep_read import DeepReader
from paperflow.pipeline.interest_profile import FocusTopic, InterestProfileStore, TopicCategory, _slugify
from paperflow.pipeline.semantic_filter import SemanticContentFilter
from paperflow.pipeline.topic_optimizer import FocusTopicDraft, FocusTopicOptimizer
from paperflow.pipeline.topic_radar import TopicRadar
from paperflow.storage.gdrive_sync import ArchiveManager
from paperflow.storage.lancedb_store import LanceDBStore
from paperflow.storage.sqlite_repo import SQLiteRepository

mcp = _MCPServer("paperflow")


def _services():
    settings = load_settings()
    repo = SQLiteRepository(settings.sqlite_path)
    app_settings = AppSettingsManager(settings, repo)
    embedder = build_embedder(settings)
    vector_store = LanceDBStore(settings.lancedb_dir, embedder)
    llm = LLMClient(settings, runtime_overrides=app_settings.get_llm_runtime_overrides())
    app_settings.apply_to_runtime(llm)
    profile_store = InterestProfileStore(settings.sqlite_path)
    llm.set_profile_provider(
        lambda: (
            profile_store.render_interests_prompt(),
            profile_store.render_anti_interests_prompt(),
        )
    )
    semantic_filter = SemanticContentFilter(profile_store, llm, settings.config.semantic_filter)
    archive = ArchiveManager(settings)
    deep_reader = DeepReader(settings, repo, vector_store, llm, archive)
    pipeline = DailyPipeline(
        settings,
        repo,
        vector_store,
        llm,
        archive,
        deep_reader,
        interest_profile_store=profile_store,
        semantic_filter=semantic_filter,
    )
    return settings, repo, vector_store, llm, archive, deep_reader, pipeline


@mcp.tool()
def search_papers(query: str, limit: int = 8, mode: str = "hybrid") -> str:
    """Search the local PaperFlow library using hybrid (vector + BM25) and SQLite FTS5 search."""
    _, repo, vector_store, *_ = _services()
    hits = vector_store.search(query, limit=limit, mode=mode)
    if not hits:
        fts = repo.fts_search(query, limit=limit)
        payload = [
            {
                "id": item.id,
                "title": item.title,
                "source": item.source_name,
                "score": item.relevance_score,
                "tldr_zh": item.tldr_zh,
                "url": item.canonical_url,
            }
            for item, _ in fts
        ]
    else:
        payload = []
        for h in hits:
            item = repo.get_item(h.item_id)
            payload.append(
                {
                    "id": h.item_id,
                    "title": h.title,
                    "source": h.source_name,
                    "search_score": h.score,
                    "relevance_score": item.relevance_score if item else 0.0,
                    "tldr_zh": item.tldr_zh if item else "",
                    "snippet": h.snippet,
                    "url": item.canonical_url if item else "",
                }
            )
    return json.dumps(payload, ensure_ascii=False, indent=2)


@mcp.tool()
def get_daily_digest(date: str = "") -> str:
    """Get the PaperFlow daily digest for YYYY-MM-DD (defaults to latest digest)."""
    settings, repo, *_ = _services()
    if not date:
        tz = ZoneInfo(settings.config.schedule.timezone)
        date = datetime.now(tz).strftime("%Y-%m-%d")
    digest = repo.get_digest(date)
    if not digest:
        digests = repo.list_digests(limit=1)
        if not digests:
            return "No daily digests found yet. Run `paperflow ingest` first."
        digest = digests[0]
    items = [repo.get_item(iid) for iid in digest.item_ids[:20]]
    return json.dumps(
        {
            "date": digest.date,
            "stats": digest.stats,
            "items": [
                {
                    "id": it.id,
                    "title": it.title,
                    "source": it.source_name,
                    "score": it.relevance_score,
                    "recommendation": it.recommendation,
                    "tldr_zh": it.tldr_zh,
                    "tags": it.tags,
                    "url": it.canonical_url,
                }
                for it in items
                if it is not None
            ],
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def get_paper_detail(item_id: str) -> str:
    """Get full metadata, Tier-1 TL;DR, Tier-2 deep summary, and quick notes for a paper or blog item."""
    _, repo, *_ = _services()
    item = repo.get_item(item_id)
    if not item:
        return f"Item not found: {item_id}"
    return item.model_dump_json(indent=2)


@mcp.tool()
def trigger_deep_summary(item_id: str, heavy_model: bool = False) -> str:
    """Generate a Tier-2 deep reading card using skills/paper-summarizer/SKILL.md and the active AI model."""
    _, _, _, _, _, deep_reader, _ = _services()
    item = deep_reader.summarize_item(item_id, use_heavy_model=heavy_model)
    return item.deep_summary_md


@mcp.tool()
def ask_paper_library(question: str, top_k: int = 8) -> str:
    """Ask a cross-paper research question grounded in your local PaperFlow library."""
    _, repo, vector_store, llm, *_ = _services()
    hits = vector_store.search(question, limit=top_k, mode="hybrid")
    contexts = [h.model_dump() for h in hits]
    if not contexts:
        return "No relevant passages found in local PaperFlow library."
    return llm.answer_library_question(question, contexts)


@mcp.tool()
def export_to_note(item_id: str, target: str = "obsidian") -> str:
    """Export a paper or blog item to Notion (`target='notion'`) or Obsidian (`target='obsidian'`)."""
    settings, repo, *_ = _services()
    item = repo.get_item(item_id)
    if not item:
        return f"Item not found: {item_id}"
    if target == "notion":
        res = NotionConnector(settings).export_item(item)
        repo.update_fields(item_id, notion_page_id=res["notion_page_id"], notion_url=res["notion_url"])
        return json.dumps(res, ensure_ascii=False, indent=2)
    res = ObsidianConnector(settings).export_item(item)
    repo.update_fields(item_id, obsidian_rel_path=res["obsidian_rel_path"])
    return json.dumps(res, ensure_ascii=False, indent=2)


@mcp.tool()
def ingest_url(url: str, deep_read: bool = False) -> str:
    """Ingest a specific arXiv paper URL or research blog URL into PaperFlow."""
    *_, pipeline = _services()
    item = pipeline.ingest_url(url, deep_read=deep_read)
    return item.model_dump_json(indent=2)


@mcp.tool()
def generate_paper_diagram(item_id: str, style: str = "paper-figure", force: bool = False) -> str:
    """Generate a 16:9 SVG method diagram for a paper using zsyggg/paper-craft-skills and the active AI model."""
    settings, repo, _, llm, archive, _, _ = _services()
    from paperflow.pipeline.diagram_gen import DiagramGenerator

    gen = DiagramGenerator(settings, llm, repo, archive)
    item = gen.generate_for_item(item_id, style=style, force=force)  # type: ignore[arg-type]
    return json.dumps(
        {
            "item_id": item.id,
            "diagram_style": item.diagram_style,
            "diagram_status": item.diagram_status,
            "svg_length": len(item.diagram_svg),
            "local_dir": item.local_dir,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def list_watchlist(status: str = "active", topic: str = "") -> str:
    """List PaperFlow's self-evolving watchlist sources (blogs, GitHub repos, X)."""
    settings, *_ = _services()
    from paperflow.pipeline.watchlist_evolver import WatchlistStore

    store = WatchlistStore(settings.sqlite_path)
    sources = [
        s
        for s in store.list_sources(
            status=status if status else None,  # type: ignore[arg-type]
            topic=topic or None,
        )
        if not s.kind.startswith("bluesky_")
    ]
    return json.dumps([s.model_dump() for s in sources[:50]], ensure_ascii=False, indent=2)


@mcp.tool()
def evolve_watchlist(dry_run: bool = True) -> str:
    """Run the self-evolving watchlist agent to discover/vet frontier sources and prune dead ones."""
    settings, _, _, llm, _, _, pipeline = _services()
    from paperflow.pipeline.watchlist_evolver import SocialBackendConfig, WatchlistEvolver, WatchlistStore

    store = WatchlistStore(settings.sqlite_path)
    evolver = WatchlistEvolver(
        store,
        llm=llm,
        social_cfg=SocialBackendConfig(
            x_bearer_token=settings.env.x_bearer_token,
            rsshub_base_url=settings.env.rsshub_base_url,
        ),
        research_interests=settings.config.profile.research_interests,
        interest_profile_store=pipeline.interest_profile_store,
    )
    return evolver.evolve(dry_run=dry_run).model_dump_json(indent=2)


@mcp.tool()
def get_focus_profile() -> str:
    """Return active PaperFlow Focus Directions, Anti-Interest Rules, and pending weekly proposals."""
    _, _, _, _, _, _, pipeline = _services()
    store = pipeline.interest_profile_store
    assert store is not None
    pending = store.list_proposals(status="pending", limit=50)
    payload = {
        "profile_version": store.get_profile_version(),
        "topics": [t.model_dump() for t in store.list_topics(active_only=True)],
        "anti_rules": [r.model_dump() for r in store.list_anti_rules(active_only=True)],
        "pending_proposals_count": len(pending),
        "pending_proposals": [p.model_dump() for p in pending],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


@mcp.tool()
def discover_weekly_topics(force: bool = False, dry_run: bool = False) -> str:
    """Run PaperFlow's weekly TopicRadar discovery to propose emerging Robotics/AI focus directions."""
    settings, repo, _, llm, _, _, pipeline = _services()
    store = pipeline.interest_profile_store
    assert store is not None
    radar = TopicRadar(settings, store, repo, llm)
    run, proposals = radar.run_weekly_discovery(force=force, dry_run=dry_run)
    return json.dumps(
        {
            "run": run.model_dump(),
            "proposals": [p.model_dump() for p in proposals],
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def add_focus_topic(
    name: str,
    description: str = "",
    aliases: list[str] | None = None,
    arxiv_terms: list[str] | None = None,
    x_query_terms: list[str] | None = None,
    category: str = "emerging",
    auto_optimize: bool = True,
) -> str:
    """Add a new Focus Direction with automatic AI semantic, arXiv, and X query optimization."""
    settings, _, _, llm, _, _, pipeline = _services()
    store = pipeline.interest_profile_store
    assert store is not None
    from paperflow.pipeline.watchlist_evolver import WatchlistStore

    cat_clean: TopicCategory = (
        category if category in ("core", "emerging", "adjacent") else "emerging"  # type: ignore[assignment]
    )
    draft = FocusTopicDraft(
        name=name.strip(),
        description=description.strip(),
        aliases=list(aliases or []),
        arxiv_terms=list(arxiv_terms or []),
        x_query_terms=list(x_query_terms or []),
        category=cat_clean,
    )
    if auto_optimize:
        outcome = FocusTopicOptimizer(store, llm).optimize(draft, existing_source="user")
        topic = outcome.topic
        opt_payload = outcome.optimization.model_dump()
    else:
        topic = FocusTopic(
            id=_slugify(draft.name),
            name=draft.name,
            description=draft.description,
            aliases=draft.aliases,
            arxiv_terms=draft.arxiv_terms,
            x_query_terms=draft.x_query_terms,
            category=draft.category,
            source="user",
        )
        opt_payload = {
            "optimized": False,
            "mode": "skipped",
            "arxiv_query_preview": store.build_topic_arxiv_query(topic),
            "x_query_preview": store._build_focus_x_query(topic),
        }

    saved = store.upsert_topic(topic, bump_version=True)
    wl = WatchlistStore(settings.sqlite_path)
    scope_sync = store.sync_scopes(watchlist_store=wl, config_path=settings.config_path)
    return json.dumps(
        {
            "topic": saved.model_dump(),
            "profile_version": store.get_profile_version(),
            "scope_sync": scope_sync,
            "optimization": opt_payload,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def optimize_focus_topic(topic_id: str, dry_run: bool = False) -> str:
    """Run semantic, arXiv, and X query optimization on an existing PaperFlow Focus Direction."""
    settings, _, _, llm, _, _, pipeline = _services()
    store = pipeline.interest_profile_store
    assert store is not None
    existing = store.get_topic(topic_id)
    if existing is None:
        return json.dumps({"error": f"Focus topic not found: {topic_id}"}, ensure_ascii=False)

    draft = FocusTopicDraft(
        id=existing.id,
        name=existing.name,
        description=existing.description,
        aliases=list(existing.aliases),
        arxiv_terms=list(existing.arxiv_terms),
        x_query_terms=list(existing.x_query_terms),
        category=existing.category,
        active=existing.active,
    )
    outcome = FocusTopicOptimizer(store, llm).optimize(
        draft,
        preserve_id=existing.id,
        existing_source=existing.source,
    )
    if dry_run:
        return json.dumps(
            {
                "dry_run": True,
                "topic": outcome.topic.model_dump(),
                "optimization": outcome.optimization.model_dump(),
            },
            ensure_ascii=False,
            indent=2,
        )

    from paperflow.pipeline.watchlist_evolver import WatchlistStore

    saved = store.upsert_topic(outcome.topic, bump_version=True)
    wl = WatchlistStore(settings.sqlite_path)
    scope_sync = store.sync_scopes(watchlist_store=wl, config_path=settings.config_path)
    return json.dumps(
        {
            "topic": saved.model_dump(),
            "profile_version": store.get_profile_version(),
            "scope_sync": scope_sync,
            "optimization": outcome.optimization.model_dump(),
        },
        ensure_ascii=False,
        indent=2,
    )


def run_mcp_stdio() -> None:
    mcp.run(transport="stdio")
