from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from fastapi.testclient import TestClient

from paperflow.adapters.arxiv import ArxivAdapter
from paperflow.adapters.blogs import BlogsAdapter
from paperflow.api import create_app
from paperflow.config import ArxivSourceConfig, BlogFeedConfig, BlogsSourceConfig, load_settings
from paperflow.llm.client import LLMClient
from paperflow.llm.embeddings import HashFallbackEmbedder
from paperflow.models import RawResearchItem, ResearchItem
from paperflow.pipeline.daily import DailyPipeline
from paperflow.pipeline.deep_read import DeepReader
from paperflow.pipeline.interest_profile import (
    FOCUS_X_TOPIC_PREFIX,
    FocusTopic,
    InterestProfileStore,
    ScreenedRejection,
)
from paperflow.pipeline.scheduler import build_scheduler, compute_next_cron_iso
from paperflow.pipeline.semantic_filter import SemanticContentFilter
from paperflow.pipeline.topic_radar import TopicRadar
from paperflow.pipeline.watchlist_evolver import WatchlistEvolver, WatchlistStore
from paperflow.storage.gdrive_sync import ArchiveManager
from paperflow.storage.lancedb_store import LanceDBStore
from paperflow.storage.sqlite_repo import SQLiteRepository

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_temp_workspace(tmp_path: Path) -> Path:
    """Create an isolated PaperFlow root dir with config.yaml, skills, and WATCHLIST_SEED.yaml."""
    ws = tmp_path / "pf_workspace"
    ws.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "config.yaml", ws / "config.yaml")
    shutil.copy2(REPO_ROOT / "WATCHLIST_SEED.yaml", ws / "WATCHLIST_SEED.yaml")

    for rel in (
        "skills/topic-radar/SKILL.md",
        "skills/paper-scoring/SKILL.md",
        "skills/paper-summarizer/SKILL.md",
    ):
        src = REPO_ROOT / rel
        if src.exists():
            dst = ws / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    # Disable live network scans in workspace config for offline deterministic tests
    cfg = yaml.safe_load((ws / "config.yaml").read_text(encoding="utf-8"))
    cfg["topic_discovery"]["scan_live_arxiv"] = False
    cfg["topic_discovery"]["scan_live_hf"] = False
    cfg["schedule"]["catch_up_on_start"] = False
    (ws / "config.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return ws


class MockTopicRadarLLM:
    def __init__(self, payload: dict) -> None:
        self.provider = "gemini_api"
        self.payload = payload
        self.calls: list[dict] = []

    def generate_text(
        self,
        prompt: str,
        *,
        tier: str = "tier2",
        system_instruction: str | None = None,
        pdf_bytes: bytes | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        self.calls.append(
            {
                "tier": tier,
                "prompt": prompt,
                "system_instruction": system_instruction,
                "response_mime_type": response_mime_type,
            }
        )
        return json.dumps(self.payload, ensure_ascii=False)


class HeuristicStubLLM:
    provider = "heuristic"

    def generate_text(self, *args, **kwargs) -> str:
        raise AssertionError("generate_text must not be called in heuristic mode")


# ---------------------------------------------------------------------------
# 1. TopicRadar Unit Tests (Mock LLM, Heuristic Fallback, Idempotency, Dedup)
# ---------------------------------------------------------------------------


def test_topic_radar_mock_llm_dedup_and_idempotency(tmp_path: Path):
    ws = _make_temp_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    repo = SQLiteRepository(settings.sqlite_path)
    store = InterestProfileStore(settings.sqlite_path)

    # Seed recent robotics corpus + rejection sample
    repo.upsert_item(
        ResearchItem(
            id="arxiv_2611.90001",
            source_type="paper",
            source_name="arxiv",
            title="TacVLA: Visuotactile Foundation Models for Dexterous In-Hand Control",
            abstract="We pretrain visuotactile representations on optical tactile sensors for bimanual manipulation.",
            published_at=datetime.now(timezone.utc).isoformat(),
            canonical_url="https://arxiv.org/abs/2611.90001",
            relevance_score=9.1,
            tags=["Robotics Hand", "VLA"],
        )
    )
    store.record_rejections(
        [
            ScreenedRejection(
                item_id="social_spam_1",
                canonical_url="https://x.com/spam/status/1",
                source_type="social",
                source_name="x_topic_vla",
                title="@bot: Buy NVDA stock options before earnings!",
                reason="Stock trading spam unrelated to robotics.",
                matched_anti_rule="social_chatter_spam",
                relevance_confidence=0.96,
                profile_version=store.get_profile_version(),
            )
        ]
    )

    mock_payload = {
        "summary_zh": "本周视触觉基础模型与 VLA 动作分词器进展突出。",
        "proposals": [
            # 1) Valid new_topic
            {
                "topic_slug": "Visuotactile Foundation Models!",
                "name": "Visuotactile Foundation Models",
                "proposal_type": "new_topic",
                "target_topic_id": "",
                "summary_zh": "结合光学触觉与视觉预训练的具身操作基础模型。",
                "rationale_zh": "多篇高分论文聚焦视触觉统一表征。",
                "description": "Optical tactile and visuotactile foundation models for dexterous robot manipulation.",
                "aliases": ["TacVLA", "Optical Tactile Pretraining"],
                "arxiv_terms": ["visuotactile foundation model", "tactile manipulation policy"],
                "x_query_terms": ["visuotactile", "TacVLA"],
                "evidence": [
                    {
                        "title": "TacVLA: Visuotactile Foundation Models for Dexterous In-Hand Control",
                        "url": "https://arxiv.org/abs/2611.90001",
                        "source": "arxiv",
                        "note": "High-scoring cs.RO paper introducing TacVLA.",
                    }
                ],
                "novelty_score": 0.93,
            },
            # 2) Valid expand_aliases targeting active `vla`
            {
                "topic_slug": "vla_fast_action_codec",
                "name": "FAST Action Codec Aliases",
                "proposal_type": "expand_aliases",
                "target_topic_id": "vla",
                "summary_zh": "为 VLA 增补高频动作分词器术语。",
                "rationale_zh": "近期多篇论文引入离散频率域动作编码。",
                "description": "High-frequency action tokenization aliases for VLA.",
                "aliases": ["FAST Tokenizer", "pi0"],  # `pi0` already exists -> deduped out!
                "arxiv_terms": ["FAST action tokenizer robot"],
                "x_query_terms": ["FAST tokenizer"],
                "evidence": [
                    {
                        "title": "TacVLA: Visuotactile Foundation Models for Dexterous In-Hand Control",
                        "url": "https://arxiv.org/abs/2611.90001",
                        "source": "arxiv",
                        "note": "Uses frequency action tokenization.",
                    }
                ],
                "novelty_score": 0.85,
            },
            # 3) Generic buzzword -> MUST be rejected by validator
            {
                "topic_slug": "embodied_ai",
                "name": "Embodied AI",
                "proposal_type": "new_topic",
                "summary_zh": "通用热词",
                "evidence": [{"title": "Some paper", "url": "https://arxiv.org/abs/2611.90001", "source": "arxiv"}],
                "novelty_score": 0.99,
            },
            # 4) Ungrounded (empty evidence) -> MUST be rejected by validator
            {
                "topic_slug": "hallucinated_topic",
                "name": "Hallucinated Unverified Topic",
                "proposal_type": "new_topic",
                "summary_zh": "无证据提案",
                "evidence": [],
                "novelty_score": 0.95,
            },
            # 5) Duplicate of existing active topic ID (`real2sim`) -> MUST be rejected
            {
                "topic_slug": "real2sim",
                "name": "Real2Sim",
                "proposal_type": "new_topic",
                "summary_zh": "重复方向",
                "evidence": [{"title": "TacVLA", "url": "https://arxiv.org/abs/2611.90001", "source": "arxiv"}],
                "novelty_score": 0.9,
            },
        ],
    }
    mock_llm = MockTopicRadarLLM(mock_payload)
    radar = TopicRadar(settings, store, repo, mock_llm)

    # First run persists 2 valid proposals
    run1, props1 = radar.run_weekly_discovery(force=False, max_proposals=5, dry_run=False, scan_live=False)
    assert run1.status == "done"
    assert run1.proposals_created == 2
    assert run1.sources_scanned == 2  # 1 paper + 1 rejection
    assert len(props1) == 2
    assert [p.topic_slug for p in props1] == ["visuotactile_foundation_models", "vla_fast_action_codec"]
    # Verify x_query_terms got robotics-anchored when bare
    assert any("robotics" in t.lower() or "tactile" in t.lower() for t in props1[0].x_query_terms)
    # Verify existing alias `pi0` was stripped from expand_aliases
    assert props1[1].aliases == ["FAST Tokenizer"]
    # Verify SKILL.md was passed as system_instruction with tier2 + json mime
    assert len(mock_llm.calls) == 1
    assert mock_llm.calls[0]["tier"] == "tier2"
    assert mock_llm.calls[0]["response_mime_type"] == "application/json"
    assert "Topic Radar" in (mock_llm.calls[0]["system_instruction"] or "")

    # 24h Idempotency guard: calling again without force skips LLM and returns previous run & pending proposals
    run2, props2 = radar.run_weekly_discovery(force=False, dry_run=False, scan_live=False)
    assert run2.run_id == run1.run_id
    assert len(props2) == 2
    assert len(mock_llm.calls) == 1  # Zero extra LLM calls!

    # Dismiss one proposal and force re-run: neither dismissed nor still-pending slug may be re-proposed!
    store.review_proposals(accept_ids=[], dismiss_ids=[props1[0].id])
    assert "visuotactile_foundation_models" in store.list_recent_dismissed_slugs(days=60)

    run3, props3 = radar.run_weekly_discovery(force=True, dry_run=False, scan_live=False)
    assert run3.run_id != run1.run_id
    assert run3.status == "done"
    assert props3 == []  # Both slugs are blocked (one dismissed, one pending)!
    assert len(mock_llm.calls) == 2
    assert "visuotactile_foundation_models" in mock_llm.calls[1]["prompt"]


def test_topic_radar_heuristic_fallback_and_dry_run(tmp_path: Path):
    ws = _make_temp_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    repo = SQLiteRepository(settings.sqlite_path)
    store = InterestProfileStore(settings.sqlite_path)

    now_iso = datetime.now(timezone.utc).isoformat()
    repo.upsert_item(
        ResearchItem(
            id="arxiv_2611.91001",
            source_type="paper",
            source_name="arxiv",
            title="Visuotactile Foundation Policy for Contact-Rich Bimanual Manipulation",
            abstract="Optical GelSight tactile sensing and visuotactile policy pretraining for robot hands.",
            published_at=now_iso,
            canonical_url="https://arxiv.org/abs/2611.91001",
            relevance_score=8.9,
        )
    )
    repo.upsert_item(
        ResearchItem(
            id="arxiv_2611.91002",
            source_type="paper",
            source_name="arxiv",
            title="VLA Post-Training with Online RL and Residual Policy Refinement",
            abstract="Online reinforcement learning post-training for vision-language-action manipulation policies.",
            published_at=now_iso,
            canonical_url="https://arxiv.org/abs/2611.91002",
            relevance_score=8.7,
        )
    )

    radar = TopicRadar(settings, store, repo, HeuristicStubLLM())

    # Dry-run produces proposals without mutating SQLite
    dry_run, dry_props = radar.run_weekly_discovery(dry_run=True, scan_live=False)
    assert dry_run.status == "done"
    assert len(dry_props) >= 2
    slugs = {p.topic_slug for p in dry_props}
    assert "visuotactile_foundation_models" in slugs
    assert "vla_rl_post_training" in slugs
    assert store.list_proposals(status="pending") == []
    assert store.get_latest_discovery_run() is None

    # Live heuristic run persists
    live_run, live_props = radar.run_weekly_discovery(dry_run=False, scan_live=False)
    assert live_run.status == "done"
    assert len(live_props) >= 2
    assert len(store.list_proposals(status="pending")) == len(live_props)


# ---------------------------------------------------------------------------
# 2. DailyPipeline Semantic Filter Integration & Dynamic LLM Profile Provider
# ---------------------------------------------------------------------------


def test_daily_pipeline_semantic_filter_blocks_spam_before_db_and_preserves_quota(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPERFLOW_LLM_PROVIDER", "heuristic")
    ws = _make_temp_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    repo = SQLiteRepository(settings.sqlite_path)
    vstore = LanceDBStore(settings.lancedb_dir, HashFallbackEmbedder())
    archive = ArchiveManager(settings)
    profile_store = InterestProfileStore(settings.sqlite_path)
    wl_store = WatchlistStore(settings.sqlite_path)

    llm = LLMClient(settings)
    llm.provider = "heuristic"
    llm.set_profile_provider(
        lambda: (
            profile_store.render_interests_prompt(),
            profile_store.render_anti_interests_prompt(),
        )
    )
    deep_reader = DeepReader(settings, repo, vstore, llm, archive)
    sfilter = SemanticContentFilter(profile_store, llm, settings.config.semantic_filter)
    pipeline = DailyPipeline(
        settings,
        repo,
        vstore,
        llm,
        archive,
        deep_reader,
        watchlist_store=wl_store,
        interest_profile_store=profile_store,
        semantic_filter=sfilter,
    )

    now_iso = datetime.now(timezone.utc).isoformat()
    fake_blogs = [
        RawResearchItem(
            id="blog_geforce_spam",
            source_type="blog",
            source_name="nvidia_blog",
            title="GeForce NOW Adds 10 New DLSS 4 Video Games for Black Friday",
            abstract="Stream AAA video games on GeForce RTX servers.",
            published_at=now_iso,
            canonical_url="https://blogs.nvidia.com/blog/geforce-now-black-friday",
        ),
        RawResearchItem(
            id="blog_nav_stub",
            source_type="blog",
            source_name="stanford_iris_lab",
            title="People",
            abstract="Faculty PhD Students",
            published_at=now_iso,
            canonical_url="https://irislab.stanford.edu/people",
        ),
        RawResearchItem(
            id="blog_pi05_real",
            source_type="blog",
            source_name="physical_intelligence",
            title="pi0.5: Generalist VLA Policy with Open-World Household Manipulation",
            abstract="Flow-matching vision-language-action policy trained on cross-embodiment robot data.",
            published_at=now_iso,
            canonical_url="https://www.physicalintelligence.company/blog/pi05",
        ),
    ]
    fake_social = [
        RawResearchItem(
            id="social_wwe_spam",
            source_type="social",
            source_name="x_deepakpathak6",
            title="@deepakpathak6: Huge WWE wrestling match tonight!",
            abstract="WWE wrestling highlights and NBA scores.",
            published_at=now_iso,
            canonical_url="https://x.com/deepakpathak6/status/1001",
        ),
        RawResearchItem(
            id="social_stock_spam",
            source_type="social",
            source_name="x_topic_vla",
            title="@trader: Buy the dip on memecoin solana and stock ticker RSI breakout!",
            abstract="Relative Strength Index crypto trading signals.",
            published_at=now_iso,
            canonical_url="https://x.com/trader/status/1002",
        ),
        RawResearchItem(
            id="social_robotics_good",
            source_type="social",
            source_name="x_drjimfan",
            title="@DrJimFan: Open-sourcing GR00T N1.5 humanoid VLA and Cosmos world model weights!",
            abstract="New generalist humanoid manipulation policy + physics simulation benchmark on IsaacLab.",
            published_at=now_iso,
            canonical_url="https://x.com/DrJimFan/status/1003",
        ),
    ]

    with (
        patch("paperflow.pipeline.daily.BlogsAdapter.fetch", return_value=(fake_blogs, [])),
        patch("paperflow.pipeline.watchlist_evolver.XSocialAdapter.fetch", return_value=(fake_social, [])),
    ):
        # Cap at 2 accepted items: spam items must NOT eat up the quota of 2!
        res = pipeline.run_daily(sources=["blogs", "social"], auto_deep_read=False, max_new_items=2)

    assert res["new_items"] == 2
    assert res["screened_rejected_count"] == 4
    assert res["rejected_by_source"]["nvidia_blog"] == 1
    assert res["rejected_by_source"]["x_deepakpathak6"] == 1

    # Relevant robotics items ARE admitted into SQLite & LanceDB
    assert repo.get_item("blog_pi05_real") is not None
    assert repo.get_item("social_robotics_good") is not None
    # Spam items NEVER entered SQLite
    assert repo.get_item("blog_geforce_spam") is None
    assert repo.get_item("blog_nav_stub") is None
    assert repo.get_item("social_wwe_spam") is None
    assert repo.get_item("social_stock_spam") is None
    # Spam items ARE recorded in screened_rejections for audit/rescue UI
    rej_ids = {r.item_id for r in profile_store.list_rejections(limit=20)}
    assert {"blog_geforce_spam", "blog_nav_stub", "social_wwe_spam", "social_stock_spam"} == rej_ids

    # Verify digest stats also record screening metrics
    digest = repo.get_digest(res["date"])
    assert digest is not None
    assert digest.stats["screened_rejected_count"] == 4
    assert digest.stats["new_items"] == 2

    # Verify LLMClient._get_profile_texts reads live profile_provider dynamically
    interests_txt, anti_txt = llm._get_profile_texts()
    assert "RSI (Robot Self-Improvement" in interests_txt
    assert "gaming_consumer_hardware" in anti_txt


# ---------------------------------------------------------------------------
# 3. ArxivAdapter Dynamic Focus Queries & BlogsAdapter Nav Link Filtering
# ---------------------------------------------------------------------------


def test_arxiv_adapter_runs_dynamic_focus_extra_queries(tmp_path: Path):
    store = InterestProfileStore(tmp_path / "pf.db")
    store.upsert_topic(
        FocusTopic(
            id="tactile_skin",
            name="Visuotactile Skin",
            description="Optical tactile skin for dexterous hands.",
            arxiv_terms=["visuotactile skin"],
            category="emerging",
            source="user",
        )
    )
    extra_queries = store.build_arxiv_extra_queries(max_queries=2)
    assert len(extra_queries) == 2
    assert "visuotactile skin" in extra_queries[0]

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cat_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry>
        <id>http://arxiv.org/abs/2611.10001v1</id>
        <published>{now_iso}</published>
        <title>Standard cs.RO Paper</title>
        <summary>General robot manipulation paper.</summary>
        <author><name>Alice</name></author>
        <category term="cs.RO"/>
      </entry>
    </feed>"""

    focus_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry>
        <id>http://arxiv.org/abs/2611.10001v1</id>
        <published>{now_iso}</published>
        <title>Standard cs.RO Paper</title>
        <summary>General robot manipulation paper.</summary>
        <author><name>Alice</name></author>
        <category term="cs.RO"/>
        <category term="cs.CV"/>
      </entry>
      <entry>
        <id>http://arxiv.org/abs/2611.20002v1</id>
        <published>{now_iso}</published>
        <title>High-Resolution Visuotactile Skin for Dexterous In-Hand Control</title>
        <summary>Visuotactile skin sensing on multi-finger robot hands.</summary>
        <author><name>Bob</name></author>
        <category term="cs.CV"/>
      </entry>
    </feed>"""

    seen_queries: list[str] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            q = (params or {}).get("search_query", "")
            seen_queries.append(q)
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            resp.text = cat_xml if q == "cat:cs.RO" else focus_xml
            return resp

    cfg = ArxivSourceConfig(enabled=True, categories=["cs.RO"], max_results_per_category=10, lookback_days=7)
    with (
        patch("paperflow.adapters.arxiv.httpx.Client", FakeClient),
        patch("paperflow.adapters.arxiv.time.sleep", return_value=None),
    ):
        items, warnings = ArxivAdapter(cfg, extra_queries=extra_queries).fetch()

    assert warnings == []
    assert seen_queries[0] == "cat:cs.RO"
    assert seen_queries[1:] == extra_queries
    by_id = {it.id: it for it in items}
    assert set(by_id.keys()) == {"arxiv_2611.10001", "arxiv_2611.20002"}
    assert by_id["arxiv_2611.20002"].extra.get("focus_query_match") is True
    assert by_id["arxiv_2611.10001"].extra.get("focus_query_match") is True
    assert "cs.CV" in by_id["arxiv_2611.10001"].categories


def test_blogs_adapter_skips_nav_and_university_root_links():
    index_html = """
    <html><body>
      <nav>
        <a href="/blog/about">About</a>
        <a href="/blog/people">People</a>
        <a href="/blog/contact">Contact</a>
        <a href="/blog/tag/robotics">Robotics Tag</a>
        <a href="/blog/all">View All</a>
        <a href="https://ai.stanford.edu/">Stanford AI Lab</a>
        <a href="https://mlgroup.stanford.edu/">ML Group</a>
      </nav>
      <main>
        <a href="/blog/real-vla-paper"><h2>pi0.5 Generalist Robot Control</h2></a>
      </main>
    </body></html>
    """
    article_html = """
    <html><head><title>pi0.5 Generalist Robot Control | PI</title></head>
    <body><article><h1>pi0.5 Generalist Robot Control</h1><p>Substantive VLA research article text.</p></article></body></html>
    """

    fetched_urls: list[str] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            fetched_urls.append(url)
            resp = MagicMock()
            resp.status_code = 200
            resp.url = url
            resp.raise_for_status = MagicMock()
            resp.text = index_html if url.rstrip("/").endswith("/blog") else article_html
            return resp

    feed = BlogFeedConfig(
        id="physical_intelligence",
        name="PI Blog",
        kind="web_index",
        url="https://example.com/blog",
        link_pattern="/blog/",
        max_items=5,
    )
    with patch("paperflow.adapters.blogs.httpx.Client", FakeClient):
        items, warnings = BlogsAdapter(BlogsSourceConfig(enabled=True, feeds=[feed])).fetch()

    assert warnings == []
    assert len(items) == 1
    assert items[0].canonical_url == "https://example.com/blog/real-vla-paper"
    assert not any(u.endswith(("/about", "/people", "/contact", "/all")) for u in fetched_urls)


# ---------------------------------------------------------------------------
# 4. Scheduler Cron Calculation & Watchlist Seed / Evolver Integration
# ---------------------------------------------------------------------------


def test_scheduler_monday_cron_and_topic_radar_registration(tmp_path: Path):
    next_iso = compute_next_cron_iso("30 9 * * 1", "Asia/Shanghai")
    assert next_iso
    dt = datetime.fromisoformat(next_iso)
    assert dt.weekday() == 0  # Monday!
    assert dt.hour == 9 and dt.minute == 30

    ws = _make_temp_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    repo = SQLiteRepository(settings.sqlite_path)
    vstore = LanceDBStore(settings.lancedb_dir, HashFallbackEmbedder())
    llm = LLMClient(settings)
    archive = ArchiveManager(settings)
    deep_reader = DeepReader(settings, repo, vstore, llm, archive)
    profile_store = InterestProfileStore(settings.sqlite_path)
    pipeline = DailyPipeline(settings, repo, vstore, llm, archive, deep_reader, interest_profile_store=profile_store)
    radar = TopicRadar(settings, profile_store, repo, llm)

    sched = build_scheduler(settings, pipeline, repo, topic_radar=radar)
    job_ids = {j.id for j in sched.get_jobs()}
    assert "paperflow_daily_ingest" in job_ids
    assert "paperflow_topic_radar" in job_ids


def test_watchlist_seed_hygiene_and_evolver_live_interests(tmp_path: Path):
    raw_seed = yaml.safe_load((REPO_ROOT / "WATCHLIST_SEED.yaml").read_text(encoding="utf-8"))
    topics = raw_seed["target_topics"]
    for must in ("Robotics", "Agentic Manipulation", "Robotics Hand", "RSI"):
        assert must in topics

    by_id = {s["id"]: s for s in raw_seed["sources"]}
    assert not any(s["kind"].startswith("bluesky") for s in raw_seed["sources"])

    # @deepakpathak6 paused & unpinned
    dp = by_id["x_deepakpathak6"]
    assert dp["status"] == "paused"
    assert dp["pinned"] is False

    # x_topic_sim_real2sim tightened away from bare "Genesis"
    sim_q = by_id["x_topic_sim_real2sim"]["handle"]
    assert '"Genesis"' not in sim_q
    assert '"Genesis physics"' in sim_q

    # x_topic_vla tightened with negative noise filters
    vla_q = by_id["x_topic_vla"]["handle"]
    assert "-stock" in vla_q
    assert "-crypto" in vla_q

    # Agentic manipulation + RSI covered
    assert "x_topic_agentic_rsi" in by_id
    assert "robot self-improvement" in by_id["x_topic_agentic_rsi"]["handle"].lower()

    # WatchlistEvolver reads live InterestProfileStore into prompt
    db_path = tmp_path / "ev.db"
    wl_store = WatchlistStore(db_path)
    profile_store = InterestProfileStore(db_path)
    profile_store.upsert_topic(
        FocusTopic(
            id="tactile_dexterity_live",
            name="Live Tactile Dexterity Custom",
            description="Custom focus injected live into evolver.",
            category="emerging",
            source="user",
        )
    )
    mock_llm = MockTopicRadarLLM({"candidate_decisions": [], "new_discoveries": []})
    evolver = WatchlistEvolver(
        wl_store,
        llm=mock_llm,
        interest_profile_store=profile_store,
    )
    evolver._evaluate_and_discover_with_llm(
        candidates=[],
        mined_preview=[],
        top_titles=[],
        recurring_authors=[],
        allow_discovery=True,
    )
    assert len(mock_llm.calls) == 1
    assert "Live Tactile Dexterity Custom" in mock_llm.calls[0]["prompt"]


# ---------------------------------------------------------------------------
# 5. Full FastAPI Integration Tests (All 12+ Locked Endpoints + Health)
# ---------------------------------------------------------------------------


def test_fastapi_interests_full_lifecycle(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPERFLOW_LLM_PROVIDER", "heuristic")
    ws = _make_temp_workspace(tmp_path)
    app = create_app(root_dir=ws, enable_scheduler=False)
    state = app.state.paperflow
    client = TestClient(app)

    # 1) GET /api/health includes `interests` summary matching web/src/api.ts
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    health = r_health.json()
    assert "interests" in health
    interests_h = health["interests"]
    assert set(interests_h.keys()) == {
        "profile_version",
        "active_topics_count",
        "pending_proposals_count",
        "latest_run_id",
        "latest_run_at",
        "top_pending_names",
    }
    assert interests_h["active_topics_count"] >= 10
    assert interests_h["profile_version"] == 1

    # 2) GET /api/interests/profile
    r_prof = client.get("/api/interests/profile")
    assert r_prof.status_code == 200
    prof = r_prof.json()
    assert prof["profile_version"] == 1
    assert len(prof["topics"]) >= 10
    assert len(prof["anti_rules"]) >= 5
    assert prof["schedule"]["cron"] == "30 9 * * 1"
    assert prof["schedule"]["timezone"] == "Asia/Shanghai"
    assert prof["schedule"]["next_run_at"]
    assert prof["schedule"]["last_run"] is None
    assert prof["pending_proposals_count"] == 0

    # 3) Topics CRUD: POST -> PATCH -> DELETE
    r_create = client.post(
        "/api/interests/topics",
        json={
            "name": "Visuotactile Skins",
            "description": "Optical tactile skin sensing for dexterous hands.",
            "aliases": ["GelSight", "Digit"],
            "arxiv_terms": ["visuotactile skin"],
            "x_query_terms": ["visuotactile skin"],
            "category": "emerging",
        },
    )
    assert r_create.status_code == 200
    created = r_create.json()
    topic_id = created["topic"]["id"]
    assert topic_id == "visuotactile_skins"
    assert created["profile_version"] == 2
    assert created["scope_sync"]["config_synced"] is True
    assert f"{FOCUS_X_TOPIC_PREFIX}{topic_id}" in created["scope_sync"]["x_topics_created"]

    r_patch = client.patch(
        f"/api/interests/topics/{topic_id}",
        json={"aliases": ["GelSight", "Digit", "TacTip"], "active": False},
    )
    assert r_patch.status_code == 200
    patched = r_patch.json()
    assert patched["topic"]["active"] is False
    assert "TacTip" in patched["topic"]["aliases"]
    assert f"{FOCUS_X_TOPIC_PREFIX}{topic_id}" in patched["scope_sync"]["x_topics_paused"]

    r_del = client.delete(f"/api/interests/topics/{topic_id}")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert client.delete(f"/api/interests/topics/{topic_id}").status_code == 404

    # 4) Anti-Rules CRUD: POST -> PATCH -> DELETE
    r_anti = client.post(
        "/api/interests/anti-rules",
        json={"label": "Consumer Drone Unboxings", "description": "FPV unboxing videos without research."},
    )
    assert r_anti.status_code == 200
    rule_id = r_anti.json()["rule"]["id"]
    assert r_anti.json()["profile_version"] >= 5

    r_anti_patch = client.patch(f"/api/interests/anti-rules/{rule_id}", json={"active": False})
    assert r_anti_patch.status_code == 200
    assert r_anti_patch.json()["rule"]["active"] is False

    r_anti_del = client.delete(f"/api/interests/anti-rules/{rule_id}")
    assert r_anti_del.status_code == 200
    assert r_anti_del.json()["deleted"] is True

    # 5) POST /api/interests/discover + GET /api/interests/proposals + POST /api/interests/proposals/review
    state.repo.upsert_item(
        ResearchItem(
            id="arxiv_2611.95001",
            source_type="paper",
            source_name="arxiv",
            title="Visuotactile Foundation Models for In-Hand Dexterous Control",
            abstract="Optical tactile skin and visuotactile representation learning.",
            published_at=datetime.now(timezone.utc).isoformat(),
            canonical_url="https://arxiv.org/abs/2611.95001",
            relevance_score=9.2,
        )
    )
    state.topic_radar.llm = MockTopicRadarLLM(
        {
            "summary_zh": "本周发现视触觉基础模型与动作分词新方向。",
            "proposals": [
                {
                    "topic_slug": "tactile_world_models",
                    "name": "Tactile World Models",
                    "proposal_type": "new_topic",
                    "target_topic_id": "",
                    "summary_zh": "结合触觉动力学预测的世界模型。",
                    "rationale_zh": "与 WAM 及 Robotics Hand 强关联。",
                    "description": "Tactile world models for contact-rich dexterous manipulation.",
                    "aliases": ["Visuotactile World Model"],
                    "arxiv_terms": ["tactile world model"],
                    "x_query_terms": ["tactile world model"],
                    "evidence": [
                        {
                            "title": "Visuotactile Foundation Models for In-Hand Dexterous Control",
                            "url": "https://arxiv.org/abs/2611.95001",
                            "source": "arxiv",
                            "note": "Grounded recent paper.",
                        }
                    ],
                    "novelty_score": 0.91,
                },
                {
                    "topic_slug": "irrelevant_candidate",
                    "name": "Dismissable Niche Direction",
                    "proposal_type": "new_topic",
                    "target_topic_id": "",
                    "summary_zh": "次要候选方向。",
                    "rationale_zh": "测试忽略流程。",
                    "description": "Secondary niche topic for dismissal test.",
                    "aliases": ["Niche"],
                    "arxiv_terms": ["niche robot"],
                    "x_query_terms": ["niche robot"],
                    "evidence": [
                        {
                            "title": "Visuotactile Foundation Models for In-Hand Dexterous Control",
                            "url": "https://arxiv.org/abs/2611.95001",
                            "source": "arxiv",
                            "note": "Test evidence.",
                        }
                    ],
                    "novelty_score": 0.72,
                },
            ],
        }
    )

    r_disc = client.post("/api/interests/discover", json={"force": True, "scan_live": False})
    assert r_disc.status_code == 200
    disc_data = r_disc.json()
    assert disc_data["run"]["status"] == "done"
    assert len(disc_data["proposals"]) == 2

    r_props = client.get("/api/interests/proposals", params={"status": "pending", "limit": 20})
    assert r_props.status_code == 200
    pending_list = r_props.json()
    assert len(pending_list) == 2

    accept_id = next(p["id"] for p in pending_list if p["topic_slug"] == "tactile_world_models")
    dismiss_id = next(p["id"] for p in pending_list if p["topic_slug"] == "irrelevant_candidate")

    r_rev = client.post(
        "/api/interests/proposals/review",
        json={"accept_ids": [accept_id], "dismiss_ids": [dismiss_id]},
    )
    assert r_rev.status_code == 200
    rev = r_rev.json()
    assert rev["accepted"] == [accept_id]
    assert rev["dismissed"] == [dismiss_id]
    assert rev["pending_proposals_count"] == 0
    assert rev["scope_sync"]["config_synced"] is True
    assert f"{FOCUS_X_TOPIC_PREFIX}tactile_world_models" in rev["scope_sync"]["x_topics_created"]

    # Verify WatchlistStore synced x_topic_focus_tactile_world_models (never Bluesky) & config.yaml updated
    wl_src = state.watchlist_store.get_source(f"{FOCUS_X_TOPIC_PREFIX}tactile_world_models")
    assert wl_src is not None and wl_src.kind == "x_topic" and wl_src.status == "active"
    cfg_reloaded = yaml.safe_load((ws / "config.yaml").read_text(encoding="utf-8"))
    assert "Tactile World Models" in cfg_reloaded["profile"]["research_interests"]

    # 6) Screened Rejections listing & rescue
    state.interest_profile_store.record_rejections(
        [
            ScreenedRejection(
                item_id="rej_social_1",
                canonical_url="https://x.com/user/status/42",
                source_type="social",
                source_name="x_topic_vla",
                title="@user: Borderline robotics tweet",
                reason="Screened out mistakenly.",
                matched_anti_rule="social_chatter_spam",
                relevance_confidence=0.71,
                profile_version=state.interest_profile_store.get_profile_version(),
            ),
            ScreenedRejection(
                item_id="rej_blog_1",
                canonical_url="https://example.com/blog/good-post",
                source_type="blog",
                source_name="nvidia_blog",
                title="Robotics Simulation Update",
                reason="False positive rejection.",
                matched_anti_rule="gaming_consumer_hardware",
                relevance_confidence=0.68,
                profile_version=state.interest_profile_store.get_profile_version(),
            ),
        ]
    )

    assert len(client.get("/api/interests/rejections", params={"source_type": "all"}).json()) == 2
    assert len(client.get("/api/interests/rejections", params={"source_type": "social"}).json()) == 1
    assert len(client.get("/api/interests/rejections", params={"source_type": "blog"}).json()) == 1

    # Rescue blog item with mocked ingest_url
    fake_rescued = ResearchItem(
        id="blog_manual_rescued",
        source_type="blog",
        source_name="manual_blog",
        title="Robotics Simulation Update",
        canonical_url="https://example.com/blog/good-post",
    )
    with patch.object(state.pipeline, "ingest_url", return_value=fake_rescued) as mock_ingest:
        r_rescue = client.post("/api/interests/rejections/rej_blog_1/rescue", json={"ingest": True})
    assert r_rescue.status_code == 200
    assert r_rescue.json()["rescued"] is True
    assert r_rescue.json()["item"]["id"] == "blog_manual_rescued"
    mock_ingest.assert_called_once_with("https://example.com/blog/good-post", deep_read=False)

    # Rescue social item where live URL fetch raises (e.g. X JS wall) -> still rescued cleanly with item=None
    with patch.object(state.pipeline, "ingest_url", side_effect=RuntimeError("X requires JS")):
        r_rescue2 = client.post("/api/interests/rejections/rej_social_1/rescue", json={"ingest": True})
    assert r_rescue2.status_code == 200
    assert r_rescue2.json() == {"rescued": True, "item": None}
    assert client.get("/api/interests/rejections").json() == []

    # 7) POST /api/interests/audit-existing
    state.repo.upsert_item(
        ResearchItem(
            id="blog_audit_geforce",
            source_type="blog",
            source_name="nvidia_blog",
            title="GeForce NOW RTX Gaming Deals",
            abstract="Play AAA video games with DLSS 4 on GeForce NOW.",
            canonical_url="https://blogs.nvidia.com/blog/geforce-audit",
        )
    )
    r_audit_dry = client.post(
        "/api/interests/audit-existing",
        json={"source_types": ["blog"], "dry_run": True, "preserve_starred": True},
    )
    assert r_audit_dry.status_code == 200
    assert r_audit_dry.json()["rejected_count"] == 1
    assert r_audit_dry.json()["deleted_count"] == 0

    r_audit_live = client.post(
        "/api/interests/audit-existing",
        json={"source_types": ["blog"], "dry_run": False, "preserve_starred": True},
    )
    assert r_audit_live.status_code == 200
    assert r_audit_live.json()["deleted_count"] == 1
    assert state.repo.get_item("blog_audit_geforce") is None


# ---------------------------------------------------------------------------
# 6. CLI & MCP Wiring Smoke Tests
# ---------------------------------------------------------------------------


def test_cli_and_mcp_focus_and_discovery_commands(tmp_path: Path, monkeypatch):
    ws = _make_temp_workspace(tmp_path)
    monkeypatch.setenv("PAPERFLOW_ROOT", str(ws))
    monkeypatch.setenv("PAPERFLOW_LLM_PROVIDER", "heuristic")

    from typer.testing import CliRunner
    from paperflow.cli import app as cli_app
    from paperflow.mcp_server import discover_weekly_topics, get_focus_profile

    runner = CliRunner()

    # CLI: focus-profile
    res_fp = runner.invoke(cli_app, ["focus-profile"])
    assert res_fp.exit_code == 0
    assert "PaperFlow Focus Profile" in res_fp.stdout
    assert "robotics_core" in res_fp.stdout

    # CLI: discover-topics --dry-run --no-live-scan
    res_disc = runner.invoke(cli_app, ["discover-topics", "--dry-run", "--no-live-scan"])
    assert res_disc.exit_code == 0
    assert '"status": "done"' in res_disc.stdout

    # CLI: audit-db (defaults to dry-run)
    res_audit = runner.invoke(cli_app, ["audit-db", "--sources", "social,blog"])
    assert res_audit.exit_code == 0
    assert "DRY-RUN" in res_audit.stdout

    # MCP tools: get_focus_profile & discover_weekly_topics
    mcp_prof = json.loads(get_focus_profile())
    assert mcp_prof["profile_version"] >= 1
    assert len(mcp_prof["topics"]) >= 10
    assert len(mcp_prof["anti_rules"]) >= 5

    mcp_disc = json.loads(discover_weekly_topics(force=True, dry_run=True))
    assert mcp_disc["run"]["status"] == "done"
    assert isinstance(mcp_disc["proposals"], list)
