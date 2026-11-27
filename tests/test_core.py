from pathlib import Path

from paperflow.adapters.base import extract_arxiv_ids, extract_github_urls, normalize_arxiv_id
from paperflow.llm.embeddings import HashFallbackEmbedder
from paperflow.models import ResearchItem
from paperflow.storage.lancedb_store import LanceDBStore, chunk_markdown
from paperflow.storage.sqlite_repo import SQLiteRepository


def test_url_and_id_extractors():
    assert normalize_arxiv_id("https://arxiv.org/abs/2501.12345v2") == "2501.12345"
    assert normalize_arxiv_id("2410.24164") == "2410.24164"
    assert extract_arxiv_ids("See https://arxiv.org/pdf/2410.24164.pdf and arXiv:2502.00001") == [
        "2410.24164",
        "2502.00001",
    ]
    assert extract_github_urls("Code at https://github.com/Physical-Intelligence/openpi.") == [
        "https://github.com/Physical-Intelligence/openpi"
    ]


def test_sqlite_and_lancedb_roundtrip(tmp_path: Path):
    repo = SQLiteRepository(tmp_path / "test.db")
    item = ResearchItem(
        id="arxiv_2410.24164",
        source_type="paper",
        source_name="arxiv",
        title="pi0: A Vision-Language-Action Flow Model for General Robot Control",
        authors=["Physical Intelligence"],
        abstract="We introduce a flow-matching vision-language-action model for dexterous bimanual manipulation.",
        published_at="2024-10-31T00:00:00+00:00",
        canonical_url="https://arxiv.org/abs/2410.24164",
        arxiv_id="2410.24164",
        relevance_score=9.5,
        recommendation="deep_read",
        tldr_zh="提出基于 Flow Matching 的通用具身操作 VLA 模型。",
        tags=["VLA", "Manipulation", "FlowMatching"],
    )
    repo.upsert_item(item)

    fetched = repo.get_item("arxiv_2410.24164")
    assert fetched is not None
    assert fetched.title.startswith("pi0")

    fts_hits = repo.fts_search("bimanual flow")
    assert len(fts_hits) == 1
    assert fts_hits[0][0].id == "arxiv_2410.24164"

    store = LanceDBStore(tmp_path / "lancedb", HashFallbackEmbedder())
    chunks = chunk_markdown(
        item_id=item.id,
        title=item.title,
        source_name=item.source_name,
        text="# Method\nFlow matching action chunking enables 50Hz dexterous bimanual manipulation.",
    )
    assert store.index_chunks(chunks, rebuild_fts=True) == 1
    hits = store.search("dexterous bimanual manipulation", limit=5, mode="hybrid")
    assert len(hits) == 1
    assert hits[0].item_id == "arxiv_2410.24164"
