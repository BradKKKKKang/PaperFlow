from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime, timezone
from typing import Optional

import typer
import uvicorn
from rich.console import Console
from rich.table import Table

from paperflow.config import enforce_loopback_host, load_settings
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

app = typer.Typer(help="PaperFlow: Local-first AI paper & research blog pipeline.")
console = Console()


def _bootstrap():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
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


@app.command()
def ingest(
    sources: Optional[str] = typer.Option(None, help="Comma-separated sources: arxiv,huggingface,blogs,social"),
    auto_deep_read: bool = typer.Option(False, help="Auto-run Tier-2 deep summary on top papers"),
    max_new: Optional[int] = typer.Option(None, help="Cap new items processed in this run"),
) -> None:
    """Fetch new papers, blogs & social posts, semantically screen, score with paper-scoring SKILL, and index."""
    settings, repo, vector_store, llm, archive, deep_reader, base_pipeline = _bootstrap()
    from paperflow.pipeline.watchlist_evolver import WatchlistStore

    wl = WatchlistStore(settings.sqlite_path)
    if not wl.list_sources() and settings.watchlist_seed_path.is_file():
        wl.seed_from_yaml(settings.watchlist_seed_path)
    pipeline = DailyPipeline(
        settings,
        repo,
        vector_store,
        llm,
        archive,
        deep_reader,
        watchlist_store=wl,
        interest_profile_store=base_pipeline.interest_profile_store,
        semantic_filter=base_pipeline.semantic_filter,
    )
    src_list = [s.strip() for s in sources.split(",") if s.strip()] if sources else None
    result = pipeline.run_daily(sources=src_list, auto_deep_read=auto_deep_read, max_new_items=max_new)
    console.print_json(json.dumps(result, ensure_ascii=False))


@app.command("diagram")
def generate_diagram_cmd(
    item_id: str,
    style: str = typer.Option("paper-figure", help="paper-figure | sketchnote"),
    force: bool = typer.Option(False, help="Regenerate even if cached"),
) -> None:
    """Generate a 16:9 SVG method diagram using zsyggg/paper-craft-skills and the active AI model."""
    settings, repo, _, llm, archive, _, _ = _bootstrap()
    from paperflow.pipeline.diagram_gen import DiagramGenerator

    gen = DiagramGenerator(settings, llm, repo, archive)
    item = gen.generate_for_item(item_id, style=style, force=force)  # type: ignore[arg-type]
    console.print(f"[green]Diagram generated ({item.diagram_style}):[/green] {len(item.diagram_svg)} chars -> {item.local_dir}")


@app.command("evolve-watchlist")
def evolve_watchlist_cmd(
    dry_run: bool = typer.Option(False, help="Preview watchlist evolution without writing changes"),
) -> None:
    """Run the periodic self-evolving watchlist agent (mine corpus, vet with AI, health-check, prune)."""
    settings, _, _, llm, _, _, base_pipeline = _bootstrap()
    from paperflow.pipeline.watchlist_evolver import SocialBackendConfig, WatchlistEvolver, WatchlistStore

    store = WatchlistStore(settings.sqlite_path)
    if not store.list_sources() and settings.watchlist_seed_path.is_file():
        store.seed_from_yaml(settings.watchlist_seed_path)
    evolver = WatchlistEvolver(
        store,
        llm=llm,
        social_cfg=SocialBackendConfig(
            x_bearer_token=settings.env.x_bearer_token,
            rsshub_base_url=settings.env.rsshub_base_url,
        ),
        research_interests=settings.config.profile.research_interests,
        interest_profile_store=base_pipeline.interest_profile_store,
    )
    report = evolver.evolve(dry_run=dry_run)
    console.print_json(report.model_dump_json())


@app.command("discover-topics")
def discover_topics_cmd(
    force: bool = typer.Option(False, help="Bypass 24h idempotency guard and run immediately"),
    dry_run: bool = typer.Option(False, help="Preview discovered proposals without persisting to SQLite"),
    max_proposals: Optional[int] = typer.Option(None, help="Maximum number of proposals to generate"),
    no_live_scan: bool = typer.Option(False, help="Skip live arXiv/HF API scans and use local corpus only"),
) -> None:
    """Run PaperFlow's weekly emerging research topic discovery (TopicRadar)."""
    settings, repo, _, llm, _, _, base_pipeline = _bootstrap()
    assert base_pipeline.interest_profile_store is not None
    radar = TopicRadar(settings, base_pipeline.interest_profile_store, repo, llm)
    run, proposals = radar.run_weekly_discovery(
        force=force,
        max_proposals=max_proposals,
        dry_run=dry_run,
        scan_live=False if no_live_scan else None,
    )
    payload = {
        "run": run.model_dump(),
        "proposals": [p.model_dump() for p in proposals],
    }
    console.print_json(json.dumps(payload, ensure_ascii=False))


