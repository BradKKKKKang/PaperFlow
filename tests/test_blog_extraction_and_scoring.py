from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from paperflow.adapters.base import extract_hf_urls
from paperflow.adapters.blogs import (
    ArticleContent,
    enrich_raw_item_from_linked_artifacts,
    extract_article_from_html,
)
from paperflow.llm.client import LLMClient
from paperflow.models import RawResearchItem, Tier1Evaluation


def test_extract_article_ignores_nested_widget_articles_inside_main():
    """Regression for Zero-WAM-style project pages where <main> contains tiny <article> pipeline nodes."""
    html = """
    <html>
      <head>
        <title>Zero-WAM: In-Context World-Action Modeling</title>
      </head>
      <body>
        <header class="site-nav"><nav><a href="#top">Zero-WAM</a><a href="#eval">Eval</a></nav></header>
        <main id="top">
          <section class="hero">
            <h1>Zero-WAM: In-Context World-Action Modeling from Human Videos</h1>
            <a href="https://arxiv.org/abs/2608.26103">arXiv</a>
            <a href="https://github.com/robbyant-research/Zero-WAM">GitHub</a>
            <a href="https://huggingface.co/datasets/Robbyant-Research/HumanGen">Data</a>
            <a href="https://huggingface.co/Robbyant-Research/zero-wam-pretrain">Pre-train</a>
          </section>
          <section id="method">
            <h2>Zero-WAM Framework</h2>
            <p>We introduce Zero-WAM, an in-context world-action pre-training framework trained on 74.2K human-robot ICL pairs across 8.6K tasks using in-context future chunk prediction (IFP).</p>
          </section>
          <section id="pipeline">
            <article class="pipeline-node"><span>Task-diverse<br/>Robot Data</span></article>
            <article class="pipeline-node"><span>Parse video</span></article>
            <article class="pipeline-node"><span>Quality Filter</span></article>
          </section>
          <section id="eval">
            <h2>Task-level Zero-shot Results</h2>
            <p>Across the held-out RoboTwin 2.0 suite, Zero-WAM reaches 46.95% average success, surpassing LingBot-VA (17.45%) by 29.50 percentage points and WAN (10.98%).</p>
          </section>
        </main>
        <footer class="site-footer">Copyright 2026</footer>
      </body>
    </html>
    """
    art = extract_article_from_html(html, url="https://robbyant-research.github.io/Zero-WAM/")
    assert "46.95%" in art.markdown
    assert "74.2K human-robot ICL pairs" in art.markdown
    assert len(art.markdown) > 350
    assert art.arxiv_ids == ["2608.26103"]
    assert art.github_urls == ["https://github.com/robbyant-research/Zero-WAM"]
    assert "https://huggingface.co/datasets/Robbyant-Research/HumanGen" in art.hf_urls
    assert "https://huggingface.co/Robbyant-Research/zero-wam-pretrain" in art.hf_urls


def test_extract_article_still_prefers_single_dominant_article_over_sidebar():
    body_para = " ".join(["Embodied foundation model with closed-loop real-robot evaluation."] * 20)
    html = f"""
    <html>
      <body>
        <main>
          <article>
            <h1>Real2Sim2Real Policy Transfer</h1>
            <p>{body_para}</p>
          </article>
          <aside class="sidebar">Related links and newsletter signup box.</aside>
        </main>
      </body>
    </html>
    """
    art = extract_article_from_html(html, url="https://example.org/blog/real2sim")
    assert "Real2Sim2Real Policy Transfer" in art.markdown
    assert "newsletter signup box" not in art.markdown


def test_extract_hf_urls_filters_generic_pages():
    text = (
        "Check https://huggingface.co/papers/2608.26103 and "
        "https://huggingface.co/datasets/Robbyant-Research/HumanGen and "
        "https://huggingface.co/Robbyant-Research/zero-wam-pretrain and "
        "https://huggingface.co/docs/transformers"
    )
    urls = extract_hf_urls(text)
    assert urls == [
        "https://huggingface.co/datasets/Robbyant-Research/HumanGen",
        "https://huggingface.co/Robbyant-Research/zero-wam-pretrain",
    ]


