from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import yaml

from paperflow.config import SemanticFilterConfig, load_settings
from paperflow.llm.embeddings import HashFallbackEmbedder
from paperflow.models import DailyDigest, RawResearchItem, ResearchItem
from paperflow.pipeline.interest_profile import (
    FOCUS_X_TOPIC_PREFIX,
    AntiInterestRule,
    FocusTopic,
    InterestProfileStore,
    ProposalEvidence,
    TopicDiscoveryRun,
    TopicProposal,
)
from paperflow.pipeline.semantic_filter import SemanticContentFilter
from paperflow.pipeline.watchlist_evolver import WatchlistSource, WatchlistStore
from paperflow.storage.lancedb_store import LanceDBStore, chunk_markdown
from paperflow.storage.sqlite_repo import SQLiteRepository


class FakeLLM:
    """Deterministic mock LLM implementing PaperFlow's `generate_text` contract."""

    def __init__(self, decisions_by_id: dict[str, dict] | None = None, *, fail: bool = False) -> None:
        self.provider = "gemini_api"
        self.decisions_by_id = decisions_by_id or {}
        self.fail = fail
        self.calls: list[dict] = []

    def generate_text(
        self,
        prompt: str,
        *,
        tier: str = "tier1",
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
        if self.fail:
            raise RuntimeError("Simulated transient Gemini 503 error")

        # Extract candidate item IDs from the JSON array at the end of prompt
        marker = "Candidate items (JSON):\n"
        idx = prompt.rfind(marker)
        raw_json = prompt[idx + len(marker) :].strip() if idx != -1 else "[]"
        items = json.loads(raw_json)

        out = []
        for it in items:
            iid = it["id"]
            if iid in self.decisions_by_id:
                out.append({"id": iid, **self.decisions_by_id[iid]})
            else:
                out.append(
                    {
                        "id": iid,
                        "decision": "accept",
                        "matched_topics": ["robotics_core"],
                        "matched_anti_rule": "",
                        "confidence": 0.9,
                        "reason": "Substantively relevant to robotics.",
                    }
                )
        return json.dumps({"decisions": out}, ensure_ascii=False)


class HeuristicOnlyLLM:
    provider = "heuristic"

    def generate_text(self, *args, **kwargs) -> str:
        raise AssertionError("generate_text must not be called in heuristic mode")


def test_config_and_yaml_settings_loaded():
    root = Path(__file__).resolve().parent.parent
    settings = load_settings(root_dir=root)

    assert settings.config.topic_discovery.enabled is True
    assert settings.config.topic_discovery.cron == "30 9 * * 1"
    assert settings.config.topic_discovery.max_proposals_per_run == 5
    assert settings.config.topic_discovery.lookback_days == 14
    assert settings.config.topic_discovery.min_hours_between_runs == 24
    assert settings.config.topic_discovery.scan_live_arxiv is True
    assert settings.config.topic_discovery.scan_live_hf is True

    assert settings.config.semantic_filter.enabled is True
    assert settings.config.semantic_filter.filter_social is True
    assert settings.config.semantic_filter.filter_blogs is True
    assert settings.config.semantic_filter.filter_off_domain_papers is True
    assert settings.config.semantic_filter.batch_size == 10
    assert settings.config.semantic_filter.min_confidence_to_reject == 0.65

    assert settings.topic_radar_skill_path == (root / "skills" / "topic-radar" / "SKILL.md").resolve()

    interests = settings.config.profile.research_interests
    for kw in (
        "Robotics",
        "Real2Sim",
        "Sim2Real",
        "VLA",
        "WAM",
        "Agentic Manipulation",
        "Robotics Hand",
        "RSI",
    ):
        assert kw in interests, f"Missing focus keyword {kw} in config.yaml research_interests"

    anti = settings.config.profile.anti_interests
    assert "GeForce NOW" in anti
    assert "DLSS" in anti


def test_interest_profile_seed_crud_and_versioning(tmp_path: Path):
    db_path = tmp_path / "paperflow.db"
    store = InterestProfileStore(db_path)

    # All 10 seeded focus topics & 5 anti-interest rules exist automatically
    topics = store.list_topics(active_only=True)
    topic_ids = {t.id for t in topics}
    expected_ids = {
        "robotics_core",
        "real2sim",
        "sim2real",
        "vla",
        "wam",
        "agentic_manipulation",
        "robotics_hand",
        "rsi",
        "simulation_rl",
        "ego_data",
    }
    assert expected_ids.issubset(topic_ids)

    rules = store.list_anti_rules(active_only=True)
    rule_ids = {r.id for r in rules}
    assert {
        "gaming_consumer_hardware",
        "corporate_pr_funding",
        "web_nav_stubs",
        "social_chatter_spam",
        "off_domain_verticals",
    }.issubset(rule_ids)

    # Idempotent re-seed does nothing
    assert store.ensure_seeded() == (0, 0)

    v1 = store.get_profile_version()
    assert v1 == 1

    # Upserting a new user topic bumps profile_version
    custom = FocusTopic(
        id="tactile_skin",
        name="Visuotactile Electronic Skin",
        description="High-resolution optical tactile skins for dexterous manipulation.",
        aliases=["GelSight", "Digit Tactile", "E-Skin"],
        arxiv_terms=["visuotactile skin", "optical tactile sensor robot"],
        x_query_terms=["visuotactile", "electronic skin tactile"],
        category="emerging",
        source="user",
    )
    saved = store.upsert_topic(custom)
    assert saved.id == "tactile_skin"
    assert store.get_profile_version() == v1 + 1

    # Prompt rendering & arXiv query generation include new topic first
    interests_prompt = store.render_interests_prompt()
    assert "Visuotactile Electronic Skin" in interests_prompt
    assert "RSI" in interests_prompt
    anti_prompt = store.render_anti_interests_prompt()
    assert "gaming_consumer_hardware" in anti_prompt

    arxiv_queries = store.build_arxiv_extra_queries(max_queries=5)
    assert 1 <= len(arxiv_queries) <= 5
    assert "visuotactile skin" in arxiv_queries[0]
    assert "cat:cs.RO" in arxiv_queries[0]

    # Deleting a topic bumps version again
    assert store.delete_topic("tactile_skin") is True
    assert store.get_topic("tactile_skin") is None
    assert store.get_profile_version() == v1 + 2
    assert store.delete_topic("nonexistent_topic") is False

    # Anti-rule CRUD
    new_rule = AntiInterestRule(
        id="crypto_airdrops",
        label="Crypto Airdrops",
        description="Token launches and airdrop spam.",
        source="user",
    )
    store.upsert_anti_rule(new_rule)
    assert store.get_anti_rule("crypto_airdrops") is not None
    assert store.delete_anti_rule("crypto_airdrops") is True


def test_proposals_review_and_scope_sync(tmp_path: Path):
    db_path = tmp_path / "paperflow.db"
    store = InterestProfileStore(db_path)
    wl_store = WatchlistStore(db_path)

    # Seed an existing pinned x_topic that must remain untouched
    wl_store.upsert_source(
        WatchlistSource(
            id="x_topic_vla",
            name="X Topic: Frontier VLA",
            kind="x_topic",
            url="https://x.com/search?q=VLA+robot",
            handle='("VLA" OR "pi0") robot -is:retweet lang:en',
            topics=["VLA"],
            pinned=True,
            status="active",
        )
    )

    # Create a temporary config.yaml with other sections to verify preservation
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "storage": {"data_dir": "./data"},
                "llm": {"tier1_model": "gemini-4-hydrogen"},
                "profile": {"research_interests": "old", "anti_interests": "old"},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    run = TopicDiscoveryRun(
        run_id="run_2026_w48",
        status="completed",
        sources_scanned=140,
        proposals_created=4,
        summary_zh="本周发现物理自博弈与触觉世界模型趋势。",
        llm_provider="gemini_api",
    )
    store.save_discovery_run(run)
    assert store.get_latest_discovery_run() is not None
    assert store.get_latest_discovery_run().run_id == "run_2026_w48"

    p_new = TopicProposal(
        id="prop_new_tactile",
        run_id=run.run_id,
        topic_slug="tactile_world_models",
        name="Tactile World Models",
        proposal_type="new_topic",
        summary_zh="将触觉反馈融入视频/隐空间世界模型。",
        rationale_zh="近两周多篇高分论文联合触觉预测与灵巧操作。",
        description="Predictive visuotactile world models for contact-rich dexterous manipulation.",
        aliases=["Visuotactile World Model", "Tactile Dynamics"],
        arxiv_terms=["tactile world model", "visuotactile dynamics"],
        x_query_terms=["tactile world model", "visuotactile dynamics"],
        evidence=[ProposalEvidence(title="TacWorld", url="https://arxiv.org/abs/2611.00001", source="arxiv")],
        novelty_score=0.92,
    )
    p_dup = p_new.model_copy(update={"id": "prop_new_tactile_dup"})
    p_expand = TopicProposal(
        id="prop_expand_vla",
        run_id=run.run_id,
        topic_slug="vla_fast_tokenizers",
        name="VLA Action Tokenizers",
        proposal_type="expand_aliases",
        target_topic_id="vla",
        summary_zh="为 VLA 增补 FAST / OAT 动作分词器别名。",
        rationale_zh="高频新术语提升检索召回。",
        aliases=["FAST Tokenizer", "Action Tokenizer"],
        arxiv_terms=["action tokenizer VLA"],
        x_query_terms=["action tokenizer"],
    )
    p_anti = TopicProposal(
        id="prop_anti_drone_rc",
        run_id=run.run_id,
        topic_slug="consumer_fpv_drone_reviews",
        name="消费级穿越机测评",
        proposal_type="new_anti_rule",
        summary_zh="过滤纯消费级 FPV 无人机开箱与测评视频。",
        description="Consumer FPV drone unboxing and hobbyist flight reviews without robotics research.",
    )
    p_dismiss = TopicProposal(
        id="prop_dismiss_quantum",
        run_id=run.run_id,
        topic_slug="quantum_chemistry",
        name="Quantum Chemistry",
        proposal_type="new_topic",
        summary_zh="量子化学方向。",
    )

    saved_props = store.save_proposals([p_new, p_dup, p_expand, p_anti, p_dismiss])
    # Duplicate pending slug+type should be deduplicated
    assert len(saved_props) == 4
    assert len(store.list_proposals(status="pending")) == 4

    v_before = store.get_profile_version()
    review_res = store.review_proposals(
        accept_ids=[p_new.id, p_expand.id, p_anti.id],
        dismiss_ids=[p_dismiss.id],
        watchlist_store=wl_store,
        config_path=cfg_path,
    )

    assert review_res["accepted"] == [p_new.id, p_expand.id, p_anti.id]
    assert review_res["dismissed"] == [p_dismiss.id]
    assert review_res["profile_version"] == v_before + 1
    assert review_res["pending_proposals_count"] == 0
    assert review_res["scope_sync"]["config_synced"] is True

    # Verify new_topic accepted
    new_topic = store.get_topic("tactile_world_models")
    assert new_topic is not None
    assert new_topic.source == "weekly_discovery"
    assert new_topic.category == "emerging"

    # Verify expand_aliases merged into `vla`
    vla_topic = store.get_topic("vla")
    assert vla_topic is not None
    assert "FAST Tokenizer" in vla_topic.aliases
    assert "action tokenizer VLA" in vla_topic.arxiv_terms

    # Verify new_anti_rule accepted
    assert store.get_anti_rule("consumer_fpv_drone_reviews") is not None

    # Verify dismissed slug tracked
    assert "quantum_chemistry" in store.list_recent_dismissed_slugs(days=60)

    # Verify WatchlistStore sync created x_topic_focus_tactile_world_models & preserved pinned x_topic_vla
    focus_src = wl_store.get_source(f"{FOCUS_X_TOPIC_PREFIX}tactile_world_models")
    assert focus_src is not None
    assert focus_src.kind == "x_topic"
    assert focus_src.status == "active"
    assert "-is:retweet" in focus_src.handle
    assert "robot" in focus_src.handle.lower()
    assert "bluesky" not in focus_src.kind

    pinned_vla = wl_store.get_source("x_topic_vla")
    assert pinned_vla is not None and pinned_vla.pinned is True and pinned_vla.status == "active"

    # Deactivating the topic pauses its managed x_topic_focus_* entry
    store.upsert_topic(new_topic.model_copy(update={"active": False}))
    resync = store.sync_scopes(watchlist_store=wl_store, config_path=cfg_path)
    assert f"{FOCUS_X_TOPIC_PREFIX}tactile_world_models" in resync["x_topics_paused"]
    paused_src = wl_store.get_source(f"{FOCUS_X_TOPIC_PREFIX}tactile_world_models")
    assert paused_src is not None and paused_src.status == "paused"

    # Verify config.yaml preserved other sections and updated profile
    reloaded_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert reloaded_cfg["storage"]["data_dir"] == "./data"
    assert reloaded_cfg["llm"]["tier1_model"] == "gemini-4-hydrogen"
    assert "VLA (Vision-Language-Action)" in reloaded_cfg["profile"]["research_interests"]
    assert "消费级穿越机测评" in reloaded_cfg["profile"]["anti_interests"]

    # Health summary check
    hs = store.health_summary()
    assert hs["latest_run_id"] == "run_2026_w48"
    assert hs["pending_proposals_count"] == 0
    assert hs["active_topics_count"] >= 10


def test_sqlite_and_lancedb_delete_helpers(tmp_path: Path):
    db_path = tmp_path / "test.db"
    repo = SQLiteRepository(db_path)

    # Test get_meta / set_meta
    assert repo.get_meta("missing_key", "fallback") == "fallback"
    repo.set_meta("custom_flag", "enabled")
    assert repo.get_meta("custom_flag") == "enabled"
    repo.set_meta("custom_flag", "updated")
    assert repo.get_meta("custom_flag") == "updated"

    # Create deep_read_queue table to verify delete_items cleans it
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE deep_read_queue (
                item_id TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'queued'
            )
            """
        )

    keep_item = ResearchItem(
        id="arxiv_2601.00001",
        source_type="paper",
        source_name="arxiv",
        title="Dexterous Hand Manipulation with Real2Sim",
        abstract="Contact-rich dexterous hand control via differentiable Real2Sim.",
        published_at="2026-01-10T00:00:00Z",
        canonical_url="https://arxiv.org/abs/2601.00001",
    )
    del_item = ResearchItem(
        id="blog_nv_gaming_1",
        source_type="blog",
        source_name="nvidia_blog",
        title="GeForce NOW Adds 12 New RTX Games for Black Friday",
        abstract="Stream DLSS 4 video games on GeForce NOW.",
        published_at="2026-01-11T00:00:00Z",
        canonical_url="https://blogs.nvidia.com/blog/geforce-now-black-friday",
    )
    repo.upsert_item(keep_item)
    repo.upsert_item(del_item)

    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO deep_read_queue (item_id, status) VALUES (?, 'queued')", (del_item.id,))
        conn.execute("INSERT INTO deep_read_queue (item_id, status) VALUES (?, 'queued')", (keep_item.id,))
        conn.commit()

    repo.save_digest(
        DailyDigest(
            date="2026-01-11",
            summary_md="Daily digest",
            item_ids=[keep_item.id, del_item.id],
        )
    )

    # Index both into LanceDB
    vstore = LanceDBStore(tmp_path / "lancedb", HashFallbackEmbedder())
    vstore.index_chunks(
        chunk_markdown(
            item_id=keep_item.id,
            title=keep_item.title,
            source_name=keep_item.source_name,
            text=keep_item.abstract,
        )
        + chunk_markdown(
            item_id=del_item.id,
            title=del_item.title,
            source_name=del_item.source_name,
            text=del_item.abstract,
        ),
        rebuild_fts=True,
    )
    assert vstore.count_chunks() == 2

    # Delete spam item from SQLite & LanceDB
    deleted = repo.delete_items([del_item.id, "nonexistent_id"])
    assert deleted == 1
    assert repo.get_item(del_item.id) is None
    assert repo.get_item(keep_item.id) is not None
    assert repo.fts_search("GeForce Black Friday") == []
    assert len(repo.fts_search("dexterous Real2Sim")) == 1

    with sqlite3.connect(db_path) as conn:
        q_rows = [r[0] for r in conn.execute("SELECT item_id FROM deep_read_queue").fetchall()]
    assert q_rows == [keep_item.id]

    digest = repo.get_digest("2026-01-11")
    assert digest is not None
    assert digest.item_ids == [keep_item.id]

    # Delete from LanceDB (remaining rows > 0 -> FTS stays searchable)
    assert vstore.delete_items([del_item.id], rebuild_fts=True) == 1
    assert vstore.count_chunks() == 1
    hits = vstore.search("dexterous hand Real2Sim", limit=5, mode="hybrid")
    assert [h.item_id for h in hits] == [keep_item.id]

    # Deleting the final item leaves table empty safely without raising
    assert vstore.delete_items([keep_item.id], rebuild_fts=True) == 1
    assert vstore.count_chunks() == 0
    assert vstore.search("dexterous", limit=5, mode="hybrid") == []


def test_semantic_filter_nav_stubs_llm_cache_and_invalidation(tmp_path: Path):
    db_path = tmp_path / "paperflow.db"
    profile_store = InterestProfileStore(db_path)

    nav_stub_blog = RawResearchItem(
        id="blog_nav_1",
        source_type="blog",
        source_name="stanford_iris_lab",
        title="IRIS Research Group",
        abstract="Home People Publications Research Contact",
        canonical_url="https://irislab.stanford.edu/",
    )
    tiny_tweet = RawResearchItem(
        id="social_tiny_1",
        source_type="social",
        source_name="x_random",
        title="@user: Feel lonley",
        abstract="Feel lonley",
        canonical_url="https://x.com/user/status/1",
    )
    tweet_with_arxiv = RawResearchItem(
        id="social_short_paper",
        source_type="social",
        source_name="x_drjimfan",
        title="@DrJimFan: New VLA!",
        abstract="New VLA! https://arxiv.org/abs/2611.12345",
        canonical_url="https://x.com/DrJimFan/status/2",
        arxiv_id="2611.12345",
    )
    cs_ro_paper = RawResearchItem(
        id="arxiv_2611.11111",
        source_type="paper",
        source_name="arxiv",
        title="Bimanual Dexterous Hand Retargeting",
        abstract="Dexterous manipulation on multi-finger robot hands.",
        canonical_url="https://arxiv.org/abs/2611.11111",
        categories=["cs.RO"],
    )
    gh_release = RawResearchItem(
        id="gh_openpi_v2",
        source_type="blog",
        source_name="gh_openpi",
        title="v0.2.0 Release",
        abstract="Added pi0.5 weights and fast action tokenizer.",
        canonical_url="https://github.com/Physical-Intelligence/openpi/releases/tag/v0.2.0",
    )
    gaming_blog = RawResearchItem(
        id="blog_nv_geforce",
        source_type="blog",
        source_name="nvidia_blog",
        title="GeForce NOW Adds DLSS 4 Titles This Week",
        abstract="Stream the latest AAA games on RTX servers.",
        canonical_url="https://blogs.nvidia.com/blog/geforce-now-thursday/",
    )
    rsi_stock_tweet = RawResearchItem(
        id="social_rsi_stock",
        source_type="social",
        source_name="x_topic_focus_rsi",
        title="@trader: NVDA RSI hit 72 on the 4h stock chart!",
        abstract="NVDA Relative Strength Index (RSI) is overbought, buying puts.",
        canonical_url="https://x.com/trader/status/99",
    )
    medical_paper = RawResearchItem(
        id="arxiv_2611.22222",
        source_type="paper",
        source_name="arxiv",
        title="Clinical Hypertension Screening with Wearable PPG Sensors",
        abstract="We evaluate blood pressure prediction on 4,000 hospital patients.",
        canonical_url="https://arxiv.org/abs/2611.22222",
        categories=["cs.LG"],
    )
    borderline_paper = RawResearchItem(
        id="arxiv_2611.33333",
        source_type="paper",
        source_name="arxiv",
        title="3D Spatial Video Generation for Interactive Environments",
        abstract="Action-controllable 3D video generation.",
        canonical_url="https://arxiv.org/abs/2611.33333",
        categories=["cs.CV"],
    )

    # Direct deterministic stub checks
    assert SemanticContentFilter.is_obvious_nav_stub(nav_stub_blog)[0] is True
    assert SemanticContentFilter.is_obvious_nav_stub(tiny_tweet)[0] is True
    assert SemanticContentFilter.is_obvious_nav_stub(tweet_with_arxiv)[0] is False
    assert SemanticContentFilter.is_obvious_nav_stub(gaming_blog)[0] is False

    fake_llm = FakeLLM(
        decisions_by_id={
            "blog_nv_geforce": {
                "decision": "reject",
                "matched_topics": [],
                "matched_anti_rule": "gaming_consumer_hardware",
                "confidence": 0.97,
                "reason": "GeForce NOW gaming promo unrelated to robotics.",
            },
            "social_rsi_stock": {
                "decision": "reject",
                "matched_topics": [],
                "matched_anti_rule": "social_chatter_spam",
                "confidence": 0.95,
                "reason": "Stock trading RSI indicator chatter, not robot self-improvement.",
            },
            "arxiv_2611.22222": {
                "decision": "reject",
                "matched_topics": [],
                "matched_anti_rule": "off_domain_verticals",
                "confidence": 0.91,
                "reason": "Clinical hypertension paper with no robotics transfer.",
            },
            # Low-confidence reject on non-cs.RO paper (< 0.75 paper threshold) -> kept!
            "arxiv_2611.33333": {
                "decision": "reject",
                "matched_topics": [],
                "matched_anti_rule": "",
                "confidence": 0.70,
                "reason": "Uncertain relevance.",
            },
        }
    )

    sfilter = SemanticContentFilter(
        profile_store,
        fake_llm,
        SemanticFilterConfig(batch_size=10, min_confidence_to_reject=0.65),
    )

    all_items = [
        nav_stub_blog,
        tiny_tweet,
        tweet_with_arxiv,
        cs_ro_paper,
        gh_release,
        gaming_blog,
        rsi_stock_tweet,
        medical_paper,
        borderline_paper,
    ]
    accepted, rejected = sfilter.filter_items(all_items)

    accepted_ids = [i.id for i in accepted]
    rejected_ids = [r.item_id for r in rejected]

    assert accepted_ids == [
        "social_short_paper",
        "arxiv_2611.11111",
        "gh_openpi_v2",
        "arxiv_2611.33333",
    ]
    assert set(rejected_ids) == {
        "blog_nav_1",
        "social_tiny_1",
        "blog_nv_geforce",
        "social_rsi_stock",
        "arxiv_2611.22222",
    }

    # Verify cs.RO paper, gh_openpi, and nav stubs were NOT sent to LLM
    assert len(fake_llm.calls) == 1
    sent_prompt = fake_llm.calls[0]["prompt"]
    assert "arxiv_2611.11111" not in sent_prompt
    assert "gh_openpi_v2" not in sent_prompt
    assert "blog_nav_1" not in sent_prompt
    assert "social_tiny_1" not in sent_prompt
    assert "RSI (Robot Self-Improvement" in sent_prompt
    assert "gaming_consumer_hardware" in sent_prompt

    # Second pass with cache hits skips LLM completely for already-rejected items!
    prev_call_count = len(fake_llm.calls)
    acc2, rej2 = sfilter.filter_items([gaming_blog, rsi_stock_tweet], use_cache=True)
    assert acc2 == []
    assert len(rej2) == 2
    assert len(fake_llm.calls) == prev_call_count  # zero new LLM calls!

    # Rescue (delete_rejection) removes it from cache
    rescued = profile_store.delete_rejection("blog_nv_geforce")
    assert rescued is not None and rescued.item_id == "blog_nv_geforce"
    assert profile_store.is_rejected("blog_nv_geforce") is False

    # Bumping profile_version invalidates cached rejection for `social_rsi_stock`
    profile_store.bump_profile_version()
    assert profile_store.is_rejected(
        "social_rsi_stock",
        rsi_stock_tweet.canonical_url,
        profile_version=profile_store.get_profile_version(),
    ) is False
    # Calling filter_items now re-evaluates via LLM!
    sfilter.filter_items([rsi_stock_tweet], use_cache=True)
    assert len(fake_llm.calls) == prev_call_count + 1

    # Transient LLM error fails open (accepts rather than silently dropping)
    failing_filter = SemanticContentFilter(profile_store, FakeLLM(fail=True))
    acc_fail, rej_fail = failing_filter.filter_items([tweet_with_arxiv], use_cache=False)
    assert [i.id for i in acc_fail] == ["social_short_paper"]
    assert rej_fail == []


def test_semantic_filter_heuristic_fallback_and_audit_existing(tmp_path: Path):
    db_path = tmp_path / "paperflow.db"
    profile_store = InterestProfileStore(db_path)
    repo = SQLiteRepository(db_path)
    vstore = LanceDBStore(tmp_path / "lancedb", HashFallbackEmbedder())

    items = [
        ResearchItem(
            id="blog_good_pi",
            source_type="blog",
            source_name="physical_intelligence",
            title="pi0.5: Open-World VLA Generalization",
            abstract="Vision-language-action policy for dexterous bimanual household manipulation.",
            published_at="2026-02-10T00:00:00Z",
            canonical_url="https://physicalintelligence.company/blog/pi05",
        ),
        ResearchItem(
            id="blog_bad_geforce",
            source_type="blog",
            source_name="nvidia_blog",
            title="GeForce NOW Black Friday Deals with DLSS 4",
            abstract="Play top video games in the cloud this Black Friday.",
            published_at="2026-02-11T00:00:00Z",
            canonical_url="https://blogs.nvidia.com/blog/geforce-now-deals",
        ),
        ResearchItem(
            id="social_bad_spam",
            source_type="social",
            source_name="x_topic_agentic_rl",
            title="@spam: Buy the dip on memecoin solana stock ticker!",
            abstract="Crypto trading signals and Relative Strength Index chart!",
            published_at="2026-02-12T00:00:00Z",
            canonical_url="https://x.com/spam/status/777",
        ),
        ResearchItem(
            id="blog_starred_pr",
            source_type="blog",
            source_name="openai_news",
            title="Series D Funding Round Raises $500M and Appoints New CFO",
            abstract="Corporate announcement about Series D funding.",
            published_at="2026-02-12T00:00:00Z",
            canonical_url="https://example.com/news/series-d",
            read_status="starred",
        ),
        ResearchItem(
            id="blog_deepread_done",
            source_type="blog",
            source_name="nvidia_blog",
            title="GeForce RTX Game Ready Driver",
            abstract="Gaming driver release.",
            published_at="2026-02-12T00:00:00Z",
            canonical_url="https://blogs.nvidia.com/blog/driver",
            tier2_status="done",
        ),
    ]
    for it in items:
        repo.upsert_item(it)
        vstore.index_chunks(
            chunk_markdown(
                item_id=it.id,
                title=it.title,
                source_name=it.source_name,
                text=it.abstract,
            ),
            rebuild_fts=True,
        )

    assert vstore.count_chunks() == 5

    sfilter = SemanticContentFilter(profile_store, HeuristicOnlyLLM())

    # 1) Dry run reports rejections but does NOT delete or persist rejections
    dry = sfilter.audit_existing_items(
        repo,
        vstore,
        source_types=("social", "blog"),
        dry_run=True,
        preserve_starred=True,
    )
    assert dry["dry_run"] is True
    assert dry["total_checked"] == 3  # 2 protected (starred + tier2_status=done)
    assert dry["kept_count"] == 1
    assert dry["rejected_count"] == 2
    assert dry["deleted_count"] == 0
    assert {r["id"] for r in dry["rejected_items"]} == {"blog_bad_geforce", "social_bad_spam"}
    assert repo.get_item("blog_bad_geforce") is not None
    assert profile_store.list_rejections() == []

    # 2) Live run deletes rejected items from SQLite & LanceDB, keeps good + starred + tier2_done
    live = sfilter.audit_existing_items(
        repo,
        vstore,
        source_types=("social", "blog"),
        dry_run=False,
        preserve_starred=True,
    )
    assert live["dry_run"] is False
    assert live["deleted_count"] == 2
    assert repo.get_item("blog_bad_geforce") is None
    assert repo.get_item("social_bad_spam") is None
    assert repo.get_item("blog_good_pi") is not None
    assert repo.get_item("blog_starred_pr") is not None
    assert repo.get_item("blog_deepread_done") is not None
    assert vstore.count_chunks() == 3

    # Rejections persisted for audit/rescue UI
    persisted_rej = profile_store.list_rejections(limit=20)
    assert {r.item_id for r in persisted_rej} == {"blog_bad_geforce", "social_bad_spam"}
    social_only = profile_store.list_rejections(limit=20, source_type="social")
    assert [r.item_id for r in social_only] == ["social_bad_spam"]
