#!/usr/bin/env python3
"""Safe backfill script to re-extract and normalize `published_at` across all items in paperflow.db.

Features:
- Creates an online WAL-safe SQLite backup before making any changes (unless --dry-run / --no-backup).
- Normalizes ALL valid `published_at` values to strict UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ`.
- Detects and repairs fake scrape-time dates (e.g. `web_index` / Physical Intelligence / `manual_blog`,
  or any blog whose `published_at` was stamped within 15 minutes of `created_at` by the old `datetime.now()` bug).
- Re-queries arXiv Atom API in batches for papers missing dates or sourced from HuggingFace (where HF
  daily feature time may have masked the true arXiv publication timestamp).
- Re-fetches blog HTML and runs multi-layer date extraction (`extract_html_publish_date`).
- Clears confirmed-fake dates to `""` when the fetched article genuinely has no publication date
  (NEVER substituting `datetime.now()`).
- Uses direct parameterized `UPDATE items SET published_at = ?, updated_at = ? WHERE id = ?`
  so clearing a fake date to `""` is never blocked by `upsert_item`'s ON CONFLICT guard.
- Prints a detailed diff summary and the resulting top-10 "最新 (Latest)" ordering.

Usage:
  python3 backfill_dates.py --db ./data/paperflow.db --dry-run
  python3 backfill_dates.py --db ./data/paperflow.db
  python3 backfill_dates.py --db ./data/paperflow.db --no-fetch
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Support both integrated (`paperflow.dates`) and standalone (`./dates.py`) execution
try:
    from paperflow.dates import (
        ISO_UTC_FMT,
        extract_html_publish_date,
        extract_text_publish_date,
        extract_url_publish_date,
        parse_and_normalize_date,
        parse_to_utc_datetime,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dates import (  # type: ignore[no-redef]
        ISO_UTC_FMT,
        extract_html_publish_date,
        extract_text_publish_date,
        extract_url_publish_date,
        parse_and_normalize_date,
        parse_to_utc_datetime,
    )

try:
    import httpx
except ImportError:
    httpx = None  # type: ignore[assignment]

logger = logging.getLogger("paperflow.backfill_dates")

ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
ARXIV_API_URL = "https://export.arxiv.org/api/query"
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Sources known to have been stamped with fake `datetime.now()` or empty `published_at`
ALWAYS_REEXTRACT_BLOG_SOURCES = {"physical_intelligence", "manual_blog"}
FAKE_PROXIMITY_SECONDS = 900  # 15 minutes between published_at and created_at


def _http_get_text(url: str, *, timeout: float = 20.0, params: dict[str, str] | None = None) -> str:
    if params:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode(params)}"
    if httpx is not None:
        with httpx.Client(timeout=timeout, headers=BROWSER_HEADERS, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.text
    req = urllib.request.Request(url, headers=BROWSER_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


def _normalize_arxiv_id(raw: str | None) -> str | None:
    if not raw:
        return None
    m = re.search(r"(\d{4}\.\d{4,5})(?:v\d+)?", raw.strip())
    return m.group(1) if m else None


def fetch_arxiv_publish_dates(
    arxiv_ids: list[str],
    *,
    batch_size: int = 25,
    timeout: float = 25.0,
    delay: float = 1.5,
) -> dict[str, str]:
    """Batch-fetch authoritative `atom:published` timestamps from arXiv API."""
    unique_ids = list(dict.fromkeys(aid for aid in arxiv_ids if aid))
    results: dict[str, str] = {}
    for start in range(0, len(unique_ids), batch_size):
        if start > 0 and delay > 0:
            time.sleep(delay)
        batch = unique_ids[start : start + batch_size]
        try:
            xml_text = _http_get_text(
                ARXIV_API_URL,
                timeout=timeout,
                params={"id_list": ",".join(batch), "max_results": str(len(batch))},
            )
            root = ET.fromstring(xml_text)
            for entry in root.findall("atom:entry", ATOM_NS):
                raw_id = (entry.findtext("atom:id", "", ATOM_NS) or "").strip()
                aid = _normalize_arxiv_id(raw_id)
                raw_pub = (entry.findtext("atom:published", "", ATOM_NS) or "").strip()
                if aid and raw_pub:
                    norm = parse_and_normalize_date(raw_pub)
                    if norm:
                        results[aid] = norm
        except Exception as exc:
            logger.warning("arXiv batch lookup failed for %d ids (%s...): %s", len(batch), batch[0], exc)
    return results


def is_suspected_fake_blog_date(
    source_type: str,
    source_name: str,
    published_at: str,
    created_at: str,
) -> bool:
    """Return True if a blog row's `published_at` is likely a fake scrape-time `datetime.now()`."""
    if source_name in ALWAYS_REEXTRACT_BLOG_SOURCES:
        return True
    if source_type != "blog":
        return False
    pub_dt = parse_to_utc_datetime(published_at)
    cre_dt = parse_to_utc_datetime(created_at)
    if pub_dt is None:
        return True
    if cre_dt is not None and abs((pub_dt - cre_dt).total_seconds()) <= FAKE_PROXIMITY_SECONDS:
        return True
    return False