def test_enrich_raw_item_fuses_arxiv_and_github_readme():
    raw = RawResearchItem(
        id="blog_manual_test",
        source_type="blog",
        source_name="manual_blog",
        title="Zero-WAM",
        abstract="Short lead",
        raw_content="Full project page body with RoboTwin 2.0 46.95% success rate." * 6,
        canonical_url="https://robbyant-research.github.io/Zero-WAM/",
        arxiv_id="2608.26103",
        github_urls=["https://github.com/robbyant-research/Zero-WAM"],
    )
    fake_arxiv = {
        "arxiv_id": "2608.26103",
        "title": "Zero-WAM: In-Context World-Action Modeling",
        "abstract": "Zero-shot cross-task generalization via in-context human video prompts and 74.2K pairs.",
        "authors": ["Jiaming Zhou", "Qihang Zhang"],
        "published_at": "2026-08-27T13:53:16+00:00",
        "categories": ["cs.RO"],
        "comment": "Code and weights released",
        "pdf_url": "https://arxiv.org/pdf/2608.26103.pdf",
        "canonical_url": "https://arxiv.org/abs/2608.26103",
        "github_urls": [],
        "hf_urls": [],
    }
    fake_gh = {
        "repo": "robbyant-research/Zero-WAM",
        "url": "https://github.com/robbyant-research/Zero-WAM",
        "readme_excerpt": "## Release\nPretrained and post-trained checkpoints are open-sourced on Hugging Face.",
        "arxiv_ids": ["2608.26103"],
        "hf_urls": ["https://huggingface.co/Robbyant-Research/zero-wam-pretrain"],
        "pdf_urls": [],
    }
    with (
        patch("paperflow.adapters.blogs.fetch_arxiv_metadata", return_value=fake_arxiv),
        patch("paperflow.adapters.blogs.fetch_github_readme", return_value=fake_gh),
    ):
        enriched = enrich_raw_item_from_linked_artifacts(raw)

    assert enriched.authors == ["Jiaming Zhou", "Qihang Zhang"]
    assert enriched.published_at == "2026-08-27T13:53:16+00:00"
    assert enriched.categories == ["cs.RO"]
    assert "74.2K pairs" in enriched.abstract
    assert "## Linked arXiv Paper (arXiv:2608.26103)" in enriched.raw_content
    assert "## Linked GitHub Repository (robbyant-research/Zero-WAM)" in enriched.raw_content
    assert "https://huggingface.co/Robbyant-Research/zero-wam-pretrain" in enriched.extra["hf_urls"]
    assert set(enriched.extra["enrichment_sources"]) >= {"webpage", "arxiv", "github_readme", "huggingface_links"}


def test_build_tier1_context_preserves_full_body_and_tail_results():
    head = "Opening motivation and problem statement. " * 60
    middle = "Detailed intermediate diagram caption filler. " * 250
    tail = "\n## Task-level Zero-shot Results\nZero-WAM achieves 46.95% average success vs LingBot-VA 17.45%.\n## Linked GitHub Repository (robbyant-research/Zero-WAM)\nWeights released."
    raw = RawResearchItem(
        id="blog_manual_ctx",
        source_type="blog",
        source_name="manual_blog",
        title="Zero-WAM",
        abstract=head[:1500],
        raw_content=head + middle + tail,
        canonical_url="https://robbyant-research.github.io/Zero-WAM/",
        arxiv_id="2608.26103",
        github_urls=["https://github.com/robbyant-research/Zero-WAM"],
        extra={"enrichment_sources": ["webpage", "arxiv", "github_readme"]},
    )
    ctx, completeness = LLMClient._build_tier1_context(raw, max_chars=4000)
    assert completeness == "project_page_enriched"
    assert "Opening motivation" in ctx
    assert "46.95% average success" in ctx
    assert "Linked GitHub Repository" in ctx

    broken = RawResearchItem(
        id="blog_broken",
        source_type="blog",
        source_name="manual_blog",
        title="Broken Page",
        abstract="Task-diverse Robot Data",
        raw_content="Task-diverse Robot Data",
        canonical_url="https://example.org/broken",
    )
    _, broken_comp = LLMClient._build_tier1_context(broken, max_chars=4000)
    assert broken_comp == "excerpt_incomplete"


