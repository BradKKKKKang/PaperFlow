from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


SourceType = Literal["paper", "blog", "tech_report", "social"]
Recommendation = Literal["deep_read", "skim", "archive"]
ReadStatus = Literal["unread", "reading", "read", "starred", "dismissed"]
Tier2Status = Literal["none", "pending", "done", "failed"]
DiagramStyle = Literal["paper-figure", "sketchnote"]
DiagramStatus = Literal["none", "pending", "done", "failed"]


class RawResearchItem(BaseModel):
    """Normalized item emitted by source adapters before LLM enrichment."""

    id: str
    source_type: SourceType
    source_name: str  # arxiv | huggingface | google_deepmind | google_research | nvidia_developer | physical_intelligence
    title: str
    authors: list[str] = Field(default_factory=list)
    abstract: str = ""
    raw_content: str = ""
    published_at: str = ""
    canonical_url: str
    arxiv_id: str | None = None
    pdf_url: str | None = None
    related_pdf_url: str | None = None
    github_urls: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    upvotes: int = 0
    extra: dict = Field(default_factory=dict)


class Tier1Evaluation(BaseModel):
    """Structured output returned by Tier-1 calibrated Robotics/AI scoring (paper-scoring SKILL)."""

    relevance_score: float = Field(ge=0.0, le=10.0, default=5.0)
    recommendation: Recommendation = "skim"
    tldr_zh: str = ""
    why_it_matters: str = ""
    one_line_rationale: str = ""
    tags: list[str] = Field(default_factory=list)
    tier: str = ""
    auto_deep_read: bool = False
    sub_scores: dict = Field(default_factory=dict)
    red_flags: list[dict] = Field(default_factory=list)
    evidence_audit: dict = Field(default_factory=dict)
    cap_applied: dict = Field(default_factory=dict)
    input_completeness: str = ""
    confidence: float = 0.7


class ResearchItem(BaseModel):
    """Persisted record in SQLite."""

    id: str
    source_type: SourceType
    source_name: str
    title: str
    authors: list[str] = Field(default_factory=list)
    abstract: str = ""
    published_at: str = ""
    canonical_url: str
    arxiv_id: str | None = None
    pdf_url: str | None = None
    related_pdf_url: str | None = None
    github_urls: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    upvotes: int = 0

    # Tier-1 triage & calibrated robotics scoring (paper-scoring SKILL)
    relevance_score: float = 0.0
    recommendation: Recommendation = "skim"
    tldr_zh: str = ""
    why_it_matters: str = ""
    tags: list[str] = Field(default_factory=list)
    score_breakdown: dict = Field(default_factory=dict)

    # Tier-2 deep summary
    tier2_status: Tier2Status = "none"
    deep_summary_md: str = ""
    parsed_text_path: str = ""
    local_dir: str = ""
    drive_synced_at: str = ""

    # Visual method diagram (zsyggg/paper-craft-skills)
    diagram_svg: str = ""
    diagram_style: DiagramStyle = "paper-figure"
    diagram_status: DiagramStatus = "none"
    diagram_updated_at: str = ""

    # User workflow & notes
    read_status: ReadStatus = "unread"
    user_rating: int | None = None
    quick_notes: str = ""
    notion_page_id: str = ""
    notion_url: str = ""
    obsidian_rel_path: str = ""

    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class DailyDigest(BaseModel):
    date: str  # YYYY-MM-DD
    summary_md: str = ""
    item_ids: list[str] = Field(default_factory=list)
    stats: dict = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)


class ChunkRecord(BaseModel):
    chunk_id: str
    item_id: str
    title: str
    source_name: str
    section_title: str = ""
    chunk_text: str


class SearchHit(BaseModel):
    item_id: str
    title: str
    source_name: str
    score: float
    snippet: str = ""
    section_title: str = ""
    item: ResearchItem | None = None
