from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

import httpx

from paperflow.config import Settings
from paperflow.models import ResearchItem


def _safe_filename(title: str, item_id: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]', "", title).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:80]
    return f"{cleaned} [{item_id}].md" if cleaned else f"{item_id}.md"


class ObsidianConnector:
    """Exports structured Markdown notes to an Obsidian Vault and generates obsidian:// deep links."""

    def __init__(self, settings: Settings) -> None:
        self.vault_path = Path(settings.env.obsidian_vault_path).expanduser()
        self.subfolder = settings.env.obsidian_subfolder.strip() or "PaperFlow"
        self.rest_url = settings.env.obsidian_rest_api_url.strip().rstrip("/")
        self.rest_key = settings.env.obsidian_rest_api_key.strip()

    @property
    def vault_name(self) -> str:
        return self.vault_path.name

    def render_markdown(self, item: ResearchItem) -> str:
        tags_yaml = ", ".join(f'"{t}"' for t in item.tags)
        authors_yaml = ", ".join(f'"{a}"' for a in item.authors[:12])
        lines = [
            "---",
            f'paperflow_id: "{item.id}"',
            f'title: "{item.title.replace(chr(34), chr(39))}"',
            f'source: "{item.source_name}"',
            f'type: "{item.source_type}"',
            f'published: "{item.published_at}"',
            f'url: "{item.canonical_url}"',
            f'pdf: "{item.pdf_url or item.related_pdf_url or ""}"',
            f'arxiv_id: "{item.arxiv_id or ""}"',
            f"score: {item.relevance_score}",
            f'recommendation: "{item.recommendation}"',
            f"authors: [{authors_yaml}]",
            f"tags: [{tags_yaml}]",
            "---",
            "",
            f"# {item.title}",
            "",
            f"> **Source:** `{item.source_name}` | **Score:** `{item.relevance_score}/10` | **Link:** [{item.canonical_url}]({item.canonical_url})",
        ]
        if item.pdf_url or item.related_pdf_url:
            pdf = item.pdf_url or item.related_pdf_url
            lines.append(f"> **PDF:** [{pdf}]({pdf})")
        if item.github_urls:
            gh = " | ".join(f"[{u}]({u})" for u in item.github_urls[:3])
            lines.append(f"> **Code:** {gh}")

        lines.extend(["", "## TL;DR", item.tldr_zh or item.abstract, ""])

        if item.why_it_matters:
            lines.extend(["### Why It Matters", item.why_it_matters, ""])

        if item.deep_summary_md:
            lines.extend(["## Deep Reading Notes (Tier-2)", item.deep_summary_md, ""])
        elif item.abstract:
            lines.extend(["## Abstract", item.abstract, ""])

        lines.extend(["## Personal Notes", item.quick_notes or "", ""])
        return "\n".join(lines)

    def export_item(self, item: ResearchItem) -> dict:
        filename = _safe_filename(item.title, item.id)
        rel_path = f"{self.subfolder}/{filename}"
        content = self.render_markdown(item)

        # Optional Obsidian Local REST API push
        if self.rest_url and self.rest_key:
            url = f"{self.rest_url}/vault/{quote(rel_path)}"
            with httpx.Client(verify=False, timeout=15.0) as client:
                resp = client.put(
                    url,
                    content=content.encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {self.rest_key}",
                        "Content-Type": "text/markdown",
                    },
                )
                resp.raise_for_status()
            abs_path = str(self.vault_path / rel_path)
        else:
            target_dir = self.vault_path / self.subfolder
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = target_dir / filename
            dest.write_text(content, encoding="utf-8")
            abs_path = str(dest)

        obsidian_uri = f"obsidian://open?vault={quote(self.vault_name)}&file={quote(rel_path)}"
        return {
            "obsidian_rel_path": rel_path,
            "file_path": abs_path,
            "obsidian_uri": obsidian_uri,
        }
