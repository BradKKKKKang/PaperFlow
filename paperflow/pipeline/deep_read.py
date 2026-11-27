from __future__ import annotations

import logging
from pathlib import Path

from paperflow.adapters.arxiv import fetch_paper_fulltext
from paperflow.adapters.blogs import fetch_article_markdown
from paperflow.config import Settings
from paperflow.llm.client import LLMClient
from paperflow.models import ResearchItem
from paperflow.storage.gdrive_sync import ArchiveManager
from paperflow.storage.lancedb_store import LanceDBStore, chunk_markdown
from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)


class DeepReader:
    """Executes Tier-2 deep summarization governed by skills/paper-summarizer/SKILL.md."""

    def __init__(
        self,
        settings: Settings,
        repo: SQLiteRepository,
        vector_store: LanceDBStore,
        llm: LLMClient,
        archive: ArchiveManager,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.vector_store = vector_store
        self.llm = llm
        self.archive = archive

    def summarize_item(self, item_id: str, *, use_heavy_model: bool = False) -> ResearchItem:
        item = self.repo.get_item(item_id)
        if not item:
            raise ValueError(f"Item not found: {item_id}")

        self.repo.update_fields(item_id, tier2_status="pending")

        parsed_md = ""
        pdf_bytes: bytes | None = None

        try:
            # 1. Fetch best available full text + PDF
            if item.source_type == "paper" or item.arxiv_id or item.pdf_url:
                parsed_md, pdf_bytes = fetch_paper_fulltext(
                    arxiv_id=item.arxiv_id,
                    pdf_url=item.pdf_url or item.related_pdf_url,
                )
            if not parsed_md and item.canonical_url and item.source_type == "blog":
                try:
                    blog_md, _, pdfs, _, _ = fetch_article_markdown(item.canonical_url)
                    parsed_md = blog_md
                    if not pdf_bytes and (item.related_pdf_url or pdfs):
                        _, pdf_bytes = fetch_paper_fulltext(pdf_url=item.related_pdf_url or pdfs[0])
                except Exception as exc:
                    logger.warning("Full blog fetch failed for %s: %s", item.id, exc)

            # Reuse previously cached parsed text if network fetch returned empty
            if not parsed_md and item.parsed_text_path and Path(item.parsed_text_path).exists():
                parsed_md = Path(item.parsed_text_path).read_text(encoding="utf-8")

            # 2. Generate structured deep summary using SKILL.md
            deep_md = self.llm.generate_deep_summary(
                item,
                full_text=parsed_md or item.abstract,
                pdf_bytes=pdf_bytes,
                use_heavy_model=use_heavy_model,
            )

            # 3. Persist bundle locally (ready for 30TB Drive mirror)
            item = item.model_copy(
                update={
                    "tier2_status": "done",
                    "deep_summary_md": deep_md,
                }
            )
            folder = self.archive.write_item_bundle(
                item,
                parsed_md=parsed_md or None,
                pdf_bytes=pdf_bytes,
            )
            parsed_path = str(folder / "parsed.md") if (folder / "parsed.md").exists() else item.parsed_text_path
            item = item.model_copy(
                update={
                    "local_dir": str(folder),
                    "parsed_text_path": parsed_path,
                }
            )
            self.repo.upsert_item(item)

            # 4. Chunk full text + deep summary into LanceDB for hybrid RAG
            rag_corpus = f"# Deep Summary\n{deep_md}\n\n# Full Content\n{parsed_md or item.abstract}"
            chunks = chunk_markdown(
                item_id=item.id,
                title=item.title,
                source_name=item.source_name,
                text=rag_corpus,
            )
            self.vector_store.index_chunks(chunks, rebuild_fts=True)
            return item
        except Exception:
            self.repo.update_fields(item_id, tier2_status="failed")
            raise
