from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urljoin, urlparse

import feedparser
import httpx
from bs4 import BeautifulSoup

from paperflow.adapters.base import (
    BROWSER_HEADERS,
    BaseAdapter,
    extract_arxiv_ids,
    extract_github_urls,
    extract_pdf_urls,
    html_to_markdown,
    make_blog_item_id,
)
from paperflow.config import BlogFeedConfig, BlogsSourceConfig
from paperflow.dates import (
    extract_card_publish_date,
    extract_html_publish_date,
    normalize_rss_entry_date,
)
from paperflow.models import RawResearchItem

logger = logging.getLogger(__name__)

_NAV_PATH_ENDINGS = frozenset(
    {
        "people",
        "contact",
        "contact-us",
        "about",
        "about-us",
        "careers",
        "jobs",
        "legal",
        "privacy",
        "privacy-policy",
        "terms",
        "terms-of-service",
        "terms-of-use",
        "team",
        "press",
        "login",
        "signin",
        "signup",
        "register",
        "search",
        "publications",
        "home",
        "index.html",
    }
)

_NAV_PATH_CONTAINS = ("/tag/", "/tags/", "/category/", "/categories/", "/author/", "/authors/")

_NAV_ANCHOR_LABELS = frozenset(
    {
        "blog",
        "blogs",
        "discover",
        "people",
        "contact",
        "contact us",
        "about",
        "about us",
        "publications",
        "home",
        "learn more",
        "read more",
        "view all",
        "see all",
        "nvidia",
        "economics",
        "alignment",
        "interpretability",
        "societal impacts",
        "frontier red team",
        "careers",
        "jobs",
        "team",
        "press",
        "legal",
        "privacy",
        "terms",
        "login",
        "sign up",
        "search",
    }
)

_UNIVERSITY_ROOT_HOSTS = frozenset(
    {
        "stanford.edu",
        "www.stanford.edu",
        "ai.stanford.edu",
        "cs.stanford.edu",
        "mlgroup.stanford.edu",
        "sail.stanford.edu",
        "mit.edu",
        "berkeley.edu",
        "cmu.edu",
        "ethz.ch",
    }
)


def _is_boilerplate_index_link(full_url: str, anchor_text: str, *, feed_id: str, link_pattern: str) -> bool:
    """Filter out obvious website navigation/index/boilerplate links before fetching articles."""
    parsed = urlparse(full_url)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()
    segments = [seg for seg in path.split("/") if seg]

    # Skip tag/category/author directory URLs
    padded_path = f"/{'/'.join(segments)}/" if segments else "/"
    if any(marker in padded_path for marker in _NAV_PATH_CONTAINS):
        return True

    # Skip generic nav path endings (e.g. /people, /contact, /about, /careers, ...)
    if segments and segments[-1] in _NAV_PATH_ENDINGS:
        return True

    # Skip generic nav anchor labels
    clean_anchor = " ".join((anchor_text or "").split()).strip().lower()
    if clean_anchor in _NAV_ANCHOR_LABELS:
        return True

    # For broad `http` link_pattern (e.g. stanford_iris_lab), skip external university/group homepages
    if link_pattern == "http" or feed_id == "stanford_iris_lab":
        if host in _UNIVERSITY_ROOT_HOSTS and (len(segments) == 0 or segments[-1] in _NAV_PATH_ENDINGS):
            return True
        if "mlgroup" in host and len(segments) <= 1:
            return True
        if len(segments) == 0:
            return True

    return False


@dataclass
class ArticleContent:
    markdown: str
    arxiv_ids: list[str]
    pdf_urls: list[str]
    github_urls: list[str]
    page_title: str
    published_at: str = ""


