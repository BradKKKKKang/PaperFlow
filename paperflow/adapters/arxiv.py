from __future__ import annotations

import io
import logging
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

from paperflow.adapters.base import (
    BROWSER_HEADERS,
    BaseAdapter,
    extract_github_urls,
    html_to_markdown,
    normalize_arxiv_id,
)
from paperflow.config import ArxivSourceConfig
from paperflow.dates import parse_and_normalize_date, parse_to_utc_datetime
from paperflow.models import RawResearchItem

logger = logging.getLogger(__name__)

ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


class ArxivAdapter(BaseAdapter):
    """Fetches recent papers from arXiv Atom API across configured categories."""

    API_URL = "https://export.arxiv.org/api/query"

    def __init__(
        self,
        cfg: ArxivSourceConfig,
        *,
        extra_queries: list[str] | None = None,
    ) -> None:
        self.cfg = cfg
        self.extra_queries = [q.strip() for q in (extra_queries or []) if q and q.strip()][:6]

    def _parse_atom_entries(
        self,
        xml_text: str,
        *,
        cutoff: datetime,
        by_id: dict[str, RawResearchItem],
        default_cat: str | None = None,
        focus_query_match: bool = False,
    ) -> None:
        root = ET.fromstring(xml_text)
        for entry in root.findall("atom:entry", ATOM_NS):
            raw_id = (entry.findtext("atom:id", "", ATOM_NS) or "").strip()
            arxiv_id = normalize_arxiv_id(raw_id)
            if not arxiv_id:
                continue

            raw_published = (
                entry.findtext("atom:published", "", ATOM_NS)
                or entry.findtext("atom:updated", "", ATOM_NS)
                or ""
            ).strip()
            pub_dt = parse_to_utc_datetime(raw_published)
            if pub_dt is not None and pub_dt < cutoff:
                continue
            published = parse_and_normalize_date(pub_dt or raw_published)

            title = " ".join((entry.findtext("atom:title", "", ATOM_NS) or "").split())
            abstract = " ".join((entry.findtext("atom:summary", "", ATOM_NS) or "").split())
            authors = [
                (a.findtext("atom:name", "", ATOM_NS) or "").strip()
                for a in entry.findall("atom:author", ATOM_NS)
            ]
            cats = [
                c.attrib.get("term", "")
                for c in entry.findall("atom:category", ATOM_NS)
                if c.attrib.get("term")
            ]
            comment = entry.findtext("arxiv:comment", "", ATOM_NS) or ""
            github_urls = extract_github_urls(f"{abstract} {comment}")

            item_id = f"arxiv_{arxiv_id}"
            if item_id in by_id:
                # Merge categories if paper cross-listed or matched by focus query
                existing = by_id[item_id]
                existing.categories = list(dict.fromkeys(existing.categories + cats))
                if focus_query_match:
                    existing.extra["focus_query_match"] = True
                continue

            extra = {"focus_query_match": True} if focus_query_match else {}
            by_id[item_id] = RawResearchItem(
                id=item_id,
                source_type="paper",
                source_name="arxiv",
                title=title,
                authors=[a for a in authors if a],
                abstract=abstract,
                published_at=published,
                canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                arxiv_id=arxiv_id,
                pdf_url=f"https://arxiv.org/pdf/{arxiv_id}.pdf",
                github_urls=github_urls,
                categories=cats or ([default_cat] if default_cat else []),
                extra=extra,
            )

    def fetch(self) -> tuple[list[RawResearchItem], list[str]]:
        if not self.cfg.enabled:
            return [], []

        cutoff = datetime.now(timezone.utc) - timedelta(days=self.cfg.lookback_days)
        by_id: dict[str, RawResearchItem] = {}
        warnings: list[str] = []
        request_count = 0

        with httpx.Client(timeout=30.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
            for cat in self.cfg.categories:
                if request_count > 0:
                    time.sleep(1.5)  # Polite pacing for arXiv API
                request_count += 1
                params = {
                    "search_query": f"cat:{cat}",
                    "sortBy": "submittedDate",
                    "sortOrder": "descending",
                    "max_results": str(self.cfg.max_results_per_category),
                }
                try:
                    resp = client.get(self.API_URL, params=params)
                    resp.raise_for_status()
                except Exception as exc:
                    msg = f"arXiv fetch failed for {cat}: {exc}"
                    logger.warning(msg)
                    warnings.append(msg)
                    continue

                self._parse_atom_entries(
                    resp.text,
                    cutoff=cutoff,
                    by_id=by_id,
                    default_cat=cat,
                    focus_query_match=False,
                )

            # Dynamic focus-direction queries (from InterestProfileStore)
            for query in self.extra_queries:
                if request_count > 0:
                    time.sleep(1.5)
                request_count += 1
                params = {
                    "search_query": query,
                    "sortBy": "submittedDate",
                    "sortOrder": "descending",
                    "max_results": "12",
                }
                try:
                    resp = client.get(self.API_URL, params=params)
                    resp.raise_for_status()
                except Exception as exc:
                    msg = f"arXiv focus query failed ({query[:60]}): {exc}"
                    logger.warning(msg)
                    warnings.append(msg)
                    continue

                self._parse_atom_entries(
                    resp.text,
                    cutoff=cutoff,
                    by_id=by_id,
                    default_cat=None,
                    focus_query_match=True,
                )

        return list(by_id.values()), warnings


def fetch_paper_fulltext(
    *,
    arxiv_id: str | None = None,
    pdf_url: str | None = None,
) -> tuple[str, bytes | None]:
    """Cascade: ar5iv HTML -> arXiv official HTML -> PDF download + pypdf text extraction."""
    with httpx.Client(timeout=45.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
        # 1. Try ar5iv / arXiv HTML for clean LaTeX-aware text
        html_candidates: list[str] = []
        if arxiv_id:
            html_candidates = [
                f"https://arxiv.org/html/{arxiv_id}",
                f"https://ar5iv.labs.arxiv.org/html/{arxiv_id}",
            ]

        parsed_md = ""
        for url in html_candidates:
            try:
                r = client.get(url)
                if r.status_code == 200 and "<article" in r.text.lower():
                    soup = BeautifulSoup(r.text, "html.parser")
                    article = soup.find("article") or soup.body
                    if article:
                        for tag in article.select("nav, footer, script, style"):
                            tag.decompose()
                        md = html_to_markdown(str(article))
                        if len(md) > 1500:
                            parsed_md = md
                            break
            except Exception as exc:
                logger.debug("HTML fetch skipped for %s: %s", url, exc)

        # 2. Download PDF (useful for archive + Gemini native multimodal PDF reading)
        pdf_bytes: bytes | None = None
        target_pdf = pdf_url or (f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else None)
        if target_pdf:
            try:
                r = client.get(target_pdf)
                if r.status_code == 200 and r.content[:4] == b"%PDF":
                    pdf_bytes = r.content
            except Exception as exc:
                logger.warning("PDF download failed for %s: %s", target_pdf, exc)

        # 3. Fallback to pypdf text extraction if HTML unavailable
        if not parsed_md and pdf_bytes:
            try:
                reader = PdfReader(io.BytesIO(pdf_bytes))
                pages = [page.extract_text() or "" for page in reader.pages]
                parsed_md = "\n\n".join(pages).strip()
            except Exception as exc:
                logger.warning("pypdf extraction failed: %s", exc)

        return parsed_md, pdf_bytes
