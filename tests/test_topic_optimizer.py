from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from paperflow.api import create_app
from paperflow.pipeline.interest_profile import (
    FOCUS_X_TOPIC_PREFIX,
    FocusTopic,
    InterestProfileStore,
)
from paperflow.pipeline.topic_optimizer import (
    FocusTopicDraft,
    FocusTopicOptimizer,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_temp_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "pf_opt_ws"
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
    cfg = yaml.safe_load((ws / "config.yaml").read_text(encoding="utf-8"))
    cfg["topic_discovery"]["scan_live_arxiv"] = False
    cfg["topic_discovery"]["scan_live_hf"] = False
    cfg["schedule"]["catch_up_on_start"] = False
    (ws / "config.yaml").write_text(
        yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return ws


class MockOptimizerLLM:
    def __init__(self, payload: dict | None = None, *, fail: bool = False) -> None:
        self.provider = "gemini_api"
        self.payload = payload or {}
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
            raise RuntimeError("Simulated upstream 503 error")
        return json.dumps(self.payload, ensure_ascii=False)


class HeuristicOnlyLLM:
    provider = "heuristic"

    def generate_text(self, *args, **kwargs) -> str:
        raise AssertionError("generate_text must not be called in heuristic mode")


def test_optimizer_llm_enriches_brief_3dgs_and_sanitizes_queries(tmp_path: Path):
    store = InterestProfileStore(tmp_path / "pf.db")
    mock_llm = MockOptimizerLLM(
        {
            "suggested_slug": "3dgs_agentic_editing_mesh",
            "name": "3DGS: Agentic Editing, Object Motion & Mesh Extraction",
            "description": (
                "3D Gaussian Splatting (3DGS) combined with agentic scene planning, "
                "object-level relocation/manipulation inside 3DGS scenes, and 3DGS-to-mesh "
                "surface extraction (2DGS, SuGaR, GOF) for robotics and simulation. "
                "Exclude pure consumer rendering promos or non-technical art showcases."
            ),
            "aliases": [
                "3D Gaussian Splatting",
                "3DGS-to-Mesh",
                "Editable 3DGS",
                "Agentic 3DGS",
                "2DGS",
                "AI",  # generic buzzword -> must be stripped
            ],
            "arxiv_terms": [
                'all:"3D Gaussian splatting mesh"',  # prefix & quotes -> sanitized
                "Gaussian splatting object editing OR dynamic 3DGS",  # accidental OR -> split
                "agentic Gaussian splatting",
                "mesh",  # overly generic single word -> stripped
                "三维高斯网格",  # Chinese -> stripped for arXiv
            ],
            "x_query_terms": [
                '"3DGS mesh" -is:retweet lang:en',  # stray X operators -> stripped
                "editable 3DGS",
                "agentic 3DGS",
                "Gaussian Splatting mesh",
                "3D",  # generic single token -> stripped
            ],
            "summary_zh": "已将简略的 3DGS 方向补全为涵盖 Agentic、物体移动编辑与转 Mesh 重建的完整语义与检索配置。",
            "changes_zh": [
                "明确 3DGS + Agentic、物体移动编辑与 3DGS->Mesh 三大子意图及排除边界",
                "补全 5 个英文学术别名与 4 组 arXiv 检索短语",
                "生成 4 组 X 社区话题查询词并自动纳入 cs.GR 图形学分类",
            ],
            "overlap_warnings_zh": [
                "与现有核心方向「Real2Sim」存在部分 3DGS 交集，已突出 Agentic 编辑、物体移动与 Mesh 转换的独立侧重。"
            ],
            "suggested_anti_hints_zh": ["避免使用泛词 mesh / 3D，防止引入无关建模广告与游戏演示"],
        }
    )

    optimizer = FocusTopicOptimizer(store, mock_llm)
    draft = FocusTopicDraft(
        name="3dgs",
        description="关注3dgs + agentic。 以及3dgs内的物体移动， 3dgs -> mesh等方向",
        category="adjacent",
    )
    outcome = optimizer.optimize(draft)

    assert len(mock_llm.calls) == 1
    assert mock_llm.calls[0]["tier"] == "tier1"
    assert mock_llm.calls[0]["response_mime_type"] == "application/json"
    # Existing active topics & anti-rules are injected for context
    assert "Real2Sim" in mock_llm.calls[0]["prompt"]
    assert "gaming_consumer_hardware" in mock_llm.calls[0]["prompt"]

    topic = outcome.topic
    opt = outcome.optimization
    # ASCII draft name `3dgs` keeps predictable slug `3dgs`
    assert topic.id == "3dgs"
    assert "3DGS" in topic.name
    assert "3D Gaussian Splatting" in topic.aliases
    assert "AI" not in topic.aliases

    # Sanitized arXiv terms: no quotes, no prefixes, no Chinese, no bare `mesh`
    assert "3D Gaussian splatting mesh" in topic.arxiv_terms
    assert "Gaussian splatting object editing" in topic.arxiv_terms
    assert "dynamic 3DGS" in topic.arxiv_terms
    assert "agentic Gaussian splatting" in topic.arxiv_terms
    assert "mesh" not in [t.lower() for t in topic.arxiv_terms]
    assert not any("三维" in t for t in topic.arxiv_terms)

    # Sanitized X terms: no `-is:retweet`, no bare `3D`
    assert "3DGS mesh" in topic.x_query_terms
    assert "editable 3DGS" in topic.x_query_terms
    assert "agentic 3DGS" in topic.x_query_terms
    assert "3D" not in topic.x_query_terms

    # Query previews include cs.GR for 3DGS/mesh and 3D/mesh/robot context for X
    assert opt.optimized is True
    assert opt.mode == "llm"
    assert "cat:cs.GR" in opt.arxiv_query_preview
    assert "cat:cs.RO" in opt.arxiv_query_preview
    assert "3D" in opt.x_query_preview and "mesh" in opt.x_query_preview and "robot" in opt.x_query_preview
    assert "-is:retweet lang:en" in opt.x_query_preview
    assert len(opt.overlap_warnings_zh) == 1


def test_optimizer_chinese_only_name_and_heuristic_fallback(tmp_path: Path):
    store = InterestProfileStore(tmp_path / "pf.db")

    # 1) Pure Chinese input with empty description in heuristic mode
    heur_opt = FocusTopicOptimizer(store, HeuristicOnlyLLM())
    outcome = heur_opt.optimize(
        FocusTopicDraft(
            name="灵巧手触觉操作",
            description="",
            category="emerging",
        )
    )
    assert outcome.optimization.mode == "heuristic"
    assert outcome.optimization.optimized is True
    # Pure Chinese name gets readable semantic English slug instead of random topic_<hex>
    assert not outcome.topic.id.startswith("topic_")
    assert "visuotactile" in outcome.topic.id or "dexterous" in outcome.topic.id
    assert len(outcome.topic.description) > 30
    assert len(outcome.topic.arxiv_terms) >= 2
    assert len(outcome.topic.x_query_terms) >= 2
    assert all(t.isascii() for t in outcome.topic.arxiv_terms)
    assert all(t.isascii() for t in outcome.topic.x_query_terms)
    assert "cat:cs.RO" in outcome.optimization.arxiv_query_preview
    assert "-is:retweet lang:en" in outcome.optimization.x_query_preview

    # 2) Pure Chinese input in LLM mode uses LLM suggested_slug
    llm_opt = FocusTopicOptimizer(
        store,
        MockOptimizerLLM(
            {
                "suggested_slug": "visuotactile_dexterous_manipulation",
                "name": "Visuotactile Dexterous Manipulation (灵巧手触觉操作)",
                "description": "Optical tactile sensing and contact-rich control for multi-fingered dexterous robot hands.",
                "aliases": ["Visuotactile Hand", "GelSight Manipulation"],
                "arxiv_terms": ["visuotactile dexterous hand", "tactile in-hand manipulation"],
                "x_query_terms": ["visuotactile hand", "tactile dexterous"],
                "summary_zh": "已补全灵巧手触觉操作的英文语义与检索词。",
                "changes_zh": ["生成英文语义描述与检索词"],
            }
        ),
    )
    llm_out = llm_opt.optimize(FocusTopicDraft(name="灵巧手触觉操作"))
    assert llm_out.topic.id == "visuotactile_dexterous_manipulation"
    assert llm_out.optimization.mode == "llm"

    # 3) Transient LLM error falls back cleanly to heuristic instead of raising
    failing_opt = FocusTopicOptimizer(store, MockOptimizerLLM(fail=True))
    fallback_out = failing_opt.optimize(
        FocusTopicDraft(
            name="3dgs",
            description="关注3dgs + agentic，物体移动和3dgs -> mesh",
            category="adjacent",
        )
    )
    assert fallback_out.optimization.mode == "heuristic"
    assert fallback_out.optimization.warning != ""
    assert any("gaussian" in t.lower() or "3dgs" in t.lower() for t in fallback_out.topic.arxiv_terms)
    assert any("3dgs" in t.lower() or "gaussian" in t.lower() for t in fallback_out.topic.x_query_terms)


def test_arxiv_extra_queries_prioritizes_newest_user_topic_even_adjacent(tmp_path: Path):
    store = InterestProfileStore(tmp_path / "pf.db")
    store.upsert_topic(
        FocusTopic(
            id="older_user_topic",
            name="Older User Topic",
            description="Older custom topic.",
            arxiv_terms=["older custom robot"],
            category="emerging",
            source="user",
            updated_at="2026-11-20T00:00:00Z",
        )
    )
    store.upsert_topic(
        FocusTopic(
            id="3dgs_mesh_user",
            name="3DGS Agentic & Mesh",
            description="3D Gaussian Splatting object editing and mesh reconstruction.",
            arxiv_terms=["3D Gaussian splatting mesh", "editable 3DGS"],
            category="adjacent",
            source="user",
            updated_at="2026-11-27T15:00:00Z",
        )
    )
    queries = store.build_arxiv_extra_queries(max_queries=5)
    assert len(queries) == 5
    # User-submitted topics take priority (newest user topic first, even with adjacent category)
    assert any("3D Gaussian splatting mesh" in q for q in queries[:2])
    assert any("cat:cs.GR" in q for q in queries[:2])


def test_fastapi_topic_optimization_endpoints_and_auto_optimize(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPERFLOW_LLM_PROVIDER", "heuristic")
    ws = _make_temp_workspace(tmp_path)
    app = create_app(root_dir=ws, enable_scheduler=False)
    state = app.state.paperflow
    client = TestClient(app)

    mock_llm = MockOptimizerLLM(
        {
            "suggested_slug": "3dgs_agentic_mesh",
            "name": "3DGS Agentic Editing & Mesh",
            "description": (
                "Agentic 3D Gaussian Splatting workflows, interactive object motion/editing "
                "within 3DGS scenes, and 3DGS-to-mesh geometry reconstruction."
            ),
            "aliases": ["3D Gaussian Splatting", "3DGS-to-Mesh", "Editable 3DGS", "Agentic 3DGS"],
            "arxiv_terms": [
                "3D Gaussian splatting mesh",
                "editable 3D Gaussian splatting",
                "agentic Gaussian splatting",
            ],
            "x_query_terms": [
                "3DGS mesh",
                "editable 3DGS",
                "agentic 3DGS",
            ],
            "summary_zh": "已为 3DGS 补全 Agentic、物体编辑与转 Mesh 的完整语义定义及双平台检索词。",
            "changes_zh": ["补全语义边界", "生成 3 组 arXiv 检索词", "生成 3 组 X 话题词"],
            "overlap_warnings_zh": [],
            "suggested_anti_hints_zh": [],
        }
    )
    state.topic_optimizer.llm = mock_llm

    ver_start = state.interest_profile_store.get_profile_version()

    # 1) POST /api/interests/topics/optimize -> preview only, zero DB mutation!
    r_prev = client.post(
        "/api/interests/topics/optimize",
        json={
            "name": "3dgs",
            "description": "关注3dgs + agentic。 以及3dgs内的物体移动， 3dgs -> mesh等方向",
            "category": "adjacent",
        },
    )
    assert r_prev.status_code == 200
    prev_data = r_prev.json()
    assert prev_data["optimization"]["mode"] == "llm"
    assert prev_data["optimization"]["optimized"] is True
    assert "3D Gaussian splatting mesh" in prev_data["topic"]["arxiv_terms"]
    assert "3DGS mesh" in prev_data["topic"]["x_query_terms"]
    assert "cat:cs.GR" in prev_data["optimization"]["arxiv_query_preview"]
    assert state.interest_profile_store.get_profile_version() == ver_start
    assert state.interest_profile_store.get_topic("3dgs") is None

    # 2) POST /api/interests/topics (default auto_optimize=True) -> optimizes, saves & syncs X/arXiv/config!
    r_create = client.post(
        "/api/interests/topics",
        json={
            "name": "3dgs",
            "description": "关注3dgs + agentic。 以及3dgs内的物体移动， 3dgs -> mesh等方向",
            "category": "adjacent",
        },
    )
    assert r_create.status_code == 200
    created = r_create.json()
    assert created["topic"]["id"] == "3dgs"
    assert created["optimization"]["mode"] == "llm"
    assert created["optimization"]["optimized"] is True
    assert len(created["topic"]["arxiv_terms"]) == 3
    assert len(created["topic"]["x_query_terms"]) == 3
    assert f"{FOCUS_X_TOPIC_PREFIX}3dgs" in created["scope_sync"]["x_topics_created"]
    assert created["scope_sync"]["config_synced"] is True

    wl_src = state.watchlist_store.get_source(f"{FOCUS_X_TOPIC_PREFIX}3dgs")
    assert wl_src is not None
    assert wl_src.status == "active"
    assert "3DGS mesh" in wl_src.handle
    assert "-is:retweet lang:en" in wl_src.handle

    # 3) POST /api/interests/topics with auto_optimize=False -> skips LLM completely
    calls_before = len(mock_llm.calls)
    r_raw = client.post(
        "/api/interests/topics",
        json={
            "name": "Sparse Raw Topic",
            "description": "Brief note",
            "category": "adjacent",
            "auto_optimize": False,
        },
    )
    assert r_raw.status_code == 200
    raw_data = r_raw.json()
    assert len(mock_llm.calls) == calls_before
    assert raw_data["optimization"]["optimized"] is False
    assert raw_data["optimization"]["mode"] == "skipped"
    assert raw_data["topic"]["arxiv_terms"] == []
    assert raw_data["topic"]["x_query_terms"] == []

    # 4) POST /api/interests/topics/{topic_id}/optimize -> optimizes existing sparse topic & activates X source!
    r_opt_existing = client.post("/api/interests/topics/sparse_raw_topic/optimize")
    assert r_opt_existing.status_code == 200
    opt_ex = r_opt_existing.json()
    assert opt_ex["topic"]["id"] == "sparse_raw_topic"
    assert opt_ex["optimization"]["mode"] == "llm"
    assert len(opt_ex["topic"]["arxiv_terms"]) >= 1
    assert f"{FOCUS_X_TOPIC_PREFIX}sparse_raw_topic" in opt_ex["scope_sync"]["x_topics_created"]
    assert client.post("/api/interests/topics/does_not_exist/optimize").status_code == 404

    # 5) PATCH with auto_optimize=False does not invoke LLM; PATCH with auto_optimize=True does
    calls_before_patch = len(mock_llm.calls)
    r_patch_plain = client.patch(
        "/api/interests/topics/sparse_raw_topic",
        json={"active": False},
    )
    assert r_patch_plain.status_code == 200
    assert len(mock_llm.calls) == calls_before_patch
    assert "optimization" not in r_patch_plain.json()

    r_patch_opt = client.patch(
        "/api/interests/topics/sparse_raw_topic",
        json={"active": True, "auto_optimize": True},
    )
    assert r_patch_opt.status_code == 200
    assert len(mock_llm.calls) == calls_before_patch + 1
    assert r_patch_opt.json()["optimization"]["mode"] == "llm"


def test_cli_and_mcp_add_and_optimize_topic(tmp_path: Path, monkeypatch):
    ws = _make_temp_workspace(tmp_path)
    monkeypatch.setenv("PAPERFLOW_ROOT", str(ws))
    monkeypatch.setenv("PAPERFLOW_LLM_PROVIDER", "heuristic")

    from typer.testing import CliRunner
    from paperflow.cli import app as cli_app
    from paperflow.mcp_server import add_focus_topic, optimize_focus_topic

    runner = CliRunner()

    # CLI add-topic --dry-run
    res_dry = runner.invoke(
        cli_app,
        ["add-topic", "3dgs", "--desc", "关注3dgs + agentic，物体移动，3dgs -> mesh", "--dry-run"],
    )
    assert res_dry.exit_code == 0
    assert '"dry_run": true' in res_dry.stdout
    assert "3D Gaussian splatting" in res_dry.stdout

    # CLI add-topic live
    res_add = runner.invoke(
        cli_app,
        ["add-topic", "触觉灵巧手", "--category", "emerging"],
    )
    assert res_add.exit_code == 0
    assert '"optimized": true' in res_add.stdout

    # CLI optimize-topic on seeded/existing topic
    res_opt = runner.invoke(cli_app, ["optimize-topic", "real2sim", "--dry-run"])
    assert res_opt.exit_code == 0
    assert '"dry_run": true' in res_opt.stdout

    # MCP add_focus_topic & optimize_focus_topic
    mcp_added = json.loads(
        add_focus_topic(
            name="3dgs",
            description="关注3dgs + agentic 以及 3dgs -> mesh",
            category="adjacent",
            auto_optimize=True,
        )
    )
    assert mcp_added["topic"]["id"] == "3dgs"
    assert mcp_added["optimization"]["optimized"] is True
    assert len(mcp_added["topic"]["arxiv_terms"]) >= 2
    assert len(mcp_added["topic"]["x_query_terms"]) >= 2

    mcp_opt = json.loads(optimize_focus_topic("3dgs", dry_run=True))
    assert mcp_opt["dry_run"] is True
    assert mcp_opt["optimization"]["optimized"] is True