def fetch_article_with_meta(
    url: str, client: httpx.Client | None = None
) -> ArticleContent:
    """Fetch a web article and extract markdown, links, title, and true publication date."""
    own_client = client is None
    if own_client:
        client = httpx.Client(timeout=25.0, headers=BROWSER_HEADERS, follow_redirects=True)
    try:
        resp = client.get(url)
        resp.raise_for_status()
        html = resp.text

        # Extract true publication date BEFORE decomposing <header> / <script>!
        published_at = extract_html_publish_date(html, url=str(resp.url or url))

        soup = BeautifulSoup(html, "html.parser")
        og = soup.find("meta", attrs={"property": "og:title"})
        page_title = ""
        if og and og.get("content"):
            page_title = " ".join(str(og["content"]).split())
        elif soup.title and soup.title.string:
            page_title = " ".join(soup.title.string.split())
        for sep in (" | ", " - ", " — "):
            if sep in page_title and len(page_title.split(sep)[0]) >= 4:
                page_title = page_title.split(sep)[0].strip()
                break

        main = soup.find("article") or soup.find("main") or soup.body
        if main:
            for tag in main.select("script, style, nav, footer, header, form"):
                tag.decompose()
            md = html_to_markdown(str(main))
        else:
            md = html_to_markdown(html)

        all_links_text = html + "\n" + md
        return ArticleContent(
            markdown=md,
            arxiv_ids=extract_arxiv_ids(all_links_text),
            pdf_urls=extract_pdf_urls(all_links_text),
            github_urls=extract_github_urls(all_links_text),
            page_title=page_title,
            published_at=published_at,
        )
    finally:
        if own_client:
            client.close()


def fetch_article_markdown(
    url: str, client: httpx.Client | None = None
) -> tuple[str, list[str], list[str], list[str], str]:
    """Backward-compatible wrapper returning (markdown, arxiv_ids, pdf_urls, github_urls, page_title)."""
    art = fetch_article_with_meta(url, client=client)
    return art.markdown, art.arxiv_ids, art.pdf_urls, art.github_urls, art.page_title