@app.command("audit-db")
def audit_db_cmd(
    sources: str = typer.Option("social,blog", help="Comma-separated source_types to audit (e.g. social,blog,paper)"),
    dry_run: bool = typer.Option(False, help="Preview audit without deleting items (default unless --apply)"),
    apply: bool = typer.Option(False, help="Delete rejected items from SQLite & LanceDB (backs up SQLite first)"),
    include_starred: bool = typer.Option(False, help="Also audit starred and deep-read items"),
) -> None:
    """Audit existing SQLite/LanceDB items with SemanticContentFilter and optionally purge off-topic noise."""
    settings, repo, vector_store, _, _, _, base_pipeline = _bootstrap()
    assert base_pipeline.semantic_filter is not None
    effective_dry_run = (not apply) or dry_run
    source_types = tuple(s.strip() for s in sources.split(",") if s.strip()) or ("social", "blog")

    backup_path = ""
    if not effective_dry_run and settings.sqlite_path.exists():
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_file = settings.sqlite_path.with_name(f"{settings.sqlite_path.stem}.backup_{ts}.db")
        shutil.copy2(settings.sqlite_path, backup_file)
        backup_path = str(backup_file)
        console.print(f"[cyan]SQLite backup created:[/cyan] {backup_path}")

    res = base_pipeline.semantic_filter.audit_existing_items(
        repo,
        vector_store,
        source_types=source_types,
        dry_run=effective_dry_run,
        preserve_starred=not include_starred,
    )
    if backup_path:
        res["backup_path"] = backup_path
    console.print(
        f"[bold]Audit ({'DRY-RUN' if effective_dry_run else 'APPLIED'})[/bold]: "
        f"checked={res['total_checked']}, preserved={res['preserved_count']}, "
        f"kept={res['kept_count']}, rejected={res['rejected_count']}, deleted={res['deleted_count']}"
    )
    console.print_json(json.dumps(res, ensure_ascii=False))


@app.command("focus-profile")
def focus_profile_cmd() -> None:
    """Display active Focus Directions, Anti-Interest Rules, profile version, and pending proposals count."""
    _, _, _, _, _, _, base_pipeline = _bootstrap()
    store = base_pipeline.interest_profile_store
    assert store is not None
    summary = store.health_summary()
    topics = store.list_topics(active_only=True)
    anti_rules = store.list_anti_rules(active_only=True)

    console.print(
        f"[bold cyan]PaperFlow Focus Profile[/bold cyan] "
        f"v{summary['profile_version']} | active_topics={summary['active_topics_count']} | "
        f"pending_proposals={summary['pending_proposals_count']}"
    )

    topic_table = Table(title="Active Focus Directions")
    topic_table.add_column("ID", style="cyan")
    topic_table.add_column("Category", style="magenta")
    topic_table.add_column("Name")
    topic_table.add_column("Aliases")
    for t in topics:
        topic_table.add_row(t.id, t.category, t.name, ", ".join(t.aliases[:5]))
    console.print(topic_table)

    anti_table = Table(title="Active Anti-Interest Rules")
    anti_table.add_column("ID", style="yellow")
    anti_table.add_column("Label")
    anti_table.add_column("Description")
    for r in anti_rules:
        anti_table.add_row(r.id, r.label, r.description[:100])
    console.print(anti_table)


