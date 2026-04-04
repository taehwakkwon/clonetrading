"""Local markdown file scraper — watches a directory for .md files."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

import frontmatter

from ct.ingest.base import BaseScraper, RawContent
from ct.ingest.registry import register


@register("local_md")
class LocalMdScraper(BaseScraper):
    """Ingest .md files from a local directory."""

    def __init__(self, source_config: dict, wiki_dir: Path):
        super().__init__(source_config, wiki_dir)
        self.watch_dir = Path(source_config.get("path", "")).expanduser()

    def fetch_new(self, since: datetime) -> list[RawContent]:
        if not self.watch_dir.exists():
            raise ValueError(f"경로가 존재하지 않습니다: {self.watch_dir}")

        results: list[RawContent] = []

        for md_file in sorted(self.watch_dir.rglob("*.md")):
            # Skip hidden files and directories
            if any(part.startswith(".") for part in md_file.parts):
                continue

            mtime = datetime.fromtimestamp(md_file.stat().st_mtime)
            if mtime <= since:
                continue

            # Check if already ingested (by filename match in raw dir)
            content_id = md_file.stem
            if (self.raw_dir / f"{mtime.strftime('%Y-%m-%d')}-{content_id}.md").exists():
                continue

            # Try to parse as frontmatter, otherwise use raw text
            try:
                post = frontmatter.load(md_file)
                title = post.get("title", md_file.stem)
                body = post.content
                date = post.get("date")
                if isinstance(date, str):
                    date = datetime.fromisoformat(date)
                elif hasattr(date, "year"):
                    date = datetime(date.year, date.month, date.day)
                else:
                    date = mtime
            except Exception:
                title = md_file.stem
                body = md_file.read_text(encoding="utf-8")
                date = mtime

            results.append(
                RawContent(
                    source_id=self.source_id,
                    source_type="local_md",
                    content_id=content_id,
                    title=title,
                    date=date,
                    body=body,
                    url=str(md_file),
                    metadata={"original_path": str(md_file)},
                )
            )

        return results
