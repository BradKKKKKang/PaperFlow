from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urljoin, urlparse

import feedparser
import httpx
from bs4 import BeautifulSoup, Tag

from paperflow.adapters.base import (
    BROWSER_HEADERS,
    BaseAdapter,
    extract_arxiv_ids,
    extract_github_urls,
    extract_hf_urls,
    extract_pdf_urls,
    html_to_markdown,
    make_blog_item_id,
)
from paperflow.config import BlogFeedConfig, BlogsSourceConfig
from paperflow.dates import (
    extract_card_publish_date,
    extract_html_publish_date,
    normalize_rss_entry_date,
    parse_and_normalize_date,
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
    hf_urls: list[str] = field(default_factory=list)
    meta_description: str = ""


_NAV_HEADER_CLASS_RE = re.compile(r"\b(?:site-nav|navbar|topbar|site-header|global-nav|menu-bar)\b", re.I)
_CHROME_TAGS = frozenset({"script", "style", "noscript", "nav", "footer", "form", "iframe", "template"})
_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_GITHUB_REPO_PATH_RE = re.compile(r"^https?://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:/.*)?$", re.I)


def _is_nav_header(tag: Tag) -> bool:
    """Return True if a <header> looks like a site navbar rather than an article/hero title header."""
    if tag.find("h1") is not None:
        return False
    classes = " ".join(tag.get("class") or [])
    el_id = str(tag.get("id") or "")
    if _NAV_HEADER_CLASS_RE.search(f"{classes} {el_id}"):
        return True
    if tag.find("nav") is not None:
        return True
    text_len = len(" ".join(tag.get_text(" ", strip=True).split()))
    return text_len < 160


def _clean_text_len(node: Tag | None) -> int:
    """Measure meaningful text length inside a DOM node without mutating the original soup."""
    if node is None:
        return 0
    frag = BeautifulSoup(str(node), "html.parser")
    for bad in frag.select("script, style, noscript, nav, footer, form, iframe, template"):
        bad.decompose()
    for hdr in frag.find_all("header"):
        if _is_nav_header(hdr):
            hdr.decompose()
    return len(" ".join(frag.get_text(" ", strip=True).split()))


def _select_main_content_node(soup: BeautifulSoup) -> Tag | None:
    """Pick the true primary content container without being fooled by nested <article> card widgets.

    Many modern research project pages wrap the full paper/project overview in <main>
    while using small <article> elements for diagram nodes, video cards, or related posts.
    """
    body = soup.body
    main_el = soup.find("main")
    articles = soup.find_all("article")

    body_len = _clean_text_len(body)
    main_len = _clean_text_len(main_el)

    best_article: Tag | None = None
    best_article_len = 0
    if articles:
        scored = [(_clean_text_len(a), a) for a in articles]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        best_article_len, best_article = scored[0]

    # Prefer <article> ONLY when it clearly represents the dominant primary article:
    # - Single <article> (or clearly dominant single article >= 55% of body), AND
    # - Substantial text (>= 400 chars, or >= 75% of body for short posts), AND
    # - Not dwarfed by <main> (if <main> exists, article must cover >= 60% of <main>).
    if best_article is not None:
        single_or_dominant = len(articles) == 1 or (body_len > 0 and best_article_len >= 0.60 * body_len)
        substantial = best_article_len >= 400 or (body_len > 0 and best_article_len >= 0.75 * body_len)
        not_dwarfed_by_main = main_len == 0 or best_article_len >= 0.60 * main_len
        not_dwarfed_by_body = body_len == 0 or best_article_len >= 0.45 * body_len
        if single_or_dominant and substantial and not_dwarfed_by_main and not_dwarfed_by_body:
            return best_article

    # Next prefer <main> when it carries a meaningful share of the page content
    if main_el is not None and (main_len >= 200 or (body_len > 0 and main_len >= 0.50 * body_len)):
        if body_len == 0 or main_len >= 0.40 * body_len:
            return main_el

    return body or main_el or best_article


def extract_article_from_html(html: str, *, url: str = "") -> ArticleContent:
    """Parse raw HTML into structured ArticleContent (smart container selection + link extraction)."""
    published_at = extract_html_publish_date(html, url=url)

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

    meta_desc = ""
    for desc_sel in (
        soup.find("meta", attrs={"property": "og:description"}),
        soup.find("meta", attrs={"name": "description"}),
        soup.find("meta", attrs={"name": "twitter:description"}),
    ):
        if desc_sel and desc_sel.get("content"):
            meta_desc = " ".join(str(desc_sel["content"]).split())
            if meta_desc:
                break

    primary = _select_main_content_node(soup)
    if primary is not None:
        frag = BeautifulSoup(str(primary), "html.parser")
        for tag in frag.select("script, style, noscript, nav, footer, form, iframe, template"):
            tag.decompose()
        for hdr in frag.find_all("header"):
            if _is_nav_header(hdr):
                hdr.decompose()
        md = html_to_markdown(str(frag))
    else:
        md = html_to_markdown(html)

    if len(md.strip()) < 120 and meta_desc:
        md = f"{meta_desc}\n\n{md}".strip() if md.strip() else meta_desc

    all_links_text = html + "\n" + md
    return ArticleContent(
        markdown=md,
        arxiv_ids=extract_arxiv_ids(all_links_text),
        pdf_urls=extract_pdf_urls(all_links_text),
        github_urls=extract_github_urls(all_links_text),
        page_title=page_title,
        published_at=published_at,
        hf_urls=extract_hf_urls(all_links_text),
        meta_description=meta_desc,
    )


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
        return extract_article_from_html(resp.text, url=str(resp.url or url))
    finally:
        if own_client:
            client.close()


def fetch_article_markdown(
    url: str, client: httpx.Client | None = None
) -> tuple[str, list[str], list[str], list[str], str]:
    """Backward-compatible wrapper returning (markdown, arxiv_ids, pdf_urls, github_urls, page_title)."""
    art = fetch_article_with_meta(url, client=client)
    return art.markdown, art.arxiv_ids, art.pdf_urls, art.github_urls, art.page_title


def fetch_arxiv_metadata(arxiv_id: str, client: httpx.Client | None = None) -> dict | None:
    """Fetch official title, abstract, authors, publish date, and categories from arXiv Atom API."""
    clean_id = (arxiv_id or "").strip()
    if not clean_id:
        return None
    own_client = client is None
    if own_client:
        client = httpx.Client(timeout=15.0, headers=BROWSER_HEADERS, follow_redirects=True)
    try:
        resp = client.get("https://export.arxiv.org/api/query", params={"id_list": clean_id})
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        entry = root.find("atom:entry", _ATOM_NS)
        if entry is None:
            return None
        title = " ".join((entry.findtext("atom:title", "", _ATOM_NS) or "").split())
        abstract = " ".join((entry.findtext("atom:summary", "", _ATOM_NS) or "").split())
        authors = [
            (a.findtext("atom:name", "", _ATOM_NS) or "").strip()
            for a in entry.findall("atom:author", _ATOM_NS)
        ]
        published = parse_and_normalize_date(
            (entry.findtext("atom:published", "", _ATOM_NS) or entry.findtext("atom:updated", "", _ATOM_NS) or "").strip()
        )
        cats = [
            c.attrib.get("term", "")
            for c in entry.findall("atom:category", _ATOM_NS)
            if c.attrib.get("term")
        ]
        comment = (entry.findtext("arxiv:comment", "", _ATOM_NS) or "").strip()
        if not abstract and not title:
            return None
        return {
            "arxiv_id": clean_id,
            "title": title,
            "abstract": abstract,
            "authors": [a for a in authors if a],
            "published_at": published,
            "categories": cats,
            "comment": comment,
            "pdf_url": f"https://arxiv.org/pdf/{clean_id}.pdf",
            "canonical_url": f"https://arxiv.org/abs/{clean_id}",
            "github_urls": extract_github_urls(f"{abstract} {comment}"),
            "hf_urls": extract_hf_urls(f"{abstract} {comment}"),
        }
    except Exception as exc:
        logger.debug("Linked arXiv metadata fetch failed for %s: %s", clean_id, exc)
        return None
    finally:
        if own_client:
            client.close()


def _clean_readme_for_summary(readme_text: str, *, max_chars: int = 3500) -> str:
    """Clean badge-heavy HTML/Markdown README into concise readable technical text."""
    text = readme_text or ""
    # Convert embedded HTML blocks (like centered header/tables) into clean markdown text
    if "<h1" in text.lower() or "<p " in text.lower() or "<table" in text.lower():
        soup = BeautifulSoup(text, "html.parser")
        for img in soup.find_all("img"):
            alt = (img.get("alt") or "").strip()
            img.replace_with(f"[{alt}]" if alt else "")
        text = html_to_markdown(str(soup))
    # Strip markdown badge images `[![...](img)](link)` -> keep only alt or drop shield noise
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    # Collapse excessive blank lines
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.65)
    tail_len = max_chars - head_len - 40
    return f"{text[:head_len].rstrip()}\n\n[...README middle omitted...]\n\n{text[-tail_len:].lstrip()}"