@app.command("add-topic")
def add_topic_cmd(
    name: str,
    description: str = typer.Option("", "--desc", "-d", help="Optional brief/natural-language scope description"),
    category: str = typer.Option("emerging", "--category", "-c", help="core | emerging | adjacent"),
    aliases: str = typer.Option("", "--aliases", help="Comma-separated optional aliases"),
    arxiv_terms: str = typer.Option("", "--arxiv", help="Comma-separated optional arXiv terms"),
    x_terms: str = typer.Option("", "--x", help="Comma-separated optional X query terms"),
    no_optimize: bool = typer.Option(False, "--no-optimize", help="Save verbatim without AI semantic/query optimization"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview optimized topic & queries without writing to SQLite"),
) -> None:
    """Add a new Focus Direction with automatic AI semantic, arXiv, and X query optimization."""
    settings, _, _, llm, _, _, base_pipeline = _bootstrap()
    store = base_pipeline.interest_profile_store
    assert store is not None
    from paperflow.pipeline.watchlist_evolver import WatchlistStore

    cat_clean: TopicCategory = (
        category if category in ("core", "emerging", "adjacent") else "emerging"  # type: ignore[assignment]
    )
    parse_csv = lambda s: [p.strip() for p in s.replace("，", ",").split(",") if p.strip()]
    draft = FocusTopicDraft(
        name=name.strip(),
        description=description.strip(),
        aliases=parse_csv(aliases),
        arxiv_terms=parse_csv(arxiv_terms),
        x_query_terms=parse_csv(x_terms),
        category=cat_clean,
    )
    if no_optimize:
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
    else:
        optimizer = FocusTopicOptimizer(store, llm)
        outcome = optimizer.optimize(draft, existing_source="user")
        topic = outcome.topic
        opt_payload = outcome.optimization.model_dump()

    if dry_run:
        console.print_json(json.dumps({"dry_run": True, "topic": topic.model_dump(), "optimization": opt_payload}, ensure_ascii=False))
        return

    saved = store.upsert_topic(topic, bump_version=True)
    wl = WatchlistStore(settings.sqlite_path)
    scope_sync = store.sync_scopes(watchlist_store=wl, config_path=settings.config_path)
    console.print_json(
        json.dumps(
            {
                "topic": saved.model_dump(),
                "profile_version": store.get_profile_version(),
                "scope_sync": scope_sync,
                "optimization": opt_payload,
            },
            ensure_ascii=False,
        )
    )


@app.command("optimize-topic")
def optimize_topic_cmd(
    topic_id: str,
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview optimized topic without saving"),
) -> None:
    """Run semantic, arXiv, and X query optimization on an existing Focus Direction."""
    settings, _, _, llm, _, _, base_pipeline = _bootstrap()
    store = base_pipeline.interest_profile_store
    assert store is not None
    existing = store.get_topic(topic_id)
    if existing is None:
        console.print(f"[red]Focus topic not found:[/red] {topic_id}")
        raise typer.Exit(code=1)

    optimizer = FocusTopicOptimizer(store, llm)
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
    outcome = optimizer.optimize(draft, preserve_id=existing.id, existing_source=existing.source)
    if dry_run:
        console.print_json(
            json.dumps(
                {
                    "dry_run": True,
                    "topic": outcome.topic.model_dump(),
                    "optimization": outcome.optimization.model_dump(),
                },
                ensure_ascii=False,
            )
        )
        return

    from paperflow.pipeline.watchlist_evolver import WatchlistStore

    saved = store.upsert_topic(outcome.topic, bump_version=True)
    wl = WatchlistStore(settings.sqlite_path)
    scope_sync = store.sync_scopes(watchlist_store=wl, config_path=settings.config_path)
    console.print_json(
        json.dumps(
            {
                "topic": saved.model_dump(),
                "profile_version": store.get_profile_version(),
                "scope_sync": scope_sync,
                "optimization": outcome.optimization.model_dump(),
            },
            ensure_ascii=False,
        )
    )


@app.command("add-url")
def add_url(
    url: str,
    deep_read: bool = typer.Option(False, help="Immediately generate Tier-2 deep summary"),
) -> None:
    """Manually ingest an arXiv paper URL or research blog post URL."""
    *_, pipeline = _bootstrap()
    item = pipeline.ingest_url(url, deep_read=deep_read)
    console.print(f"[green]Ingested:[/green] {item.id} | [{item.relevance_score}] {item.title}")


@app.command("deep-read")
def deep_read(
    item_id: str,
    heavy: bool = typer.Option(False, help="Use heaviest deep-reasoning model configured for the active AI provider"),
) -> None:
    """Generate a Tier-2 structured deep summary governed by skills/paper-summarizer/SKILL.md."""
    _, _, _, _, _, deep_reader, _ = _bootstrap()
    item = deep_reader.summarize_item(item_id, use_heavy_model=heavy)
    console.print(item.deep_summary_md)


@app.command()
def search(
    query: str,
    limit: int = typer.Option(10, help="Max results"),
    mode: str = typer.Option("hybrid", help="hybrid | vector | fts"),
) -> None:
    """Search papers & blogs via LanceDB hybrid search + SQLite FTS5."""
    _, repo, vector_store, *_ = _bootstrap()
    hits = vector_store.search(query, limit=limit, mode=mode)
    table = Table(title=f"Search: {query} ({mode})")
    table.add_column("ID", style="cyan")
    table.add_column("Source", style="magenta")
    table.add_column("Score", justify="right")
    table.add_column("Title")

    if hits:
        for h in hits:
            item = repo.get_item(h.item_id)
            rel = f"{item.relevance_score:.1f}" if item else "-"
            table.add_row(h.item_id, h.source_name, rel, h.title)
    else:
        for item, _ in repo.fts_search(query, limit=limit):
            table.add_row(item.id, item.source_name, f"{item.relevance_score:.1f}", item.title)
    console.print(table)


@app.command()
def ask(question: str, top_k: int = 8) -> None:
    """Ask a cross-paper research question against your local PaperFlow library."""
    _, _, vector_store, llm, *_ = _bootstrap()
    hits = vector_store.search(question, limit=top_k, mode="hybrid")
    if not hits:
        console.print("[yellow]No matching passages found.[/yellow]")
        raise typer.Exit(code=1)
    answer = llm.answer_library_question(question, [h.model_dump() for h in hits])
    console.print(answer)


@app.command()
def stats() -> None:
    """Show local SQLite & LanceDB library statistics."""
    settings, repo, vector_store, llm, *_ = _bootstrap()
    data = {
        "llm_provider": llm.provider,
        "embedding_provider": settings.env.paperflow_embedding_provider,
        "sqlite_path": str(settings.sqlite_path),
        "lancedb_chunks": vector_store.count_chunks(),
        **repo.stats(),
    }
    console.print_json(json.dumps(data, ensure_ascii=False))


@app.command("export-note")
def export_note(
    item_id: str,
    target: str = typer.Option("obsidian", help="obsidian | notion"),
) -> None:
    """Export an item's summary & metadata to Obsidian or Notion."""
    settings, repo, *_ = _bootstrap()
    item = repo.get_item(item_id)
    if not item:
        console.print(f"[red]Item not found:[/red] {item_id}")
        raise typer.Exit(code=1)
    if target == "notion":
        res = NotionConnector(settings).export_item(item)
        repo.update_fields(item_id, notion_page_id=res["notion_page_id"], notion_url=res["notion_url"])
    else:
        res = ObsidianConnector(settings).export_item(item)
        repo.update_fields(item_id, obsidian_rel_path=res["obsidian_rel_path"])
    console.print_json(json.dumps(res, ensure_ascii=False))


@app.command("sync-drive")
def sync_drive(dry_run: bool = typer.Option(False, help="Preview rclone sync without uploading")) -> None:
    """Backup local DB snapshot and archive to optional Google Drive remote via rclone."""
    _, repo, _, _, archive, *_ = _bootstrap()
    res = archive.sync_to_gdrive(repo=repo, dry_run=dry_run)
    console.print_json(json.dumps(res, ensure_ascii=False))


@app.command()
def engine(
    port: Optional[int] = typer.Option(None, help="Local loopback port for the desktop app JSON API sidecar"),
    no_scheduler: bool = typer.Option(False, help="Disable built-in daily cron scheduler"),
) -> None:
    """Start the private local JSON API engine for the PaperFlow desktop app (127.0.0.1 only, no web UI)."""
    from paperflow.api import create_app

    settings = load_settings()
    local_host = enforce_loopback_host(settings.env.paperflow_host)
    app_instance = create_app(enable_scheduler=not no_scheduler)
    uvicorn.run(
        app_instance,
        host=local_host,
        port=port or settings.env.paperflow_port,
    )


@app.command(hidden=True)
def serve(
    port: Optional[int] = None,
    no_scheduler: bool = typer.Option(False, help="Disable built-in daily cron scheduler"),
) -> None:
    """Legacy alias for `paperflow engine` (private 127.0.0.1 JSON API only; no web UI)."""
    engine(port=port, no_scheduler=no_scheduler)


@app.command("setup-status")
def setup_status() -> None:
    """Show active AI provider, detected local CLIs, Docker/RSSHub status, and onboarding state."""
    settings, repo, _, llm, *_ = _bootstrap()
    mgr = AppSettingsManager(settings, repo)
    payload = {
        "llm": llm.provider_info(),
        "app_settings": mgr.get_app_settings(llm),
        "environment": mgr.detect_environment(),
    }
    console.print_json(json.dumps(payload, ensure_ascii=False))


@app.command()
def mcp() -> None:
    """Start the PaperFlow MCP server over stdio (for Antigravity / Claude Code / Codex / Gemini CLI)."""
    from paperflow.mcp_server import run_mcp_stdio

    run_mcp_stdio()


if __name__ == "__main__":
    app()