class BlogsAdapter(BaseAdapter):
    """Tracks official AI/Robotics research blogs via RSS and web index pages."""

    def __init__(
        self,
        cfg: BlogsSourceConfig,
        *,
        override_feeds: list[BlogFeedConfig] | None = None,
        on_outcome: Callable[[str, bool, str, int], None] | None = None,
    ) -> None:
        self.cfg = cfg
        self.feeds = override_feeds if override_feeds is not None else list(cfg.feeds)
        self.on_outcome = on_outcome

    def fetch(self) -> tuple[list[RawResearchItem], list[str]]:
        if not self.cfg.enabled:
            return [], []

        items: list[RawResearchItem] = []
        warnings: list[str] = []

        with httpx.Client(timeout=20.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
            for feed in self.feeds:
                try:
                    if feed.kind == "rss":
                        feed_items, feed_warns = self._fetch_rss(client, feed)
                    else:
                        feed_items, feed_warns = self._fetch_web_index(client, feed)
                    items.extend(feed_items)
                    warnings.extend(feed_warns)
                    if self.on_outcome:
                        ok = len(feed_items) > 0 or not feed_warns
                        self.on_outcome(feed.id, ok, "; ".join(feed_warns)[:300], len(feed_items))
                except Exception as exc:
                    msg = f"Blog adapter error [{feed.id}]: {exc}"
                    logger.warning(msg)
                    warnings.append(msg)
                    if self.on_outcome:
                        self.on_outcome(feed.id, False, str(exc)[:300], 0)

        return items, warnings

    def _fetch_rss(self, client: httpx.Client, feed: BlogFeedConfig) -> tuple[list[RawResearchItem], list[str]]:
        resp = client.get(feed.url)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.text)
        out: list[RawResearchItem] = []

        for entry in parsed.entries[: feed.max_items]:
            link = (entry.get("link") or "").strip()
            title = " ".join((entry.get("title") or "").split())
            if not link or not title:
                continue

            summary_html = entry.get("summary") or ""
            content_list = entry.get("content") or []
            if content_list and isinstance(content_list[0], dict):
                raw_html = content_list[0].get("value") or summary_html
            else:
                raw_html = summary_html

            md = html_to_markdown(raw_html) if raw_html else ""
            abstract = " ".join(BeautifulSoup(summary_html, "html.parser").get_text(" ").split())[:1500]
            published = normalize_rss_entry_date(entry)
            author = entry.get("author") or feed.name
            tags = [t.get("term", "") for t in entry.get("tags", []) if isinstance(t, dict) and t.get("term")]

            arxiv_ids = extract_arxiv_ids(f"{raw_html} {md}")
            pdf_urls = extract_pdf_urls(f"{raw_html} {md}")
            github_urls = extract_github_urls(f"{raw_html} {md}")

            related_pdf = pdf_urls[0] if pdf_urls else (f"https://arxiv.org/pdf/{arxiv_ids[0]}.pdf" if arxiv_ids else None)

            out.append(
                RawResearchItem(
                    id=make_blog_item_id(feed.id, link),
                    source_type="blog",
                    source_name=feed.id,
                    title=title,
                    authors=[author],
                    abstract=abstract or md[:1200],
                    raw_content=md,
                    published_at=published,
                    canonical_url=link,
                    arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                    related_pdf_url=related_pdf,
                    github_urls=github_urls,
                    categories=tags[:6],
                )
            )
        return out, []

    def _fetch_web_index(
        self, client: httpx.Client, feed: BlogFeedConfig
    ) -> tuple[list[RawResearchItem], list[str]]:
        urls_to_try = [feed.url] + list(feed.fallback_urls)
        html = ""
        used_url = feed.url
        last_err = ""

        for candidate in urls_to_try:
            try:
                r = client.get(candidate)
                if r.status_code == 200 and len(r.text) > 500:
                    html = r.text
                    used_url = candidate
                    break
                last_err = f"HTTP {r.status_code} at {candidate}"
            except Exception as exc:
                last_err = f"{candidate}: {exc}"

        if not html:
            return [], [
                f"Web index [{feed.id}] unavailable ({last_err}). "
                "You can still ingest any post manually via `paperflow add-url <url>`."
            ]

        soup = BeautifulSoup(html, "html.parser")
        pattern = feed.link_pattern or "/blog/"
        found_links: list[tuple[str, str, str]] = []
        seen: set[str] = set()

        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if pattern not in href:
                continue
            full_url = urljoin(used_url, href).split("#")[0].rstrip("/")
            if full_url == used_url.rstrip("/") or full_url in seen:
                continue
            heading = a.find(["h1", "h2", "h3", "h4"])
            raw_title = heading.get_text(" ") if heading else a.get_text(" ")
            anchor_text = " ".join(raw_title.split())
            if _is_boilerplate_index_link(
                full_url,
                anchor_text,
                feed_id=feed.id,
                link_pattern=pattern,
            ):
                continue
            seen.add(full_url)
            title = anchor_text[:180] or full_url.rsplit("/", 1)[-1]
            card_date = extract_card_publish_date(a, link_pattern=pattern)
            found_links.append((full_url, title, card_date))
            if len(found_links) >= feed.max_items:
                break

        out: list[RawResearchItem] = []
        for url, title, card_date in found_links:
            published_at = ""
            try:
                art = fetch_article_with_meta(url, client=client)
                md = art.markdown
                arxiv_ids = art.arxiv_ids
                pdf_urls = art.pdf_urls
                github_urls = art.github_urls
                published_at = art.published_at or card_date
                if art.page_title and 3 <= len(art.page_title) <= 160:
                    title = art.page_title
                else:
                    first_h1 = next(
                        (ln.lstrip("# ").strip() for ln in md.splitlines() if ln.startswith("# ") and len(ln.strip()) > 3),
                        "",
                    )
                    if first_h1 and len(first_h1) <= 160:
                        title = first_h1
            except Exception as exc:
                logger.debug("Article fetch failed for %s: %s", url, exc)
                md, arxiv_ids, pdf_urls, github_urls = "", [], [], []
                published_at = card_date

            related_pdf = pdf_urls[0] if pdf_urls else (f"https://arxiv.org/pdf/{arxiv_ids[0]}.pdf" if arxiv_ids else None)
            out.append(
                RawResearchItem(
                    id=make_blog_item_id(feed.id, url),
                    source_type="blog",
                    source_name=feed.id,
                    title=title,
                    authors=[feed.name],
                    abstract=md[:1500],
                    raw_content=md,
                    published_at=published_at,
                    canonical_url=url,
                    arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                    related_pdf_url=related_pdf,
                    github_urls=github_urls,
                    categories=[feed.id],
                )
            )
        return out, []
