from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from paperflow.dates import parse_and_normalize_date
from paperflow.models import DailyDigest, ResearchItem, utc_now_iso

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    source_name TEXT NOT NULL,
    title TEXT NOT NULL,
    authors_json TEXT NOT NULL DEFAULT '[]',
    abstract TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    canonical_url TEXT NOT NULL,
    arxiv_id TEXT,
    pdf_url TEXT,
    related_pdf_url TEXT,
    github_urls_json TEXT NOT NULL DEFAULT '[]',
    categories_json TEXT NOT NULL DEFAULT '[]',
    upvotes INTEGER NOT NULL DEFAULT 0,

    relevance_score REAL NOT NULL DEFAULT 0.0,
    recommendation TEXT NOT NULL DEFAULT 'skim',
    tldr_zh TEXT NOT NULL DEFAULT '',
    why_it_matters TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',

    tier2_status TEXT NOT NULL DEFAULT 'none',
    deep_summary_md TEXT NOT NULL DEFAULT '',
    parsed_text_path TEXT NOT NULL DEFAULT '',
    local_dir TEXT NOT NULL DEFAULT '',
    drive_synced_at TEXT NOT NULL DEFAULT '',

    diagram_svg TEXT NOT NULL DEFAULT '',
    diagram_style TEXT NOT NULL DEFAULT 'paper-figure',
    diagram_status TEXT NOT NULL DEFAULT 'none',
    diagram_updated_at TEXT NOT NULL DEFAULT '',

    read_status TEXT NOT NULL DEFAULT 'unread',
    user_rating INTEGER,
    quick_notes TEXT NOT NULL DEFAULT '',
    notion_page_id TEXT NOT NULL DEFAULT '',
    notion_url TEXT NOT NULL DEFAULT '',
    obsidian_rel_path TEXT NOT NULL DEFAULT '',

    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_items_published ON items(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_score ON items(relevance_score DESC);
CREATE INDEX IF NOT EXISTS idx_items_source ON items(source_name);
CREATE INDEX IF NOT EXISTS idx_items_status ON items(read_status);
CREATE INDEX IF NOT EXISTS idx_items_arxiv ON items(arxiv_id);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
    id UNINDEXED,
    title,
    abstract,
    tldr_zh,
    tags_text,
    deep_summary_md,
    quick_notes,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS digests (
    date TEXT PRIMARY KEY,
    summary_md TEXT NOT NULL DEFAULT '',
    item_ids_json TEXT NOT NULL DEFAULT '[]',
    stats_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class SQLiteRepository:
    """Local SQLite (WAL + FTS5) primary store for PaperFlow."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(items)").fetchall()
            }
            migrations = {
                "score_breakdown_json": "TEXT NOT NULL DEFAULT '{}'",
                "diagram_svg": "TEXT NOT NULL DEFAULT ''",
                "diagram_style": "TEXT NOT NULL DEFAULT 'paper-figure'",
                "diagram_status": "TEXT NOT NULL DEFAULT 'none'",
                "diagram_updated_at": "TEXT NOT NULL DEFAULT ''",
            }
            for col, col_def in migrations.items():
                if col not in existing_cols:
                    conn.execute(f"ALTER TABLE items ADD COLUMN {col} {col_def}")

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> ResearchItem:
        keys = set(row.keys())
        return ResearchItem(
            id=row["id"],
            source_type=row["source_type"],
            source_name=row["source_name"],
            title=row["title"],
            authors=json.loads(row["authors_json"] or "[]"),
            abstract=row["abstract"],
            published_at=row["published_at"],
            canonical_url=row["canonical_url"],
            arxiv_id=row["arxiv_id"],
            pdf_url=row["pdf_url"],
            related_pdf_url=row["related_pdf_url"],
            github_urls=json.loads(row["github_urls_json"] or "[]"),
            categories=json.loads(row["categories_json"] or "[]"),
            upvotes=row["upvotes"],
            relevance_score=row["relevance_score"],
            recommendation=row["recommendation"],
            tldr_zh=row["tldr_zh"],
            why_it_matters=row["why_it_matters"],
            tags=json.loads(row["tags_json"] or "[]"),
            score_breakdown=json.loads(row["score_breakdown_json"] or "{}") if "score_breakdown_json" in keys else {},
            tier2_status=row["tier2_status"],
            deep_summary_md=row["deep_summary_md"],
            parsed_text_path=row["parsed_text_path"],
            local_dir=row["local_dir"],
            drive_synced_at=row["drive_synced_at"],
            diagram_svg=row["diagram_svg"] if "diagram_svg" in keys else "",
            diagram_style=row["diagram_style"] if "diagram_style" in keys else "paper-figure",
            diagram_status=row["diagram_status"] if "diagram_status" in keys else "none",
            diagram_updated_at=row["diagram_updated_at"] if "diagram_updated_at" in keys else "",
            read_status=row["read_status"],
            user_rating=row["user_rating"],
            quick_notes=row["quick_notes"],
            notion_page_id=row["notion_page_id"],
            notion_url=row["notion_url"],
            obsidian_rel_path=row["obsidian_rel_path"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _sync_fts(self, conn: sqlite3.Connection, item: ResearchItem) -> None:
        conn.execute("DELETE FROM items_fts WHERE id = ?", (item.id,))
        conn.execute(
            """
            INSERT INTO items_fts (id, title, abstract, tldr_zh, tags_text, deep_summary_md, quick_notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.id,
                item.title,
                item.abstract,
                item.tldr_zh,
                " ".join(item.tags + item.categories),
                item.deep_summary_md,
                item.quick_notes,
            ),
        )

    def upsert_item(self, item: ResearchItem) -> ResearchItem:
        item.published_at = parse_and_normalize_date(item.published_at)
        item.updated_at = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO items (
                    id, source_type, source_name, title, authors_json, abstract,
                    published_at, canonical_url, arxiv_id, pdf_url, related_pdf_url,
                    github_urls_json, categories_json, upvotes,
                    relevance_score, recommendation, tldr_zh, why_it_matters, tags_json, score_breakdown_json,
                    tier2_status, deep_summary_md, parsed_text_path, local_dir, drive_synced_at,
                    diagram_svg, diagram_style, diagram_status, diagram_updated_at,
                    read_status, user_rating, quick_notes, notion_page_id, notion_url, obsidian_rel_path,
                    created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?,
                    ?, ?
                )
                ON CONFLICT(id) DO UPDATE SET
                    source_type=excluded.source_type,
                    source_name=excluded.source_name,
                    title=excluded.title,
                    authors_json=excluded.authors_json,
                    abstract=CASE WHEN excluded.abstract != '' THEN excluded.abstract ELSE items.abstract END,
                    published_at=CASE WHEN excluded.published_at != '' THEN excluded.published_at ELSE items.published_at END,
                    canonical_url=excluded.canonical_url,
                    arxiv_id=COALESCE(excluded.arxiv_id, items.arxiv_id),
                    pdf_url=COALESCE(excluded.pdf_url, items.pdf_url),
                    related_pdf_url=COALESCE(excluded.related_pdf_url, items.related_pdf_url),
                    github_urls_json=excluded.github_urls_json,
                    categories_json=excluded.categories_json,
                    upvotes=MAX(items.upvotes, excluded.upvotes),
                    relevance_score=CASE WHEN excluded.relevance_score > 0 THEN excluded.relevance_score ELSE items.relevance_score END,
                    recommendation=excluded.recommendation,
                    tldr_zh=CASE WHEN excluded.tldr_zh != '' THEN excluded.tldr_zh ELSE items.tldr_zh END,
                    why_it_matters=CASE WHEN excluded.why_it_matters != '' THEN excluded.why_it_matters ELSE items.why_it_matters END,
                    tags_json=excluded.tags_json,
                    score_breakdown_json=CASE WHEN excluded.score_breakdown_json != '{}' THEN excluded.score_breakdown_json ELSE items.score_breakdown_json END,
                    tier2_status=excluded.tier2_status,
                    deep_summary_md=CASE WHEN excluded.deep_summary_md != '' THEN excluded.deep_summary_md ELSE items.deep_summary_md END,
                    parsed_text_path=CASE WHEN excluded.parsed_text_path != '' THEN excluded.parsed_text_path ELSE items.parsed_text_path END,
                    local_dir=CASE WHEN excluded.local_dir != '' THEN excluded.local_dir ELSE items.local_dir END,
                    drive_synced_at=CASE WHEN excluded.drive_synced_at != '' THEN excluded.drive_synced_at ELSE items.drive_synced_at END,
                    diagram_svg=CASE WHEN excluded.diagram_svg != '' THEN excluded.diagram_svg ELSE items.diagram_svg END,
                    diagram_style=excluded.diagram_style,
                    diagram_status=CASE WHEN excluded.diagram_status != 'none' THEN excluded.diagram_status ELSE items.diagram_status END,
                    diagram_updated_at=CASE WHEN excluded.diagram_updated_at != '' THEN excluded.diagram_updated_at ELSE items.diagram_updated_at END,
                    read_status=excluded.read_status,
                    user_rating=COALESCE(excluded.user_rating, items.user_rating),
                    quick_notes=excluded.quick_notes,
                    notion_page_id=CASE WHEN excluded.notion_page_id != '' THEN excluded.notion_page_id ELSE items.notion_page_id END,
                    notion_url=CASE WHEN excluded.notion_url != '' THEN excluded.notion_url ELSE items.notion_url END,
                    obsidian_rel_path=CASE WHEN excluded.obsidian_rel_path != '' THEN excluded.obsidian_rel_path ELSE items.obsidian_rel_path END,
                    updated_at=excluded.updated_at
                """,
                (
                    item.id,
                    item.source_type,
                    item.source_name,
                    item.title,
                    json.dumps(item.authors, ensure_ascii=False),
                    item.abstract,
                    item.published_at,
                    item.canonical_url,
                    item.arxiv_id,
                    item.pdf_url,
                    item.related_pdf_url,
                    json.dumps(item.github_urls, ensure_ascii=False),
                    json.dumps(item.categories, ensure_ascii=False),
                    item.upvotes,
                    item.relevance_score,
                    item.recommendation,
                    item.tldr_zh,
                    item.why_it_matters,
                    json.dumps(item.tags, ensure_ascii=False),
                    json.dumps(item.score_breakdown, ensure_ascii=False),
                    item.tier2_status,
                    item.deep_summary_md,
                    item.parsed_text_path,
                    item.local_dir,
                    item.drive_synced_at,
                    item.diagram_svg,
                    item.diagram_style,
                    item.diagram_status,
                    item.diagram_updated_at,
                    item.read_status,
                    item.user_rating,
                    item.quick_notes,
                    item.notion_page_id,
                    item.notion_url,
                    item.obsidian_rel_path,
                    item.created_at,
                    item.updated_at,
                ),
            )
            self._sync_fts(conn, item)
        return item

    def get_item(self, item_id: str) -> ResearchItem | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def get_by_arxiv_id(self, arxiv_id: str) -> ResearchItem | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM items WHERE arxiv_id = ?", (arxiv_id,)).fetchone()
            return self._row_to_item(row) if row else None

    def exists(self, item_id: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone()
            return row is not None

    ELSE_SOURCE_NAMES = (
        "manual_blog",
        "weekly_robotics",
        "interconnects_ai",
        "import_ai",
        "ahead_of_ai",
        "the_batch",
        "bens_bites",
    )

    @classmethod
    def _classify_source_group(cls, source_name: str, source_type: str) -> str:
        if source_name == "arxiv":
            return "arxiv"
        if source_name == "huggingface":
            return "huggingface"
        if source_name.startswith("x_") or source_type == "social":
            return "x"
        if source_name.startswith("gh_"):
            return "github"
        if source_name in cls.ELSE_SOURCE_NAMES:
            return "else"
        if source_type in ("blog", "tech_report"):
            return "blog"
        return "else"

    def list_items(
        self,
        *,
        source_name: str | None = None,
        source_type: str | None = None,
        source_group: str | None = None,
        read_status: str | None = None,
        recommendation: str | None = None,
        tag: str | None = None,
        min_score: float | None = None,
        sort_by: str = "published",
        limit: int = 50,
        offset: int = 0,
    ) -> list[ResearchItem]:
        clauses: list[str] = []
        params: list[object] = []

        if source_name:
            clauses.append("source_name = ?")
            params.append(source_name)
        if source_type:
            clauses.append("source_type = ?")
            params.append(source_type)
        if source_group:
            else_ph = ", ".join("?" for _ in self.ELSE_SOURCE_NAMES)
            if source_group == "arxiv":
                clauses.append("source_name = 'arxiv'")
            elif source_group == "huggingface":
                clauses.append("source_name = 'huggingface'")
            elif source_group == "x":
                clauses.append("(source_type = 'social' OR source_name LIKE 'x_%')")
            elif source_group == "github":
                clauses.append("source_name LIKE 'gh_%'")
            elif source_group in ("blog", "blogs"):
                clauses.append(
                    f"(source_type IN ('blog', 'tech_report') "
                    f"AND source_name NOT IN ('arxiv', 'huggingface', {else_ph}) "
                    f"AND source_name NOT LIKE 'gh_%' "
                    f"AND source_name NOT LIKE 'x_%')"
                )
                params.extend(self.ELSE_SOURCE_NAMES)
            elif source_group == "else":
                clauses.append(
                    f"(source_name IN ({else_ph}) "
                    f"OR (source_type NOT IN ('blog', 'tech_report', 'social') "
                    f"AND source_name NOT IN ('arxiv', 'huggingface') "
                    f"AND source_name NOT LIKE 'gh_%' "
                    f"AND source_name NOT LIKE 'x_%'))"
                )
                params.extend(self.ELSE_SOURCE_NAMES)
            elif source_group == "papers":
                clauses.append("(source_type = 'paper' OR source_name IN ('arxiv', 'huggingface'))")
        if read_status:
            clauses.append("read_status = ?")
            params.append(read_status)
        if recommendation:
            clauses.append("recommendation = ?")
            params.append(recommendation)
        if min_score is not None:
            clauses.append("relevance_score >= ?")
            params.append(min_score)
        if tag:
            clauses.append("(tags_json LIKE ? OR categories_json LIKE ?)")
            like_val = f'%"{tag}"%'
            params.extend([like_val, like_val])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        published_order = (
            "CASE WHEN published_at = '' THEN 1 ELSE 0 END, "
            "published_at DESC, created_at DESC"
        )
        order = {
            "score": f"relevance_score DESC, {published_order}",
            "upvotes": f"upvotes DESC, relevance_score DESC, {published_order}",
            "updated": "updated_at DESC",
            "published": published_order,
        }.get(sort_by, published_order)

        sql = f"SELECT * FROM items {where} ORDER BY {order} LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_item(r) for r in rows]

    def fts_search(self, query: str, limit: int = 20) -> list[tuple[ResearchItem, float]]:
        cleaned = " ".join(
            f'"{tok}"' for tok in query.replace('"', " ").split() if tok.strip()
        )
        if not cleaned:
            return []
        with self.connect() as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT items.*, bm25(items_fts) AS rank_score
                    FROM items_fts
                    JOIN items ON items.id = items_fts.id
                    WHERE items_fts MATCH ?
                    ORDER BY rank_score ASC
                    LIMIT ?
                    """,
                    (cleaned, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                like_q = f"%{query}%"
                rows = conn.execute(
                    """
                    SELECT *, 0.0 AS rank_score FROM items
                    WHERE title LIKE ? OR abstract LIKE ? OR tldr_zh LIKE ? OR deep_summary_md LIKE ?
                    ORDER BY relevance_score DESC
                    LIMIT ?
                    """,
                    (like_q, like_q, like_q, like_q, limit),
                ).fetchall()
            return [(self._row_to_item(r), float(-r["rank_score"])) for r in rows]

    def update_fields(self, item_id: str, **fields: object) -> ResearchItem | None:
        item = self.get_item(item_id)
        if not item:
            return None
        updated = item.model_copy(update=fields)
        return self.upsert_item(updated)

    def get_meta(self, key: str, default: str = "") -> str:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta_kv WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO meta_kv (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value=excluded.value,
                    updated_at=excluded.updated_at
                """,
                (key, str(value), now),
            )

    def delete_items(self, item_ids: list[str]) -> int:
        """Delete items from items, items_fts, deep_read_queue (if present), and digest references."""
        unique_ids = list(dict.fromkeys(str(i).strip() for i in item_ids if str(i).strip()))
        if not unique_ids:
            return 0
        id_set = set(unique_ids)
        deleted_count = 0

        with self.connect() as conn:
            existing_tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            has_queue = "deep_read_queue" in existing_tables

            for iid in unique_ids:
                cur = conn.execute("DELETE FROM items WHERE id = ?", (iid,))
                deleted_count += int(cur.rowcount or 0)
                conn.execute("DELETE FROM items_fts WHERE id = ?", (iid,))
                if has_queue:
                    conn.execute("DELETE FROM deep_read_queue WHERE item_id = ?", (iid,))

            digest_rows = conn.execute("SELECT date, item_ids_json FROM digests").fetchall()
            for drow in digest_rows:
                raw_ids = json.loads(drow["item_ids_json"] or "[]")
                cleaned_ids = [x for x in raw_ids if x not in id_set]
                if len(cleaned_ids) != len(raw_ids):
                    conn.execute(
                        "UPDATE digests SET item_ids_json = ? WHERE date = ?",
                        (json.dumps(cleaned_ids, ensure_ascii=False), drow["date"]),
                    )

        return deleted_count

    def save_digest(self, digest: DailyDigest) -> DailyDigest:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO digests (date, summary_md, item_ids_json, stats_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    summary_md=excluded.summary_md,
                    item_ids_json=excluded.item_ids_json,
                    stats_json=excluded.stats_json
                """,
                (
                    digest.date,
                    digest.summary_md,
                    json.dumps(digest.item_ids, ensure_ascii=False),
                    json.dumps(digest.stats, ensure_ascii=False),
                    digest.created_at,
                ),
            )
        return digest

    def get_digest(self, date_str: str) -> DailyDigest | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM digests WHERE date = ?", (date_str,)).fetchone()
            if not row:
                return None
            return DailyDigest(
                date=row["date"],
                summary_md=row["summary_md"],
                item_ids=json.loads(row["item_ids_json"] or "[]"),
                stats=json.loads(row["stats_json"] or "{}"),
                created_at=row["created_at"],
            )

    def list_digests(self, limit: int = 30) -> list[DailyDigest]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM digests ORDER BY date DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                DailyDigest(
                    date=r["date"],
                    summary_md=r["summary_md"],
                    item_ids=json.loads(r["item_ids_json"] or "[]"),
                    stats=json.loads(r["stats_json"] or "{}"),
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def stats(self) -> dict:
        with self.connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            deep_done = conn.execute(
                "SELECT COUNT(*) FROM items WHERE tier2_status = 'done'"
            ).fetchone()[0]
            diagrams_done = conn.execute(
                "SELECT COUNT(*) FROM items WHERE diagram_status = 'done' AND diagram_svg != ''"
            ).fetchone()[0]
            unread = conn.execute(
                "SELECT COUNT(*) FROM items WHERE read_status = 'unread'"
            ).fetchone()[0]
            starred = conn.execute(
                "SELECT COUNT(*) FROM items WHERE read_status = 'starred'"
            ).fetchone()[0]
            unscored = conn.execute(
                "SELECT COUNT(*) FROM items WHERE tldr_zh LIKE '[待配置%' OR score_breakdown_json IN ('', '{}')"
            ).fetchone()[0]
            src_rows = conn.execute(
                """
                SELECT
                    source_name,
                    MAX(source_type) AS source_type,
                    COUNT(*) AS cnt,
                    SUM(CASE WHEN read_status = 'unread' THEN 1 ELSE 0 END) AS unread_cnt,
                    AVG(relevance_score) AS avg_score,
                    MAX(published_at) AS latest_published_at
                FROM items
                GROUP BY source_name
                ORDER BY
                    CASE WHEN MAX(published_at) = '' THEN 1 ELSE 0 END,
                    MAX(published_at) DESC,
                    AVG(relevance_score) DESC,
                    COUNT(*) DESC
                """
            ).fetchall()
            by_source = {r["source_name"]: r["cnt"] for r in src_rows}
            source_details = [
                {
                    "name": r["source_name"],
                    "source_type": r["source_type"] or "blog",
                    "group": self._classify_source_group(r["source_name"], r["source_type"] or "blog"),
                    "count": int(r["cnt"]),
                    "unread": int(r["unread_cnt"] or 0),
                    "avg_score": round(float(r["avg_score"] or 0.0), 1),
                    "latest_published_at": str(r["latest_published_at"] or ""),
                }
                for r in src_rows
            ]
            return {
                "total_items": total,
                "deep_summarized": deep_done,
                "diagrams_generated": diagrams_done,
                "unread": unread,
                "starred": starred,
                "unscored": unscored,
                "by_source": by_source,
                "source_details": source_details,
            }

    def backup_to(self, dest_path: Path) -> Path:
        """Online safe backup using SQLite backup API (safe under WAL)."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(self.db_path)
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return dest_path
