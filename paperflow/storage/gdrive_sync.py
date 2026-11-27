from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path

from paperflow.config import Settings
from paperflow.models import ResearchItem, utc_now_iso
from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)


def _slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len] or "item"


class ArchiveManager:
    """Manages local per-item archive directories and optional Google Drive backup via rclone."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.archive_dir = settings.archive_dir
        self.archive_dir.mkdir(parents=True, exist_ok=True)

    def item_dir(self, item: ResearchItem) -> Path:
        bucket = "papers" if item.source_type == "paper" else "blogs"
        ym = (item.published_at or utc_now_iso())[:7]
        if not re.match(r"^\d{4}-\d{2}$", ym):
            ym = datetime.now(timezone.utc).strftime("%Y-%m")
        folder_name = f"{item.id}_{_slugify(item.title)}"
        path = self.archive_dir / bucket / ym / folder_name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_item_bundle(
        self,
        item: ResearchItem,
        *,
        parsed_md: str | None = None,
        pdf_bytes: bytes | None = None,
        diagram_svg: str | None = None,
        diagram_style: str | None = None,
    ) -> Path:
        """Persist human-readable meta.json, deep_note.md, parsed.md, diagram.svg, and optional PDF."""
        folder = Path(item.local_dir) if item.local_dir else self.item_dir(item)
        folder.mkdir(parents=True, exist_ok=True)

        meta_path = folder / "meta.json"
        meta_path.write_text(
            json.dumps(
                item.model_dump(exclude={"deep_summary_md", "diagram_svg"}),
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        if parsed_md:
            (folder / "parsed.md").write_text(parsed_md, encoding="utf-8")

        if pdf_bytes:
            (folder / "paper.pdf").write_bytes(pdf_bytes)

        svg_payload = diagram_svg or item.diagram_svg
        if svg_payload:
            (folder / "diagram.svg").write_text(svg_payload, encoding="utf-8")
            style_key = (diagram_style or item.diagram_style or "paper-figure").strip()
            if style_key in ("paper-figure", "sketchnote"):
                (folder / f"diagram_{style_key}.svg").write_text(svg_payload, encoding="utf-8")

        if item.deep_summary_md:
            frontmatter = self._build_frontmatter(item)
            (folder / "deep_note.md").write_text(
                f"{frontmatter}\n\n# {item.title}\n\n{item.deep_summary_md}\n",
                encoding="utf-8",
            )
        return folder

    @staticmethod
    def _build_frontmatter(item: ResearchItem) -> str:
        tags_yaml = ", ".join(f'"{t}"' for t in item.tags)
        authors_yaml = ", ".join(f'"{a}"' for a in item.authors[:10])
        return "\n".join(
            [
                "---",
                f'id: "{item.id}"',
                f'title: "{item.title.replace(chr(34), chr(39))}"',
                f'source: "{item.source_name}"',
                f'published: "{item.published_at}"',
                f'url: "{item.canonical_url}"',
                f'arxiv_id: "{item.arxiv_id or ""}"',
                f"relevance_score: {item.relevance_score}",
                f'recommendation: "{item.recommendation}"',
                f"authors: [{authors_yaml}]",
                f"tags: [{tags_yaml}]",
                "---",
            ]
        )

    def create_db_snapshot(self, repo: SQLiteRepository) -> Path:
        """Create a safe tarball snapshot of SQLite DB + LanceDB directory."""
        backups_dir = self.archive_dir / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M%S")
        tmp_db = backups_dir / f"paperflow_{stamp}.db"
        repo.backup_to(tmp_db)

        tar_path = backups_dir / f"paperflow_snapshot_{stamp}.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tar:
            tar.add(tmp_db, arcname="paperflow.db")
            if self.settings.lancedb_dir.exists():
                tar.add(self.settings.lancedb_dir, arcname="lancedb")
        tmp_db.unlink(missing_ok=True)
        return tar_path

    def sync_to_gdrive(self, repo: SQLiteRepository | None = None, dry_run: bool = False) -> dict:
        """One-way copy local archive + DB snapshot to an optional user-configured Google Drive via rclone."""
        rclone_bin = shutil.which("rclone")
        remote = self.settings.env.gdrive_rclone_remote.strip()
        if not remote:
            return {
                "ok": False,
                "reason": "当前为仅本地存储模式（未配置 Google Drive remote）。如需开启，请在设置中选择 Google Drive 备份或在 .env 配置 GDRIVE_RCLONE_REMOTE。",
            }
        if not rclone_bin:
            return {
                "ok": False,
                "reason": "未检测到 rclone。请先安装 rclone（https://rclone.org/install/）并运行 `rclone config` 配置 Google Drive 远端。",
            }

        snapshot_path = None
        if repo is not None and not dry_run:
            snapshot_path = str(self.create_db_snapshot(repo))

        cmd = [rclone_bin, "copy", str(self.archive_dir), remote, "--transfers", "4", "--fast-list"]
        if dry_run:
            cmd.append("--dry-run")

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        return {
            "ok": proc.returncode == 0,
            "remote": remote,
            "snapshot": snapshot_path,
            "stdout": proc.stdout[-2000:],
            "stderr": proc.stderr[-2000:],
        }