def backup_sqlite_db(db_path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = db_path.with_name(f"{db_path.name}.bak.{stamp}")
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(backup_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup_path


def _update_local_meta_json(local_dir: str, new_published_at: str) -> None:
    if not local_dir:
        return
    meta_path = Path(local_dir) / "meta.json"
    if not meta_path.is_file():
        return
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("published_at") != new_published_at:
            data["published_at"] = new_published_at
            meta_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.debug("Skipped meta.json update at %s: %s", meta_path, exc)


def _try_local_parsed_md(parsed_text_path: str, local_dir: str) -> str:
    candidates: list[Path] = []
    if parsed_text_path:
        candidates.append(Path(parsed_text_path))
    if local_dir:
        candidates.append(Path(local_dir) / "parsed.md")
    for p in candidates:
        if p.is_file():
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
                found = extract_text_publish_date(text, max_chars=3500)
                if found:
                    return found
            except Exception:
                pass
    return ""


def backfill_database(
    db_path: Path,
    *,
    dry_run: bool = False,
    no_backup: bool = False,
    no_fetch: bool = False,
    refetch_all_blogs: bool = False,
    refetch_all_arxiv: bool = False,
    clear_unresolved_fake: bool = False,
    update_meta_json: bool = True,
    source_filter: str | None = None,
    timeout: float = 20.0,
    delay: float = 0.5,
) -> dict[str, Any]:
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")

    backup_path: Path | None = None
    if not dry_run and not no_backup:
        backup_path = backup_sqlite_db(db_path)
        logger.info("Created WAL-safe SQLite backup at %s", backup_path)

    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        if source_filter:
            rows = conn.execute(
                "SELECT * FROM items WHERE source_name = ? ORDER BY created_at DESC", (source_filter,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM items ORDER BY created_at DESC").fetchall()

        # Pass 1: Identify arXiv IDs needing authoritative lookup
        arxiv_lookup_ids: list[str] = []
        if not no_fetch:
            for row in rows:
                aid = _normalize_arxiv_id(row["arxiv_id"])
                if not aid:
                    continue
                is_paper = row["source_type"] == "paper" or row["source_name"] in ("arxiv", "huggingface")
                if not is_paper:
                    continue
                existing_norm = parse_and_normalize_date(row["published_at"])
                if refetch_all_arxiv or not existing_norm or row["source_name"] == "huggingface":
                    arxiv_lookup_ids.append(aid)

        arxiv_dates: dict[str, str] = {}
        if arxiv_lookup_ids:
            logger.info("Querying arXiv API for %d papers...", len(set(arxiv_lookup_ids)))
            arxiv_dates = fetch_arxiv_publish_dates(arxiv_lookup_ids, timeout=max(timeout, 25.0))

        # Pass 2: Compute new `published_at` for every row
        updates: list[tuple[str, str, str, str, str]] = []  # (id, source, title, old, new)
        stats = {
            "total": len(rows),
            "unchanged": 0,
            "normalized_only": 0,
            "reextracted": 0,
            "cleared_fake": 0,
            "fetch_failed": 0,
            "backup_path": str(backup_path) if backup_path else None,
        }
        warnings: list[str] = []
        last_host_fetch: dict[str, float] = {}

        for row in rows:
            item_id = str(row["id"])
            source_type = str(row["source_type"])
            source_name = str(row["source_name"])
            title = str(row["title"])
            old_pub = str(row["published_at"] or "")
            created_at = str(row["created_at"] or "")
            canonical_url = str(row["canonical_url"] or "")
            arxiv_id = _normalize_arxiv_id(row["arxiv_id"])
            parsed_text_path = str(row["parsed_text_path"] or "")
            local_dir = str(row["local_dir"] or "")

            existing_norm = parse_and_normalize_date(old_pub)
            new_pub = existing_norm
            reextracted = False
            cleared = False

            is_paper = source_type == "paper" or source_name in ("arxiv", "huggingface")
            if is_paper and arxiv_id and arxiv_id in arxiv_dates:
                candidate = arxiv_dates[arxiv_id]
                if candidate != existing_norm:
                    reextracted = True
                new_pub = candidate
            elif not is_paper:
                suspected_fake = is_suspected_fake_blog_date(source_type, source_name, old_pub, created_at)
                needs_extract = suspected_fake or not existing_norm or refetch_all_blogs

                if needs_extract:
                    extracted = ""
                    fetch_succeeded = False

                    if not no_fetch and canonical_url.startswith(("http://", "https://")):
                        host = urllib.parse.urlparse(canonical_url).netloc.lower()
                        prev_ts = last_host_fetch.get(host, 0.0)
                        wait = delay - (time.monotonic() - prev_ts)
                        if wait > 0:
                            time.sleep(wait)
                        try:
                            html = _http_get_text(canonical_url, timeout=timeout)
                            last_host_fetch[host] = time.monotonic()
                            fetch_succeeded = True
                            extracted = extract_html_publish_date(html, url=canonical_url)
                        except Exception as exc:
                            last_host_fetch[host] = time.monotonic()
                            stats["fetch_failed"] += 1
                            warnings.append(f"[{source_name}] {item_id} fetch failed ({canonical_url}): {exc}")

                    if not extracted:
                        extracted = _try_local_parsed_md(parsed_text_path, local_dir)
                    if not extracted and canonical_url:
                        extracted = extract_url_publish_date(canonical_url)

                    if extracted:
                        if extracted != existing_norm:
                            reextracted = True
                        new_pub = extracted
                    elif suspected_fake:
                        if fetch_succeeded or clear_unresolved_fake:
                            new_pub = ""
                            cleared = bool(old_pub != "")
                        else:
                            new_pub = existing_norm
                    else:
                        new_pub = existing_norm

            if new_pub == old_pub:
                stats["unchanged"] += 1
                continue

            if cleared:
                stats["cleared_fake"] += 1
            elif reextracted:
                stats["reextracted"] += 1
            else:
                stats["normalized_only"] += 1

            updates.append((item_id, source_name, title, old_pub, new_pub))

        # Pass 3: Apply SQLite updates cleanly in a single transaction
        now_iso = datetime.now(timezone.utc).strftime(ISO_UTC_FMT)
        if not dry_run and updates:
            with conn:
                for item_id, _src, _title, _old, new_pub in updates:
                    conn.execute(
                        "UPDATE items SET published_at = ?, updated_at = ? WHERE id = ?",
                        (new_pub, now_iso, item_id),
                    )
            if update_meta_json:
                dir_map = {str(r["id"]): str(r["local_dir"] or "") for r in rows}
                for item_id, _src, _title, _old, new_pub in updates:
                    _update_local_meta_json(dir_map.get(item_id, ""), new_pub)

        # Fetch top 10 under the new strict "最新 (Latest)" ordering (simulated if dry_run)
        if dry_run:
            override = {u[0]: u[4] for u in updates}
            sim_rows = [
                {
                    "id": str(r["id"]),
                    "source_name": str(r["source_name"]),
                    "published_at": override.get(str(r["id"]), str(r["published_at"] or "")),
                    "created_at": str(r["created_at"] or ""),
                    "title": str(r["title"]),
                }
                for r in rows
            ]
            non_empty = sorted(
                [x for x in sim_rows if x["published_at"]],
                key=lambda x: (x["published_at"], x["created_at"]),
                reverse=True,
            )
            empty = sorted(
                [x for x in sim_rows if not x["published_at"]],
                key=lambda x: x["created_at"],
                reverse=True,
            )
            top10 = (non_empty + empty)[:10]
        else:
            top_rows = conn.execute(
                """
                SELECT id, source_name, published_at, created_at, title
                FROM items
                ORDER BY CASE WHEN published_at = '' THEN 1 ELSE 0 END, published_at DESC, created_at DESC
                LIMIT 10
                """
            ).fetchall()
            top10 = [dict(r) for r in top_rows]

        return {
            "dry_run": dry_run,
            "stats": stats,
            "changes": [
                {"id": i, "source_name": s, "title": t, "old": o, "new": n}
                for i, s, t, o, n in updates
            ],
            "warnings": warnings,
            "top10_latest": top10,
        }
    finally:
        conn.close()


def _discover_default_db() -> Path:
    try:
        from paperflow.config import load_settings

        return load_settings().sqlite_path
    except Exception:
        return Path("./data/paperflow.db")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill and normalize `published_at` timestamps in PaperFlow's paperflow.db."
    )
    parser.add_argument("--db", type=Path, default=None, help="Path to paperflow.db (default: auto-detect)")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without modifying the database")
    parser.add_argument("--no-backup", action="store_true", help="Skip creating a .bak snapshot before writing")
    parser.add_argument("--no-fetch", action="store_true", help="Offline mode: normalize/parse local data only")
    parser.add_argument("--refetch-all-blogs", action="store_true", help="Re-fetch HTML for ALL blog items")
    parser.add_argument("--refetch-all-arxiv", action="store_true", help="Re-verify ALL arXiv items via API")
    parser.add_argument(
        "--clear-unresolved-fake",
        action="store_true",
        help="Clear suspected fake blog dates to '' even if HTTP fetch fails",
    )
    parser.add_argument("--no-meta-json", action="store_true", help="Do not update archived meta.json files")
    parser.add_argument("--source", type=str, default=None, help="Restrict backfill to a single source_name")
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP request timeout in seconds")
    parser.add_argument("--delay", type=float, default=0.5, help="Per-host HTTP pacing delay in seconds")
    parser.add_argument("--json", action="store_true", help="Print full result as JSON")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    db_path = args.db or _discover_default_db()

    result = backfill_database(
        db_path,
        dry_run=args.dry_run,
        no_backup=args.no_backup,
        no_fetch=args.no_fetch,
        refetch_all_blogs=args.refetch_all_blogs,
        refetch_all_arxiv=args.refetch_all_arxiv,
        clear_unresolved_fake=args.clear_unresolved_fake,
        update_meta_json=not args.no_meta_json,
        source_filter=args.source,
        timeout=args.timeout,
        delay=args.delay,
    )

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    mode = "DRY-RUN" if args.dry_run else "APPLIED"
    st = result["stats"]
    print(f"\n=== PaperFlow published_at Backfill ({mode}) ===")
    print(f"DB: {db_path}")
    if st["backup_path"]:
        print(f"Backup: {st['backup_path']}")
    print(
        f"Total: {st['total']} | Unchanged: {st['unchanged']} | "
        f"Normalized: {st['normalized_only']} | Re-extracted: {st['reextracted']} | "
        f"Cleared fake: {st['cleared_fake']} | Fetch errors: {st['fetch_failed']}"
    )

    if result["changes"]:
        print(f"\nChanges ({len(result['changes'])}):")
        for ch in result["changes"]:
            print(f"  [{ch['source_name']}] {ch['id']}: {ch['old']!r} -> {ch['new']!r} | {ch['title'][:60]}")

    if result["warnings"]:
        print(f"\nWarnings ({len(result['warnings'])}):")
        for w in result["warnings"]:
            print(f"  ! {w}")

    print("\nTop 10 under new '最新 (Latest)' ordering:")
    for idx, row in enumerate(result["top10_latest"], 1):
        pub_disp = row["published_at"] or "<empty>"
        print(f"  {idx:2d}. {pub_disp:20s} [{row['source_name']:21s}] {row['title'][:65]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
