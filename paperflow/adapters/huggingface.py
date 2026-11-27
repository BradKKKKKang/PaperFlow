from __future__ import annotations

import logging

import httpx

from paperflow.adapters.base import (
    BROWSER_HEADERS,
    BaseAdapter,
    extract_github_urls,
    normalize_arxiv_id,
)
from paperflow.config import HuggingFaceSourceConfig
from paperflow.dates import parse_and_normalize_date
from paperflow.models import RawResearchItem

logger = logging.getLogger(__name__)


class HuggingFaceAdapter(BaseAdapter):
    """Fetches community-curated trending papers from Hugging Face Daily Papers API."""

    def __init__(self, cfg: HuggingFaceSourceConfig) -> None:
        self.cfg = cfg

    def fetch(self) -> tuple[list[RawResearchItem], list[str]]:
        if not self.cfg.enabled:
            return [], []

        warnings: list[str] = []
        items: list[RawResearchItem] = []

        try:
            with httpx.Client(timeout=25.0, headers=BROWSER_HEADERS, follow_redirects=True) as client:
                resp = client.get(self.cfg.daily_papers_url)
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:
            msg = f"HuggingFace Daily Papers fetch failed: {exc}"
            logger.warning(msg)
            return [], [msg]

        for entry in payload[: self.cfg.max_items]:
            paper = entry.get("paper") or {}
            arxiv_id = normalize_arxiv_id(paper.get("id"))
            if not arxiv_id:
                continue

            title = " ".join((entry.get("title") or paper.get("title") or "").split())
            abstract = " ".join((entry.get("summary") or paper.get("summary") or "").split())
            authors = [a.get("name", "") for a in paper.get("authors", []) if a.get("name")]
            raw_published = paper.get("publishedAt") or entry.get("publishedAt") or ""
            published_at = parse_and_normalize_date(raw_published)
            upvotes = int(paper.get("upvotes") or entry.get("numUpvotes") or 0)

            github_urls = extract_github_urls(abstract)
            if paper.get("githubRepo"):
                github_urls = list(dict.fromkeys([paper["githubRepo"]] + github_urls))

            ai_keywords = paper.get("ai_keywords") or []

            items.append(
                RawResearchItem(
                    id=f"arxiv_{arxiv_id}",
                    source_type="paper",
                    source_name="huggingface",
                    title=title,
                    authors=authors,
                    abstract=abstract,
                    published_at=published_at,
                    canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                    arxiv_id=arxiv_id,
                    pdf_url=f"https://arxiv.org/pdf/{arxiv_id}.pdf",
                    github_urls=github_urls,
                    categories=[str(k) for k in ai_keywords[:6]],
                    upvotes=upvotes,
                    extra={"hf_url": f"https://huggingface.co/papers/{arxiv_id}"},
                )
            )

        return items, warnings
