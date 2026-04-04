"""Notion page scraper via official API."""

from __future__ import annotations

import os
from datetime import datetime

import requests

from ct.ingest.base import BaseScraper, RawContent
from ct.ingest.registry import register


@register("notion")
class NotionScraper(BaseScraper):
    """Scrape pages from a Notion database or page tree."""

    API_BASE = "https://api.notion.com/v1"
    API_VERSION = "2022-06-28"

    def __init__(self, source_config: dict, wiki_dir):
        super().__init__(source_config, wiki_dir)
        self.token = source_config.get("token") or os.environ.get("NOTION_API_KEY", "")
        self.page_id = source_config.get("page_id", "")
        self.database_id = source_config.get("database_id", "")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": self.API_VERSION,
            "Content-Type": "application/json",
        }

    def fetch_new(self, since: datetime) -> list[RawContent]:
        if not self.token:
            raise ValueError("NOTION_API_KEY가 설정되지 않았습니다")

        if self.database_id:
            return self._fetch_from_database(since)
        elif self.page_id:
            return self._fetch_single_page(self.page_id, since)
        return []

    def _fetch_from_database(self, since: datetime) -> list[RawContent]:
        """Query a Notion database for pages modified after `since`."""
        url = f"{self.API_BASE}/databases/{self.database_id}/query"
        body: dict = {
            "filter": {
                "timestamp": "last_edited_time",
                "last_edited_time": {"after": since.isoformat()},
            },
            "sorts": [{"timestamp": "last_edited_time", "direction": "descending"}],
            "page_size": self.config.get("max_pages", 20),
        }

        resp = requests.post(url, headers=self._headers(), json=body, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        results: list[RawContent] = []
        for page in data.get("results", []):
            page_id = page["id"]
            content = self._fetch_single_page(page_id, since=datetime(2000, 1, 1))
            results.extend(content)

        return results

    def _fetch_single_page(self, page_id: str, since: datetime) -> list[RawContent]:
        """Fetch a single page's content as blocks → markdown."""
        # Get page metadata
        url = f"{self.API_BASE}/pages/{page_id}"
        resp = requests.get(url, headers=self._headers(), timeout=30)
        resp.raise_for_status()
        page = resp.json()

        last_edited = page.get("last_edited_time", "")
        if last_edited:
            edit_dt = datetime.fromisoformat(last_edited.replace("Z", "+00:00")).replace(tzinfo=None)
            if edit_dt <= since:
                return []

        title = self._extract_title(page)
        created = page.get("created_time", "")
        created_dt = datetime.fromisoformat(created.replace("Z", "+00:00")).replace(tzinfo=None) if created else datetime.now()

        # Get blocks (content)
        blocks = self._get_blocks(page_id)
        body = self._blocks_to_markdown(blocks)

        if not body.strip():
            return []

        return [
            RawContent(
                source_id=self.source_id,
                source_type="notion",
                content_id=page_id.replace("-", ""),
                title=title,
                date=created_dt,
                body=body,
                url=page.get("url", ""),
            )
        ]

    def _get_blocks(self, block_id: str) -> list[dict]:
        """Recursively fetch all blocks of a page."""
        url = f"{self.API_BASE}/blocks/{block_id}/children"
        blocks: list[dict] = []
        cursor = None

        while True:
            params: dict = {"page_size": 100}
            if cursor:
                params["start_cursor"] = cursor
            resp = requests.get(url, headers=self._headers(), params=params, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            blocks.extend(data.get("results", []))
            if not data.get("has_more"):
                break
            cursor = data.get("next_cursor")

        return blocks

    def _blocks_to_markdown(self, blocks: list[dict]) -> str:
        """Convert Notion blocks to markdown text."""
        lines: list[str] = []
        for block in blocks:
            btype = block.get("type", "")
            bdata = block.get(btype, {})

            if btype in ("paragraph", "quote", "callout"):
                text = self._rich_text_to_str(bdata.get("rich_text", []))
                if btype == "quote":
                    text = f"> {text}"
                lines.append(text)

            elif btype.startswith("heading_"):
                level = int(btype[-1])
                text = self._rich_text_to_str(bdata.get("rich_text", []))
                lines.append(f"{'#' * level} {text}")

            elif btype == "bulleted_list_item":
                text = self._rich_text_to_str(bdata.get("rich_text", []))
                lines.append(f"- {text}")

            elif btype == "numbered_list_item":
                text = self._rich_text_to_str(bdata.get("rich_text", []))
                lines.append(f"1. {text}")

            elif btype == "code":
                text = self._rich_text_to_str(bdata.get("rich_text", []))
                lang = bdata.get("language", "")
                lines.append(f"```{lang}\n{text}\n```")

            elif btype == "divider":
                lines.append("---")

            elif btype == "toggle":
                text = self._rich_text_to_str(bdata.get("rich_text", []))
                lines.append(f"<details><summary>{text}</summary></details>")

            lines.append("")

        return "\n".join(lines)

    def _rich_text_to_str(self, rich_text: list[dict]) -> str:
        parts: list[str] = []
        for rt in rich_text:
            text = rt.get("plain_text", "")
            annotations = rt.get("annotations", {})
            if annotations.get("bold"):
                text = f"**{text}**"
            if annotations.get("italic"):
                text = f"*{text}*"
            if annotations.get("code"):
                text = f"`{text}`"
            parts.append(text)
        return "".join(parts)

    def _extract_title(self, page: dict) -> str:
        props = page.get("properties", {})
        for prop in props.values():
            if prop.get("type") == "title":
                title_items = prop.get("title", [])
                return "".join(t.get("plain_text", "") for t in title_items)
        return "Untitled"
