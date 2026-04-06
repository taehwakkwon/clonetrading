"""SQLite database scraper — reads live summaries from a local DB."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from ct.ingest.base import BaseScraper, RawContent
from ct.ingest.registry import register


@register("sqlite_db")
class SqliteDbScraper(BaseScraper):
    """Scraper that reads rows from a SQLite database table."""

    def __init__(self, source_config: dict, wiki_dir: Path):
        super().__init__(source_config, wiki_dir)
        db_path = source_config["db_path"]
        # Resolve relative paths from project root
        self.db_path = Path(db_path)
        if not self.db_path.is_absolute():
            self.db_path = wiki_dir.parent / db_path
        self.table = source_config.get("table", "live_summaries")

    def fetch_new(self, since: datetime) -> list[RawContent]:
        since_str = since.strftime("%Y-%m-%d")

        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT * FROM {self.table} WHERE created_date > ? ORDER BY created_date",
                (since_str,),
            )
            rows = cur.fetchall()
        finally:
            conn.close()

        items: list[RawContent] = []
        for row in rows:
            row_dict = dict(row)
            created = row_dict.get("created_date", "")
            try:
                dt = datetime.fromisoformat(created)
            except (ValueError, TypeError):
                dt = datetime.now()

            items.append(
                RawContent(
                    source_id=self.source_id,
                    source_type=self.source_type,
                    content_id=str(row_dict["id"]),
                    title=row_dict.get("title", ""),
                    date=dt,
                    body=row_dict.get("content", ""),
                    metadata={
                        "db_tags": row_dict.get("tags", "") or "",
                        "word_count": row_dict.get("word_count", 0),
                    },
                )
            )

        return items