def test_rescore_endpoint_auto_heals_truncated_blog_item(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient

    from paperflow.api import create_app
    from paperflow.config import load_settings
    from paperflow.models import ResearchItem

    cfg_src = Path("config.yaml").read_text(encoding="utf-8")
    (tmp_path / "config.yaml").write_text(cfg_src, encoding="utf-8")
    (tmp_path / ".env").write_text("PAPERFLOW_LLM_PROVIDER=heuristic\n", encoding="utf-8")
    monkeypatch.setenv("PAPERFLOW_ROOT", str(tmp_path))

    app = create_app(enable_scheduler=False)
    state = app.state.paperflow
    item = ResearchItem(
        id="blog_manual_broken_zw",
        source_type="blog",
        source_name="manual_blog",
        title="Zero-WAM",
        abstract="Task-diverse Robot Data",
        canonical_url="https://robbyant-research.github.io/Zero-WAM/",
        arxiv_id="2608.26103",
        related_pdf_url="https://arxiv.org/pdf/2608.26103.pdf",
        github_urls=["https://github.com/robbyant-research/Zero-WAM"],
        relevance_score=3.9,
        recommendation="archive",
        tldr_zh="正文缺失",
    )
    state.repo.upsert_item(item)

    fake_art = ArticleContent(
        markdown=("Zero-WAM full webpage markdown covering IFP and RoboTwin 2.0 46.95% success rate. " * 15),
        arxiv_ids=["2608.26103"],
        pdf_urls=[],
        github_urls=["https://github.com/robbyant-research/Zero-WAM"],
        page_title="Zero-WAM",
        published_at="",
        hf_urls=["https://huggingface.co/datasets/Robbyant-Research/HumanGen"],
    )
    fake_arxiv = {
        "arxiv_id": "2608.26103",
        "title": "Zero-WAM",
        "abstract": "Official arXiv abstract on in-context WAM with 74.2K human-robot pairs.",
        "authors": ["Jiaming Zhou", "Qihang Zhang"],
        "published_at": "2026-08-27T13:53:16+00:00",
        "categories": ["cs.RO"],
        "comment": "",
        "pdf_url": "https://arxiv.org/pdf/2608.26103.pdf",
        "canonical_url": "https://arxiv.org/abs/2608.26103",
        "github_urls": [],
        "hf_urls": [],
    }
    fake_gh = {
        "repo": "robbyant-research/Zero-WAM",
        "url": "https://github.com/robbyant-research/Zero-WAM",
        "readme_excerpt": "Open code and checkpoints on Hugging Face.",
        "arxiv_ids": ["2608.26103"],
        "hf_urls": ["https://huggingface.co/Robbyant-Research/zero-wam-pretrain"],
        "pdf_urls": [],
    }
    captured_raw: list[RawResearchItem] = []

    def fake_eval(raw: RawResearchItem) -> Tier1Evaluation:
        captured_raw.append(raw)
        return Tier1Evaluation(
            relevance_score=8.7,
            recommendation="deep_read",
            tier="A_MUST_READ",
            auto_deep_read=True,
            tldr_zh="针对语言指令在复杂操作中存在歧义与跨任务泛化难题，提出将人类演示视频作为上下文提示的因果世界-动作模型 Zero-WAM，并基于 74.2K 人机对齐视频对与上下文未来块预测目标进行预训练。在 RoboTwin 2.0 仿真基准上零样本平均成功率达 46.95%，显著领先 LingBot-VA 等视频-动作基线，同时已开源代码、权重与部分数据集。",
            why_it_matters="为 WAM 路线提供人类视频上下文提示的零样本泛化新范式，但真机试验规模细节仍待核实。",
            tags=["WAM", "Ego-Data", "Open-Weights", "Open-Code"],
            sub_scores={"topic_fit": {"score": 9.5, "justification": "Core WAM"}},
            evidence_audit={"key_quant_claim": "46.95% vs 17.45% LingBot-VA on RoboTwin 2.0"},
            input_completeness="project_page_enriched",
            confidence=0.9,
        )

    with (
        patch("paperflow.adapters.blogs.fetch_article_with_meta", return_value=fake_art),
        patch("paperflow.adapters.blogs.fetch_arxiv_metadata", return_value=fake_arxiv),
        patch("paperflow.adapters.blogs.fetch_github_readme", return_value=fake_gh),
        patch.object(state.llm, "evaluate_tier1", side_effect=fake_eval),
    ):
        client = TestClient(app)
        resp = client.post(f"/api/items/{item.id}/rescore")
        assert resp.status_code == 200
        body = resp.json()

    assert len(captured_raw) == 1
    assert "46.95% success rate" in captured_raw[0].raw_content
    assert "## Linked arXiv Paper (arXiv:2608.26103)" in captured_raw[0].raw_content
    assert "## Linked GitHub Repository (robbyant-research/Zero-WAM)" in captured_raw[0].raw_content
    assert body["relevance_score"] == 8.7
    assert body["authors"] == ["Jiaming Zhou", "Qihang Zhang"]
    assert body["published_at"] == "2026-08-27T13:53:16Z"
    assert body["score_breakdown"]["enrichment_sources"]
    assert Path(body["parsed_text_path"]).is_file()


def test_clean_brief_and_score_ui_guardrails():
    """Ensure paper-scoring Skill and frontend keep classic distraction-free brief & score presentation."""
    skill_text = Path("skills/paper-scoring/SKILL.md").read_text(encoding="utf-8")
    assert "严禁" in skill_text
    assert "单段" in skill_text
    assert "只保留 6 维评分" in skill_text
    assert '"tldr_zh": "核心问题与方法：' not in skill_text

    app_tsx = Path("web/src/App.tsx").read_text(encoding="utf-8")
    styles_css = Path("web/src/styles.css").read_text(encoding="utf-8")
    for banned_cls in ("pf-evidence-strip", "pf-brief-list", "pf-callout-enrich-tag"):
        assert banned_cls not in app_tsx
        assert banned_cls not in styles_css

