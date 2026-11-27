from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Iterable

import lancedb
import pyarrow as pa

from paperflow.llm.embeddings import BaseEmbedder
from paperflow.models import ChunkRecord, SearchHit

logger = logging.getLogger(__name__)


def chunk_markdown(
    *,
    item_id: str,
    title: str,
    source_name: str,
    text: str,
    max_chars: int = 1600,
    overlap: int = 200,
) -> list[ChunkRecord]:
    """Split markdown/plain text into overlapping section-aware chunks."""
    if not text.strip():
        return []

    sections: list[tuple[str, str]] = []
    cur_heading = "Overview"
    buf: list[str] = []

    for line in text.splitlines():
        if line.startswith("#"):
            if buf:
                sections.append((cur_heading, "\n".join(buf).strip()))
                buf = []
            cur_heading = line.lstrip("#").strip()[:120] or "Section"
        else:
            buf.append(line)
    if buf:
        sections.append((cur_heading, "\n".join(buf).strip()))

    chunks: list[ChunkRecord] = []
    idx = 0
    for heading, body in sections:
        if not body:
            continue
        start = 0
        while start < len(body):
            end = min(len(body), start + max_chars)
            piece = body[start:end].strip()
            if piece:
                chunks.append(
                    ChunkRecord(
                        chunk_id=f"{item_id}::c{idx}",
                        item_id=item_id,
                        title=title,
                        source_name=source_name,
                        section_title=heading,
                        chunk_text=piece,
                    )
                )
                idx += 1
            if end >= len(body):
                break
            start = max(end - overlap, start + 1)
    return chunks


class LanceDBStore:
    """Local LanceDB store providing vector + native BM25 hybrid search."""

    TABLE_NAME = "paper_chunks"

    def __init__(self, db_dir: Path, embedder: BaseEmbedder) -> None:
        self.db_dir = db_dir
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder
        self.db = lancedb.connect(str(self.db_dir))
        self._fts_ready = False
        self._write_lock = threading.RLock()

    def _schema(self, dim: int) -> pa.Schema:
        return pa.schema(
            [
                pa.field("chunk_id", pa.string()),
                pa.field("item_id", pa.string()),
                pa.field("title", pa.string()),
                pa.field("source_name", pa.string()),
                pa.field("section_title", pa.string()),
                pa.field("chunk_text", pa.string()),
                pa.field("vector", pa.list_(pa.float32(), dim)),
            ]
        )

    def _has_table(self) -> bool:
        res = self.db.list_tables()
        names = getattr(res, "tables", res)
        return self.TABLE_NAME in names

    def _get_or_create_table(self, dim: int):
        if self._has_table():
            return self.db.open_table(self.TABLE_NAME)
        return self.db.create_table(self.TABLE_NAME, schema=self._schema(dim))

    def index_chunks(self, chunks: Iterable[ChunkRecord], rebuild_fts: bool = True) -> int:
        chunk_list = list(chunks)
        if not chunk_list:
            return 0

        texts = [f"{c.title}\n[{c.section_title}]\n{c.chunk_text}" for c in chunk_list]
        vectors = self.embedder.embed_documents(texts)
        if not vectors:
            return 0
        dim = len(vectors[0])

        with self._write_lock:
            table = self._get_or_create_table(dim)

            # Remove old chunks for affected items before re-inserting
            item_ids = sorted({c.item_id for c in chunk_list})
            for iid in item_ids:
                safe_id = iid.replace("'", "''")
                try:
                    table.delete(f"item_id = '{safe_id}'")
                except Exception:
                    pass

            rows = [
                {
                    "chunk_id": c.chunk_id,
                    "item_id": c.item_id,
                    "title": c.title,
                    "source_name": c.source_name,
                    "section_title": c.section_title,
                    "chunk_text": c.chunk_text,
                    "vector": [float(x) for x in vec],
                }
                for c, vec in zip(chunk_list, vectors)
            ]
            table.add(rows)

            if rebuild_fts:
                self.rebuild_fts_index()
        return len(rows)

    def rebuild_fts_index(self) -> None:
        with self._write_lock:
            if not self._has_table():
                return
            table = self.db.open_table(self.TABLE_NAME)
            try:
                table.create_fts_index("chunk_text", replace=True)
                self._fts_ready = True
            except Exception as exc:
                logger.warning("LanceDB FTS index creation skipped: %s", exc)

    def delete_items(self, item_ids: list[str], *, rebuild_fts: bool = True) -> int:
        """Delete all vector/FTS chunks belonging to the given item_ids."""
        unique_ids = list(dict.fromkeys(str(i).strip() for i in item_ids if str(i).strip()))
        if not unique_ids:
            return 0
        with self._write_lock:
            if not self._has_table():
                return 0
            table = self.db.open_table(self.TABLE_NAME)
            processed = 0
            for iid in unique_ids:
                safe_id = iid.replace("'", "''")
                try:
                    table.delete(f"item_id = '{safe_id}'")
                    processed += 1
                except Exception as exc:
                    logger.warning("LanceDB delete failed for %s: %s", iid, exc)
            if rebuild_fts and processed > 0:
                try:
                    if table.count_rows() > 0:
                        self.rebuild_fts_index()
                    else:
                        self._fts_ready = False
                except Exception as exc:
                    logger.warning("LanceDB post-delete FTS refresh skipped: %s", exc)
            return processed

    def search(
        self,
        query: str,
        limit: int = 12,
        mode: str = "hybrid",  # hybrid | vector | fts
    ) -> list[SearchHit]:
        if not self._has_table():
            return []
        table = self.db.open_table(self.TABLE_NAME)
        if table.count_rows() == 0:
            return []

        vec_hits: list[dict] = []
        fts_hits: list[dict] = []

        if mode in ("hybrid", "vector"):
            try:
                qvec = self.embedder.embed_query(query)
                vec_hits = (
                    table.search(qvec)
                    .metric("cosine")
                    .limit(limit * 2)
                    .to_list()
                )
            except Exception as exc:
                logger.warning("Vector search failed: %s", exc)

        if mode in ("hybrid", "fts"):
            try:
                fts_hits = (
                    table.search(query, query_type="fts")
                    .limit(limit * 2)
                    .to_list()
                )
            except Exception as exc:
                logger.debug("FTS search fallback (index may not exist yet): %s", exc)

        # Reciprocal Rank Fusion (RRF) across vector + BM25 results
        rrf_k = 60.0
        scores: dict[str, float] = {}
        best_row: dict[str, dict] = {}

        for rank, row in enumerate(vec_hits, start=1):
            cid = row["chunk_id"]
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
            best_row.setdefault(cid, row)

        for rank, row in enumerate(fts_hits, start=1):
            cid = row["chunk_id"]
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
            best_row.setdefault(cid, row)

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)

        # Deduplicate by item_id while keeping top chunk snippet per item
        seen_items: set[str] = set()
        results: list[SearchHit] = []
        for cid, score in ranked:
            row = best_row[cid]
            iid = row["item_id"]
            if iid in seen_items:
                continue
            seen_items.add(iid)
            results.append(
                SearchHit(
                    item_id=iid,
                    title=row["title"],
                    source_name=row["source_name"],
                    score=round(score * 100.0, 4),
                    snippet=row["chunk_text"][:400],
                    section_title=row.get("section_title", ""),
                )
            )
            if len(results) >= limit:
                break
        return results

    def count_chunks(self) -> int:
        if not self._has_table():
            return 0
        return int(self.db.open_table(self.TABLE_NAME).count_rows())
