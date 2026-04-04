"""Tests for Phase 3 ingest scrapers: Notion, TradingView, local_md."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import frontmatter
import pytest


class TestLocalMdScraper:
    def test_fetch_new_files(self, tmp_path):
        from ct.ingest.local_md import LocalMdScraper

        # Create source directory with md files
        src_dir = tmp_path / "notes"
        src_dir.mkdir()
        (src_dir / "trade-idea-1.md").write_text("# Buy AAPL\n\nEarnings look great.")
        (src_dir / "trade-idea-2.md").write_text("# Sell TSLA\n\nOvervalued.")

        wiki = tmp_path / "wiki"
        config = {"id": "local", "type": "local_md", "path": str(src_dir)}
        scraper = LocalMdScraper(config, wiki)

        items = scraper.fetch_new(since=datetime(2020, 1, 1))
        assert len(items) == 2
        assert any("AAPL" in item.body for item in items)

    def test_fetch_with_frontmatter(self, tmp_path):
        from ct.ingest.local_md import LocalMdScraper

        src_dir = tmp_path / "notes"
        src_dir.mkdir()
        post = frontmatter.Post("VIX is high, go defensive.", title="VIX Alert", date="2026-04-01")
        (src_dir / "vix-alert.md").write_text(frontmatter.dumps(post))

        wiki = tmp_path / "wiki"
        config = {"id": "local", "type": "local_md", "path": str(src_dir)}
        scraper = LocalMdScraper(config, wiki)

        items = scraper.fetch_new(since=datetime(2020, 1, 1))
        assert len(items) == 1
        assert items[0].title == "VIX Alert"

    def test_skip_old_files(self, tmp_path):
        from ct.ingest.local_md import LocalMdScraper
        import os

        src_dir = tmp_path / "notes"
        src_dir.mkdir()
        f = src_dir / "old.md"
        f.write_text("old content")
        # Set mtime to 2020
        os.utime(f, (datetime(2020, 1, 1).timestamp(), datetime(2020, 1, 1).timestamp()))

        wiki = tmp_path / "wiki"
        config = {"id": "local", "type": "local_md", "path": str(src_dir)}
        scraper = LocalMdScraper(config, wiki)

        items = scraper.fetch_new(since=datetime(2025, 1, 1))
        assert len(items) == 0

    def test_skip_hidden_files(self, tmp_path):
        from ct.ingest.local_md import LocalMdScraper

        src_dir = tmp_path / "notes"
        src_dir.mkdir()
        (src_dir / ".hidden.md").write_text("secret")
        hidden_dir = src_dir / ".obsidian"
        hidden_dir.mkdir()
        (hidden_dir / "config.md").write_text("config")

        wiki = tmp_path / "wiki"
        config = {"id": "local", "type": "local_md", "path": str(src_dir)}
        scraper = LocalMdScraper(config, wiki)

        items = scraper.fetch_new(since=datetime(2020, 1, 1))
        assert len(items) == 0

    def test_nonexistent_path_raises(self, tmp_path):
        from ct.ingest.local_md import LocalMdScraper

        wiki = tmp_path / "wiki"
        config = {"id": "local", "type": "local_md", "path": "/nonexistent/path"}
        scraper = LocalMdScraper(config, wiki)

        with pytest.raises(ValueError, match="존재하지 않습니다"):
            scraper.fetch_new(since=datetime(2020, 1, 1))

    def test_run_saves_to_wiki(self, tmp_path):
        from ct.ingest.local_md import LocalMdScraper

        src_dir = tmp_path / "notes"
        src_dir.mkdir()
        (src_dir / "idea.md").write_text("# Great idea\n\nBuy everything.")

        wiki = tmp_path / "wiki"
        config = {"id": "local", "type": "local_md", "path": str(src_dir)}
        scraper = LocalMdScraper(config, wiki)

        saved = scraper.run(since=datetime(2020, 1, 1))
        assert len(saved) == 1
        assert saved[0].exists()

        post = frontmatter.load(saved[0])
        assert post["source_type"] == "local_md"
        assert "Great idea" in post.content


class TestNotionScraper:
    def test_blocks_to_markdown(self, tmp_path):
        from ct.ingest.notion import NotionScraper

        config = {"id": "notion_test", "type": "notion", "page_id": "xxx"}
        scraper = NotionScraper(config, tmp_path)

        blocks = [
            {"type": "heading_1", "heading_1": {"rich_text": [{"plain_text": "Title", "annotations": {}}]}},
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Hello world", "annotations": {}}]}},
            {"type": "bulleted_list_item", "bulleted_list_item": {"rich_text": [{"plain_text": "Item 1", "annotations": {}}]}},
            {"type": "quote", "quote": {"rich_text": [{"plain_text": "Important quote", "annotations": {}}]}},
            {"type": "divider", "divider": {}},
            {"type": "code", "code": {"rich_text": [{"plain_text": "print('hi')", "annotations": {}}], "language": "python"}},
        ]

        md = scraper._blocks_to_markdown(blocks)
        assert "# Title" in md
        assert "Hello world" in md
        assert "- Item 1" in md
        assert "> Important quote" in md
        assert "---" in md
        assert "```python" in md

    def test_rich_text_annotations(self, tmp_path):
        from ct.ingest.notion import NotionScraper

        config = {"id": "n", "type": "notion", "page_id": "x"}
        scraper = NotionScraper(config, tmp_path)

        rich_text = [
            {"plain_text": "bold", "annotations": {"bold": True}},
            {"plain_text": " normal ", "annotations": {}},
            {"plain_text": "code", "annotations": {"code": True}},
        ]
        result = scraper._rich_text_to_str(rich_text)
        assert "**bold**" in result
        assert "`code`" in result

    def test_extract_title(self, tmp_path):
        from ct.ingest.notion import NotionScraper

        config = {"id": "n", "type": "notion", "page_id": "x"}
        scraper = NotionScraper(config, tmp_path)

        page = {
            "properties": {
                "Name": {
                    "type": "title",
                    "title": [{"plain_text": "My Page"}],
                }
            }
        }
        assert scraper._extract_title(page) == "My Page"

    def test_extract_title_untitled(self, tmp_path):
        from ct.ingest.notion import NotionScraper

        config = {"id": "n", "type": "notion", "page_id": "x"}
        scraper = NotionScraper(config, tmp_path)
        assert scraper._extract_title({"properties": {}}) == "Untitled"


class TestRegistryPhase3:
    def test_all_scrapers_registered(self, tmp_path):
        from ct.ingest.registry import get_scraper

        for stype, cls_name in [
            ("youtube", "YouTubeScraper"),
            ("naver_blog", "NaverBlogScraper"),
            ("notion", "NotionScraper"),
            ("tradingview", "TradingViewScraper"),
            ("local_md", "LocalMdScraper"),
        ]:
            config = {"id": "test", "type": stype}
            if stype == "youtube":
                config["channel_id"] = "UC123"
            elif stype == "naver_blog":
                config["blog_id"] = "xxx"
            elif stype == "notion":
                config["page_id"] = "xxx"
            elif stype == "tradingview":
                config["username"] = "xxx"
            elif stype == "local_md":
                config["path"] = str(tmp_path)

            scraper = get_scraper(config, tmp_path)
            assert scraper.__class__.__name__ == cls_name