def fetch_github_readme(github_url: str, client: httpx.Client | None = None) -> dict | None:
    """Fetch primary README.md from a linked GitHub repository (raw.githubusercontent.com)."""
    m = _GITHUB_REPO_PATH_RE.match((github_url or "").strip())
    if not m:
        return None
    owner, repo = m.group(1), m.group(2)
    own_client = client is None
    if own_client:
        client = httpx.Client(timeout=12.0, headers=BROWSER_HEADERS, follow_redirects=True)
    try:
        readme_raw = ""
        for ref in ("HEAD", "main", "master"):
            for fname in ("README.md", "readme.md"):
                raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{fname}"
                try:
                    r = client.get(raw_url)
                    if r.status_code == 200 and len(r.text.strip()) > 40:
                        readme_raw = r.text
                        break
                except Exception:
                    continue
            if readme_raw:
                break
        if not readme_raw:
            return None
        cleaned = _clean_readme_for_summary(readme_raw, max_chars=3600)
        return {
            "repo": f"{owner}/{repo}",
            "url": f"https://github.com/{owner}/{repo}",
            "readme_excerpt": cleaned,
            "arxiv_ids": extract_arxiv_ids(readme_raw),
            "hf_urls": extract_hf_urls(readme_raw),
            "pdf_urls": extract_pdf_urls(readme_raw),
        }
    except Exception as exc:
        logger.debug("Linked GitHub README fetch failed for %s: %s", github_url, exc)
        return None
    finally:
        if own_client:
            client.close()


