from __future__ import annotations

import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from bs4 import BeautifulSoup

from paperflow import backfill_dates  # noqa: E402
from paperflow.dates import (  # noqa: E402
    extract_card_publish_date,
    extract_html_publish_date,
    extract_text_publish_date,
    extract_url_publish_date,
    normalize_rss_entry_date,
    parse_and_normalize_date,
)


class TestParseAndNormalizeDate(unittest.TestCase):
    def test_empty_and_invalid_never_return_now(self) -> None:
        bad_inputs = [
            None,
            "",
            "   ",
            "unknown",
            "N/A",
            "3 days ago",
            "2025",  # bare year must be rejected
            "2025-02-30",  # invalid calendar date
            "2025-13-01",
            "1850-01-01",  # below MIN_VALID_YEAR
            "9999-12-31",
            True,
            False,
        ]
        for raw in bad_inputs:
            with self.subTest(raw=raw):
                self.assertEqual(parse_and_normalize_date(raw), "")

    def test_iso_variants_unify_to_strict_utc_z(self) -> None:
        cases = [
            ("2025-11-17T18:00:00Z", "2025-11-17T18:00:00Z"),
            ("2025-11-17T18:00:00.000Z", "2025-11-17T18:00:00Z"),
            ("2025-11-17T18:00:00.123456789Z", "2025-11-17T18:00:00Z"),
            ("2025-11-17T18:00:00+00:00", "2025-11-17T18:00:00Z"),
            ("2025-11-17T10:00:00-08:00", "2025-11-17T18:00:00Z"),
            ("2025-11-18T02:00:00+0800", "2025-11-17T18:00:00Z"),
            ("2025-11-17 18:00:00", "2025-11-17T18:00:00Z"),
            ("2025-11-17T18:00Z", "2025-11-17T18:00:00Z"),
            ("2025-11-17", "2025-11-17T00:00:00Z"),
            ("2025/11/17", "2025-11-17T00:00:00Z"),
            ("2025.11.7", "2025-11-07T00:00:00Z"),
            ("20251117", "2025-11-17T00:00:00Z"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(parse_and_normalize_date(raw), expected)

    def test_rfc2822_and_timezone_abbreviations(self) -> None:
        cases = [
            ("Thu, 31 Oct 2024 14:30:00 GMT", "2024-10-31T14:30:00Z"),
            ("Thu, 31 Oct 2024 14:30:00 +0000", "2024-10-31T14:30:00Z"),
            ("Thu, 31 Oct 2024 14:30:00 -0000", "2024-10-31T14:30:00Z"),
            ("Tue, 24 Feb 2026 09:00:00 -0800", "2026-02-24T17:00:00Z"),
            ("Tue, 24 Feb 2026 09:00:00 PST", "2026-02-24T17:00:00Z"),
            ("Tue, 22 Apr 2025 10:00:00 PDT", "2025-04-22T17:00:00Z"),
            ("Mon, 17 Nov 2025 18:00:00 EST", "2025-11-17T23:00:00Z"),
            ("31 Oct 2024 12:00:00 UTC", "2024-10-31T12:00:00Z"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(parse_and_normalize_date(raw), expected)

    def test_physical_intelligence_and_english_cjk_formats(self) -> None:
        cases = [
            ("October 31, 2024", "2024-10-31T00:00:00Z"),
            ("Oct 31,2024", "2024-10-31T00:00:00Z"),
            ("April 22, 2025", "2025-04-22T00:00:00Z"),
            ("November 17, 2025", "2025-11-17T00:00:00Z"),
            ("February 24, 2026", "2026-02-24T00:00:00Z"),
            ("Apr 22, 2025", "2025-04-22T00:00:00Z"),
            ("Apr. 22nd, 2025", "2025-04-22T00:00:00Z"),
            ("Sept. 5, 2025", "2025-09-05T00:00:00Z"),
            ("OCTOBER 31, 2024", "2024-10-31T00:00:00Z"),
            ("31 October 2024", "2024-10-31T00:00:00Z"),
            ("24 Feb. 2026", "2026-02-24T00:00:00Z"),
            ("Published: October 31, 2024", "2024-10-31T00:00:00Z"),
            ("Posted on Apr 22, 2025 at 2:30 PM PDT", "2025-04-22T21:30:00Z"),
            ("2025年11月17日", "2025-11-17T00:00:00Z"),
            ("发布于 2025年1月5日 08:30", "2025-01-05T08:30:00Z"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(parse_and_normalize_date(raw), expected)

    def test_python_native_types_and_epochs(self) -> None:
        dt_plus8 = datetime(2025, 11, 18, 2, 0, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(parse_and_normalize_date(dt_plus8), "2025-11-17T18:00:00Z")

        st = time.strptime("2024-10-31 12:00:00", "%Y-%m-%d %H:%M:%S")
        self.assertEqual(parse_and_normalize_date(st), "2024-10-31T12:00:00Z")

        # 2024-10-31T00:00:00Z == 1730332800
        self.assertEqual(parse_and_normalize_date(1730332800), "2024-10-31T00:00:00Z")
        self.assertEqual(parse_and_normalize_date(1730332800000), "2024-10-31T00:00:00Z")
        self.assertEqual(parse_and_normalize_date("1730332800"), "2024-10-31T00:00:00Z")

    def test_rss_entry_helper(self) -> None:
        entry = {
            "published": "Thu, 31 Oct 2024 14:30:00 -0700",
            "updated": "Fri, 01 Nov 2024 10:00:00 GMT",
        }
        self.assertEqual(normalize_rss_entry_date(entry), "2024-10-31T21:30:00Z")

        # Falls back to published_parsed struct_time when raw string is weird
        entry2 = {
            "published": "unparseable-weird-date",
            "published_parsed": time.strptime("2025-04-22 09:00:00", "%Y-%m-%d %H:%M:%S"),
        }
        self.assertEqual(normalize_rss_entry_date(entry2), "2025-04-22T09:00:00Z")

        # Missing dates return "" (never datetime.now())
        self.assertEqual(normalize_rss_entry_date({}), "")


class TestExtractHtmlPublishDate(unittest.TestCase):
    def test_layer1_jsonld_graph_prioritizes_article_published_over_modified(self) -> None:
        html = """
        <html><head>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@graph": [
            {"@type": "WebSite", "name": "Blog", "dateModified": "2026-11-26T00:00:00Z"},
            {
              "@type": "BlogPosting",
              "headline": "Test Post",
              "datePublished": "2025-04-22T15:00:00-07:00",
              "dateModified": "2026-11-20T00:00:00Z"
            }
          ]
        }
        </script>
        </head><body><time datetime="2026-11-20">Nov 20, 2026</time></body></html>
        """
        self.assertEqual(extract_html_publish_date(html), "2025-04-22T22:00:00Z")

    def test_layer1_malformed_jsonld_regex_fallback(self) -> None:
        html = """
        <html><head>
        <script type="application/ld+json">
        { "@type": "Article", "headline": "Broken\nJSON", "datePublished": "2025-11-17T08:00:00Z", }
        </script>
        </head><body></body></html>
        """
        self.assertEqual(extract_html_publish_date(html), "2025-11-17T08:00:00Z")

    def test_layer2_meta_tags_priority(self) -> None:
        html = """
        <html><head>
          <meta name="date" content="2026-01-01" />
          <meta property="article:published_time" content="2025-11-17T10:30:00+08:00" />
          <meta property="article:modified_time" content="2026-11-26T00:00:00Z" />
        </head><body></body></html>
        """
        self.assertEqual(extract_html_publish_date(html), "2025-11-17T02:30:00Z")

        html_dc = """
        <html><head>
          <meta name="DC.date.issued" content="2024-10-31" />
        </head><body></body></html>
        """
        self.assertEqual(extract_html_publish_date(html_dc), "2024-10-31T00:00:00Z")

        html_sailthru = """
        <html><head>
          <meta name="sailthru.date" content="2026-02-24 09:00:00" />
        </head><body></body></html>
        """
        self.assertEqual(extract_html_publish_date(html_sailthru), "2026-02-24T09:00:00Z")

    def test_layer3_time_elements_skip_footer_and_updated(self) -> None:
        html = """
        <html><body>
          <nav><time datetime="2026-11-26">Today</time></nav>
          <article>
            <header>
              <h1>My Post</h1>
              <time class="updated" datetime="2026-10-01">Oct 1, 2026</time>
              <time class="entry-date published" datetime="2025-04-22T00:00:00Z">April 22, 2025</time>
            </header>
            <p>Content here.</p>
          </article>
          <footer><time datetime="2026-11-25">Footer</time></footer>
        </body></html>
        """
        self.assertEqual(extract_html_publish_date(html), "2025-04-22T00:00:00Z")

        # WordPress single-tag "published updated" should still be recognized as published
        wp_html = """
        <html><body><article>
          <time class="entry-date published updated" datetime="2025-04-22T09:00:00+00:00">Apr 22, 2025</time>
        </article></body></html>
        """
        self.assertEqual(extract_html_publish_date(wp_html), "2025-04-22T09:00:00Z")

    def test_layer4_physical_intelligence_blog_patterns(self) -> None:
        pi_pages = [
            (
                "π0",
                """
                <html><body>
                  <nav><a href="/blog">Blog</a></nav>
                  <header class="hero">
                    <h1>π0: Our First Generalist Policy</h1>
                    <p class="subtitle">Physical Intelligence · October 31, 2024</p>
                  </header>
                  <main><p>We present a generalist robot policy trained on diverse embodiments...</p></main>
                  <footer>© Copyright 2026 Physical Intelligence</footer>
                </body></html>
                """,
                "2024-10-31T00:00:00Z",
            ),
            (
                "π0.5",
                """
                <html><body>
                  <article>
                    <div><h1>π0.5: a Vision-Language-Action Model with Open-World Generalization</h1></div>
                    <div>April 22, 2025</div>
                    <p>In October 2024 we released π0. Now we show open-world generalization.</p>
                  </article>
                </body></html>
                """,
                "2025-04-22T00:00:00Z",
            ),
            (
                "π*0.6",
                """
                <html><body>
                  <main>
                    <h1>π*0.6: a VLA That Learns From Experience</h1>
                    <span>November 17, 2025</span>
                    <p>Reinforcement learning from real-world deployment...</p>
                  </main>
                </body></html>
                """,
                "2025-11-17T00:00:00Z",
            ),
            (
                "2026 post",
                """
                <html><body>
                  <div class="post-header">
                    <h1>Dexterous Manipulation at Scale</h1>
                    <div class="meta">February 24, 2026</div>
                  </div>
                  <div class="post-body"><p>Body text...</p></div>
                </body></html>
                """,
                "2026-02-24T00:00:00Z",
            ),
        ]
        for label, html, expected in pi_pages:
            with self.subTest(label=label):
                self.assertEqual(extract_html_publish_date(html), expected)

    def test_layer4_text_edge_cases(self) -> None:
        # Trailing sentence period after ISO date must match
        self.assertEqual(
            extract_text_publish_date("Published on 2025-11-17. Authors: Team"),
            "2025-11-17T00:00:00Z",
        )
        # Version numbers & arXiv IDs must NOT false-positive as dates
        self.assertEqual(
            extract_text_publish_date("Release v2025.11.17.42 based on arXiv:2410.24164."),
            "",
        )

    def test_layer4_chinese_top_text(self) -> None:
        html = """
        <html><body>
          <article>
            <h1>具身智能新突破</h1>
            <p>发布于 2025年11月17日 · 作者：研究团队</p>
            <p>正文内容...</p>
          </article>
        </body></html>
        """
        self.assertEqual(extract_html_publish_date(html), "2025-11-17T00:00:00Z")

    def test_layer4_5_nextjs_hydration_and_rsc_fallback(self) -> None:
        html = """
        <html><body>
          <div id="__next"></div>
          <script id="__NEXT_DATA__" type="application/json">
            {"props": {"pageProps": {"post": {"slug": "pi0", "publishedAt": "2024-10-31T16:00:00.000Z"}}}}
          </script>
        </body></html>
        """
        self.assertEqual(extract_html_publish_date(html), "2024-10-31T16:00:00Z")

        rsc_html = r"""
        <html><body>
          <script>self.__next_f.push([1,"{\"slug\":\"pistar06\",\"publishedAt\":\"2025-11-17\"}"])</script>
        </body></html>
        """
        self.assertEqual(extract_html_publish_date(rsc_html), "2025-11-17T00:00:00Z")

    def test_layer5_url_date_fallback(self) -> None:
        html = "<html><body><main><h1>JS Rendered Article</h1></main></body></html>"
        url = "https://developer.nvidia.com/blog/2025/11/17/isaac-gr00t-update/"
        self.assertEqual(extract_html_publish_date(html, url=url), "2025-11-17T00:00:00Z")
        self.assertEqual(
            extract_url_publish_date("https://example.com/posts/2026-02-24-vla-scaling"),
            "2026-02-24T00:00:00Z",
        )

    def test_undated_page_returns_empty_string_not_now(self) -> None:
        html = """
        <html><body>
          <article>
            <h1>Evergreen Overview</h1>
            <p>No publication date anywhere on this page.</p>
          </article>
          <footer>© Copyright 2026 Example Labs. All rights reserved.</footer>
        </body></html>
        """
        self.assertEqual(extract_html_publish_date(html, url="https://example.com/about"), "")

    def test_card_publish_date_isolation(self) -> None:
        index_html = """
        <div class="blog-grid">
          <div class="card">
            <a href="/blog/pi05">π0.5</a>
            <span class="date">April 22, 2025</span>
          </div>
          <div class="card">
            <a href="/blog/pi0">π0</a>
            <span class="date">October 31, 2024</span>
          </div>
          <div class="shared-list">
            <a href="/blog/no-date-a">Post A</a>
            <a href="/blog/no-date-b">Post B</a>
            <span>February 24, 2026</span>
          </div>
        </div>
        """
        soup = BeautifulSoup(index_html, "html.parser")
        a_pi05 = soup.find("a", href="/blog/pi05")
        a_pi0 = soup.find("a", href="/blog/pi0")
        a_shared = soup.find("a", href="/blog/no-date-a")
        self.assertEqual(extract_card_publish_date(a_pi05, link_pattern="/blog/"), "2025-04-22T00:00:00Z")
        self.assertEqual(extract_card_publish_date(a_pi0, link_pattern="/blog/"), "2024-10-31T00:00:00Z")
        # Must NOT steal date from a shared container with multiple posts
        self.assertEqual(extract_card_publish_date(a_shared, link_pattern="/blog/"), "")


class TestSQLiteOrderingAndBackfill(unittest.TestCase):
    def _create_sample_db(self, db_path: Path) -> None:
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE items (
                id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL,
                source_name TEXT NOT NULL,
                title TEXT NOT NULL,
                published_at TEXT NOT NULL DEFAULT '',
                canonical_url TEXT NOT NULL,
                arxiv_id TEXT,
                parsed_text_path TEXT NOT NULL DEFAULT '',
                local_dir TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        rows = [
            (
                "arxiv_2602.12345",
                "paper",
                "arxiv",
                "Brand New arXiv Paper",
                "2026-02-25T17:59:00Z",
                "https://arxiv.org/abs/2602.12345",
                "2602.12345",
                "",
                "",
                "2026-02-26T08:00:00+00:00",
                "2026-02-26T08:00:00+00:00",
            ),
            (
                "blog_pi_old",
                "blog",
                "physical_intelligence",
                "π0: Our First Generalist Policy",
                "2026-02-26T08:00:05+00:00",
                "https://www.physicalintelligence.company/blog/pi0",
                None,
                "",
                "",
                "2026-02-26T08:00:06+00:00",
                "2026-02-26T08:00:06+00:00",
            ),
            (
                "blog_nv_rfc",
                "blog",
                "nvidia_developer",
                "Old NVIDIA Blog with RFC2822",
                "Thu, 15 Jan 2025 12:00:00 GMT",
                "https://developer.nvidia.com/blog/old-post",
                None,
                "",
                "",
                "2026-02-26T08:00:02+00:00",
                "2026-02-26T08:00:02+00:00",
            ),
            (
                "arxiv_2511.99999",
                "paper",
                "huggingface",
                "HF Featured Paper",
                "2026-02-26T04:00:00.000Z",
                "https://arxiv.org/abs/2511.99999",
                "2511.99999",
                "",
                "",
                "2026-02-26T08:00:01+00:00",
                "2026-02-26T08:00:01+00:00",
            ),
            (
                "blog_manual_nodate",
                "blog",
                "manual_blog",
                "Undated Manual Essay",
                "",
                "https://example.com/undated",
                None,
                "",
                "",
                "2026-02-26T09:00:00+00:00",
                "2026-02-26T09:00:00+00:00",
            ),
            # Tie-breaker test: same published_at as blog_pi_old, newer created_at
            (
                "blog_tie_newer",
                "blog",
                "google_deepmind",
                "DeepMind Oct 31 2024 Post",
                "2024-10-31T00:00:00+00:00",
                "https://deepmind.google/discover/blog/oct31",
                None,
                "",
                "",
                "2026-02-26T08:30:00+00:00",
                "2026-02-26T08:30:00+00:00",
            ),
        ]
        conn.executemany(
            """
            INSERT INTO items (
                id, source_type, source_name, title, published_at, canonical_url,
                arxiv_id, parsed_text_path, local_dir, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
        conn.close()

    def test_backfill_and_strict_sqlite_sort_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "paperflow.db"
            self._create_sample_db(db_path)

            def fake_http_get(url: str, *, timeout: float = 20.0, params=None) -> str:
                if "export.arxiv.org" in url:
                    return """<?xml version="1.0" encoding="UTF-8"?>
                    <feed xmlns="http://www.w3.org/2005/Atom">
                      <entry>
                        <id>http://arxiv.org/abs/2511.99999v1</id>
                        <published>2025-11-17T18:00:00Z</published>
                      </entry>
                    </feed>"""
                if "physicalintelligence.company/blog/pi0" in url:
                    return "<html><body><main><h1>π0</h1><p>October 31, 2024</p></main></body></html>"
                if "example.com/undated" in url:
                    return "<html><body><main><h1>No Date Here</h1></main></body></html>"
                raise RuntimeError(f"Unexpected URL: {url}")

            with mock.patch.object(backfill_dates, "_http_get_text", side_effect=fake_http_get):
                # Dry-run should not alter DB
                dry_res = backfill_dates.backfill_database(db_path, dry_run=True, delay=0.0)
                self.assertTrue(dry_res["dry_run"])
                self.assertEqual(len(dry_res["changes"]), 4)
                self.assertEqual(
                    [r["id"] for r in dry_res["top10_latest"]],
                    [
                        "arxiv_2602.12345",
                        "arxiv_2511.99999",
                        "blog_nv_rfc",
                        "blog_tie_newer",
                        "blog_pi_old",
                        "blog_manual_nodate",
                    ],
                )

                # Live run with backup
                res = backfill_dates.backfill_database(db_path, dry_run=False, delay=0.0)
                self.assertIsNotNone(res["stats"]["backup_path"])
                self.assertTrue(Path(res["stats"]["backup_path"]).exists())

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            ordered = conn.execute(
                """
                SELECT id, published_at
                FROM items
                ORDER BY CASE WHEN published_at = '' THEN 1 ELSE 0 END, published_at DESC, created_at DESC
                """
            ).fetchall()
            conn.close()

            self.assertEqual(
                [(r["id"], r["published_at"]) for r in ordered],
                [
                    ("arxiv_2602.12345", "2026-02-25T17:59:00Z"),
                    ("arxiv_2511.99999", "2025-11-17T18:00:00Z"),
                    ("blog_nv_rfc", "2025-01-15T12:00:00Z"),
                    ("blog_tie_newer", "2024-10-31T00:00:00Z"),
                    ("blog_pi_old", "2024-10-31T00:00:00Z"),
                    ("blog_manual_nodate", ""),
                ],
            )

    def test_backfill_clears_confirmed_fake_date_when_page_has_no_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "paperflow.db"
            self._create_sample_db(db_path)

            def fake_http_get(url: str, *, timeout: float = 20.0, params=None) -> str:
                if "export.arxiv.org" in url:
                    return '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
                return "<html><body><main><h1>Evergreen page with no date</h1></main></body></html>"

            with mock.patch.object(backfill_dates, "_http_get_text", side_effect=fake_http_get):
                res = backfill_dates.backfill_database(
                    db_path, dry_run=False, no_backup=True, source_filter="physical_intelligence", delay=0.0
                )

            self.assertEqual(res["stats"]["cleared_fake"], 1)
            conn = sqlite3.connect(db_path)
            val = conn.execute("SELECT published_at FROM items WHERE id = 'blog_pi_old'").fetchone()[0]
            conn.close()
            self.assertEqual(val, "")


if __name__ == "__main__":
    unittest.main()
