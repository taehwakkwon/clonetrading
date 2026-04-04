"""Base scraper interface and data types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import frontmatter


@dataclass
class RawContent:
    """A single piece of scraped content."""

    source_id: str
    source_type: str
    content_id: str
    title: str
    date: datetime
    body: str
    url: str = ""
    language: str = "ko"
    metadata: dict = field(default_factory=dict)

    def to_markdown(self) -> str:
        fm = {
            "source_id": self.source_id,
            "source_type": self.source_type,
            "content_id": self.content_id,
            "title": self.title,
            "date": self.date.strftime("%Y-%m-%d"),
            "url": self.url,
            "language": self.language,
            "compiled": False,
        }
        fm.update(self.metadata)
        post = frontmatter.Post(self.body, **fm)
        return frontmatter.dumps(post)

    def filename(self) -> str:
        date_str = self.date.strftime("%Y-%m-%d")
        safe_id = self.content_id.replace("/", "_")[:50]
        return f"{date_str}-{safe_id}.md"


class BaseScraper(ABC):
    """Abstract base for all content scrapers."""

    def __init__(self, source_config: dict, wiki_dir: Path):
        self.config = source_config
        self.source_id: str = source_config["id"]
        self.source_type: str = source_config["type"]
        self.raw_dir = wiki_dir / "raw" / self.source_id
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    def run(self, since: datetime | None = None) -> list[Path]:
        """Fetch new content and save to wiki/raw/. Returns paths of saved files."""
        if since is None:
            since = self._last_fetched()

        items = self.fetch_new(since)
        saved: list[Path] = []
        for item in items:
            path = self.raw_dir / item.filename()
            if path.exists():
                continue
            path.write_text(item.to_markdown(), encoding="utf-8")
            saved.append(path)
        return saved

    @abstractmethod
    def fetch_new(self, since: datetime) -> list[RawContent]:
        """Fetch content created after `since`."""

    def _last_fetched(self) -> datetime:
        """Find the most recent content date in raw dir."""
        latest = datetime(2020, 1, 1)
        for f in self.raw_dir.glob("*.md"):
            try:
                post = frontmatter.load(f)
                d = post.get("date")
                if isinstance(d, str):
                    d = datetime.fromisoformat(d)
                elif hasattr(d, "year"):
                    d = datetime(d.year, d.month, d.day)
                if d and d > latest:
                    latest = d
            except Exception:
                continue
        return latest