def _dedup_urls_ci(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        clean = (u or "").strip().rstrip("/")
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def enrich_raw_item_from_linked_artifacts(
    raw: RawResearchItem,
    *,
    fetch_arxiv: bool = True,
    fetch_github: bool = True,
    client: httpx.Client | None = None,
) -> RawResearchItem:
    """Enrich a blog / project page item with its linked arXiv abstract/metadata and GitHub README.

    Ensures Tier-1 scoring, TL;DR synthesis, and hybrid search see the full picture across:
    1. The project page / blog body
    2. Linked arXiv paper abstract, authors, publish date, and categories
    3. Linked GitHub repository README (open code / checkpoints / datasets / release status)
    4. Discovered Hugging Face model/dataset links
    """
    extra = dict(raw.extra or {})
    hf_urls: list[str] = _dedup_urls_ci(
        list(extra.get("hf_urls") or [])
        + extract_hf_urls(f"{raw.abstract}\n{raw.raw_content}")
    )
    enrichment_sources: list[str] = list(extra.get("enrichment_sources") or [])
    if raw.raw_content and len(raw.raw_content.strip()) >= 120 and "webpage" not in enrichment_sources:
        enrichment_sources.append("webpage")

    arxiv_id = raw.arxiv_id
    github_urls = list(raw.github_urls)
    authors = list(raw.authors)
    published_at = raw.published_at
    categories = list(raw.categories)
    related_pdf_url = raw.related_pdf_url
    raw_content = raw.raw_content or ""
    arxiv_abstract = ""

    own_client = client is None
    if own_client:
        client = httpx.Client(timeout=15.0, headers=BROWSER_HEADERS, follow_redirects=True)
    try:
        # 1. Fetch GitHub README first if arxiv_id is missing (README often links the arXiv paper!)
        gh_info: dict | None = None
        if fetch_github and github_urls and "## Linked GitHub Repository" not in raw_content:
            gh_info = fetch_github_readme(github_urls[0], client=client)
            if gh_info:
                enrichment_sources = list(dict.fromkeys(enrichment_sources + ["github_readme"]))
                if not arxiv_id and gh_info.get("arxiv_ids"):
                    arxiv_id = gh_info["arxiv_ids"][0]
                if not related_pdf_url and gh_info.get("pdf_urls"):
                    related_pdf_url = gh_info["pdf_urls"][0]
                hf_urls = _dedup_urls_ci(hf_urls + list(gh_info.get("hf_urls") or []))

        # 2. Fetch linked arXiv paper metadata & official abstract
        arxiv_meta: dict | None = None
        if fetch_arxiv and arxiv_id:
            arxiv_meta = fetch_arxiv_metadata(arxiv_id, client=client)
            if arxiv_meta:
                enrichment_sources = list(dict.fromkeys(enrichment_sources + ["arxiv"]))
                arxiv_abstract = str(arxiv_meta.get("abstract") or "").strip()
                if not authors and arxiv_meta.get("authors"):
                    authors = list(arxiv_meta["authors"])
                if not published_at and arxiv_meta.get("published_at"):
                    published_at = str(arxiv_meta["published_at"])
                if arxiv_meta.get("categories"):
                    categories = list(dict.fromkeys(categories + list(arxiv_meta["categories"])))
                if not related_pdf_url:
                    related_pdf_url = str(arxiv_meta.get("pdf_url") or f"https://arxiv.org/pdf/{arxiv_id}.pdf")
                if arxiv_meta.get("github_urls"):
                    github_urls = list(dict.fromkeys(github_urls + list(arxiv_meta["github_urls"])))
                if arxiv_meta.get("hf_urls"):
                    hf_urls = _dedup_urls_ci(hf_urls + list(arxiv_meta["hf_urls"]))

        # If arXiv discovered a GitHub URL we didn't have before, fetch its README too
        if fetch_github and gh_info is None and github_urls and "## Linked GitHub Repository" not in raw_content:
            gh_info = fetch_github_readme(github_urls[0], client=client)
            if gh_info:
                enrichment_sources = list(dict.fromkeys(enrichment_sources + ["github_readme"]))
                hf_urls = _dedup_urls_ci(hf_urls + list(gh_info.get("hf_urls") or []))

        # 3. Assemble enriched structured raw_content (preserving original webpage body)
        sections: list[str] = []
        if raw_content.strip():
            sections.append(raw_content.strip())

        if arxiv_abstract and "## Linked arXiv Paper" not in raw_content:
            ar_lines = [f"## Linked arXiv Paper (arXiv:{arxiv_id})"]
            if arxiv_meta and arxiv_meta.get("title"):
                ar_lines.append(f"**Title:** {arxiv_meta['title']}")
            if arxiv_meta and arxiv_meta.get("authors"):
                ar_lines.append(f"**Authors:** {', '.join(arxiv_meta['authors'][:12])}")
            if arxiv_meta and arxiv_meta.get("comment"):
                ar_lines.append(f"**Comment:** {arxiv_meta['comment']}")
            ar_lines.extend(["", arxiv_abstract])
            sections.append("\n".join(ar_lines))

        if gh_info and gh_info.get("readme_excerpt") and "## Linked GitHub Repository" not in raw_content:
            gh_lines = [
                f"## Linked GitHub Repository ({gh_info['repo']})",
                f"URL: {gh_info['url']}",
                "",
                str(gh_info["readme_excerpt"]),
            ]
            sections.append("\n".join(gh_lines))

        if hf_urls and "## Linked Hugging Face Assets" not in raw_content:
            enrichment_sources = list(dict.fromkeys(enrichment_sources + ["huggingface_links"]))
            hf_lines = ["## Linked Hugging Face Assets"] + [f"- {u}" for u in hf_urls[:10]]
            sections.append("\n".join(hf_lines))

        enriched_content = "\n\n---\n\n".join(sections)

        # 4. Build high-signal abstract (prefer official arXiv abstract + webpage lead over raw navbar/header)
        if arxiv_abstract:
            abstract = arxiv_abstract[:2400]
        elif len(raw_content.strip()) > len((raw.abstract or "").strip()):
            abstract = raw_content.strip()[:2400]
        else:
            abstract = (raw.abstract or enriched_content)[:2400]

        extra["hf_urls"] = _dedup_urls_ci(hf_urls)[:12]
        extra["enrichment_sources"] = enrichment_sources
        if arxiv_abstract:
            extra["arxiv_abstract"] = arxiv_abstract
        if gh_info:
            extra["github_repo"] = gh_info["repo"]

        return raw.model_copy(
            update={
                "authors": authors,
                "abstract": abstract,
                "raw_content": enriched_content,
                "published_at": published_at,
                "arxiv_id": arxiv_id,
                "related_pdf_url": related_pdf_url or (f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None),
                "github_urls": github_urls,
                "categories": categories,
                "extra": extra,
            }
        )
    finally:
        if own_client:
            client.close()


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
            extra_meta = {"hf_urls": art.hf_urls} if "art" in locals() and getattr(art, "hf_urls", None) else {}
            out.append(
                RawResearchItem(
                    id=make_blog_item_id(feed.id, url),
                    source_type="blog",
                    source_name=feed.id,
                    title=title,
                    authors=[feed.name],
                    abstract=md[:2400],
                    raw_content=md,
                    published_at=published_at,
                    canonical_url=url,
                    arxiv_id=arxiv_ids[0] if arxiv_ids else None,
                    related_pdf_url=related_pdf,
                    github_urls=github_urls,
                    categories=[feed.id],
                    extra=extra_meta,
                )
            )
        return out, []
