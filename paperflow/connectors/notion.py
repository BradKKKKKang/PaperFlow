from __future__ import annotations

import logging

from paperflow.config import Settings
from paperflow.models import ResearchItem

logger = logging.getLogger(__name__)


def _markdown_to_notion_blocks(markdown_text: str) -> list[dict]:
    """Convert Markdown text into valid Notion block payloads (respecting 2000-char limit)."""
    blocks: list[dict] = []
    for raw_line in markdown_text.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        if line.startswith("### "):
            blocks.append(
                {
                    "object": "block",
                    "type": "heading_3",
                    "heading_3": {"rich_text": [{"type": "text", "text": {"content": line[4:][:1900]}}]},
                }
            )
        elif line.startswith("## "):
            blocks.append(
                {
                    "object": "block",
                    "type": "heading_2",
                    "heading_2": {"rich_text": [{"type": "text", "text": {"content": line[3:][:1900]}}]},
                }
            )
        elif line.startswith("# "):
            blocks.append(
                {
                    "object": "block",
                    "type": "heading_1",
                    "heading_1": {"rich_text": [{"type": "text", "text": {"content": line[2:][:1900]}}]},
                }
            )
        elif line.startswith(("- ", "* ")):
            blocks.append(
                {
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": line[2:][:1900]}}]},
                }
            )
        else:
            for i in range(0, len(line), 1850):
                blocks.append(
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {"rich_text": [{"type": "text", "text": {"content": line[i : i + 1850]}}]},
                    }
                )
    return blocks[:95]  # Notion single create call allows max 100 children


class NotionConnector:
    """Exports a PaperFlow ResearchItem to a Notion Database page."""

    def __init__(self, settings: Settings) -> None:
        self.api_key = settings.env.notion_api_key.strip()
        self.database_id = settings.env.notion_database_id.strip()

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.database_id)

    def export_item(self, item: ResearchItem) -> dict:
        if not self.configured:
            raise RuntimeError("Notion is not configured. Set NOTION_API_KEY and NOTION_DATABASE_ID in .env.")

        from notion_client import Client

        client = Client(auth=self.api_key)
        body_md = item.deep_summary_md or f"## TL;DR\n{item.tldr_zh}\n\n## Abstract\n{item.abstract}"
        if item.quick_notes:
            body_md = f"## My Quick Notes\n{item.quick_notes}\n\n{body_md}"

        children = _markdown_to_notion_blocks(body_md)
        properties: dict = {
            "Name": {"title": [{"text": {"content": item.title[:200]}}]},
        }

        # Populate optional standard properties if database defines them; fallback to minimal title-only if schema differs
        extended_props = {
            **properties,
            "URL": {"url": item.canonical_url},
            "Source": {"select": {"name": item.source_name}},
            "Score": {"number": float(item.relevance_score)},
            "Tags": {"multi_select": [{"name": t[:80]} for t in item.tags[:8]]},
        }

        try:
            page = client.pages.create(
                parent={"database_id": self.database_id},
                properties=extended_props,
                children=children,
            )
        except Exception as exc:
            logger.info("Extended Notion schema mismatch (%s); retrying with minimal Name property.", exc)
            page = client.pages.create(
                parent={"database_id": self.database_id},
                properties=properties,
                children=children,
            )

        return {
            "notion_page_id": page.get("id", ""),
            "notion_url": page.get("url", ""),
        }
