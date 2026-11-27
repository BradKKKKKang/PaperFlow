from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod

import html2text

from paperflow.models import RawResearchItem

ARXIV_ID_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf|html)/|arXiv:)\s*(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
GITHUB_URL_RE = re.compile(r"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
HF_URL_RE = re.compile(
    r"https?://huggingface\.co/(?:(?:datasets|spaces)/)?[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",
    re.I,
)
_HF_NON_ARTIFACT_FIRST_SEGMENTS = frozenset(
    {
        "papers",
        "blog",
        "docs",
        "models",
        "datasets",
        "spaces",
        "tasks",
        "settings",
        "organizations",
        "enterprise",
        "pricing",
        "login",
        "join",
        "chat",
        "learn",
    }
)
PDF_URL_RE = re.compile(r"https?://[^\s\"'<>]+\.pdf(?:\?[^\s\"'<>]+)?", re.I)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def normalize_arxiv_id(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip()
    m = ARXIV_ID_RE.search(s)
    if m:
        return m.group(1)
    m2 = re.match(r"^(\d{4}\.\d{4,5})(?:v\d+)?$", s)
    return m2.group(1) if m2 else None


def extract_arxiv_ids(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(1) for m in ARXIV_ID_RE.finditer(text)))


def extract_github_urls(text: str) -> list[str]:
    urls = [u.rstrip(".,);]") for u in GITHUB_URL_RE.findall(text)]
    return list(dict.fromkeys(urls))


def extract_hf_urls(text: str) -> list[str]:
    """Extract Hugging Face model / dataset / space repository URLs (filtering generic site pages)."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in HF_URL_RE.findall(text or ""):
        clean = raw.rstrip(".,);]\"'")
        parts = [p for p in clean.split("huggingface.co/", 1)[-1].split("/") if p]
        if len(parts) < 2:
            continue
        if parts[0].lower() in ("datasets", "spaces"):
            if len(parts) < 3:
                continue
        elif parts[0].lower() in _HF_NON_ARTIFACT_FIRST_SEGMENTS:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            out.append(clean)
    return out


def extract_pdf_urls(text: str) -> list[str]:
    return list(dict.fromkeys(PDF_URL_RE.findall(text)))


def make_blog_item_id(feed_id: str, url: str) -> str:
    digest = hashlib.sha1(url.strip().encode("utf-8")).hexdigest()[:12]
    return f"blog_{feed_id}_{digest}"


def html_to_markdown(html: str) -> str:
    conv = html2text.HTML2Text()
    conv.ignore_links = False
    conv.ignore_images = False
    conv.body_width = 0
    return conv.handle(html).strip()


class BaseAdapter(ABC):
    @abstractmethod
    def fetch(self) -> tuple[list[RawResearchItem], list[str]]:
        """Return (items, warnings)."""
        ...
