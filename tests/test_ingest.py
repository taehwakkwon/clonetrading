"""Tests for the ingest module."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import frontmatter
import pytest

from ct.ingest.base import BaseScraper, RawContent


class TestRawContent:
    def test_to_markdown(self):
        rc = RawContent(
            source_id="test_src",
            source_type="youtube",
            content_id="abc123",
            title="Test Video",
            date=datetime(2026, 4, 1),
            body="This is the transcript.",
            url="https://youtube.com/watch?v=abc123",
        )
        md = rc.to_markdown()
        post = frontmatter.loads(md)

        assert post["source_id"] == "test_src"
        assert post["source_type"] == "youtube"
        assert post["content_id"] == "abc123"
        assert post["compiled"] is False
        assert "This is the transcript." in post.content

    def test_filename(self):
        rc = RawContent(
            source_id="x",
            source_type="youtube",
            content_id="abc123",
            title="t",
            date=datetime(2026, 4, 1),
            body="",
        )
        assert rc.filename() == "2026-04-01-abc123.md"

    def test_filename_long_id_truncated(self):
        rc = RawContent(
            source_id="x",
            source_type="youtube",
            content_id="a" * 100,
            title="t",
            date=datetime(2026, 1, 1),
            body="",
        )
        fname = rc.filename()
        assert len(fname) < 70


class DummyScraper(BaseScraper):
    """Test scraper that returns hardcoded content."""

    def __init__(self, source_config, wiki_dir, items=None):
        super().__init__(source_config, wiki_dir)
        self._items = items or []

    def fetch_new(self, since):
        return self._items


class TestBaseScraper:
    def test_run_saves_files(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        items = [
            RawContent(
                source_id="test",
                source_type="youtube",
                content_id="v1",
                title="Video 1",
                date=datetime(2026, 4, 1),
                body="Hello world",
            ),
        ]
        scraper = DummyScraper({"id": "test", "type": "youtube"}, wiki, items)
        saved = scraper.run(since=datetime(2020, 1, 1))

        assert len(saved) == 1
        assert saved[0].exists()
        post = frontmatter.load(saved[0])
        assert post["source_id"] == "test"
        assert "Hello world" in post.content

    def test_run_skips_existing(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        items = [
            RawContent(
                source_id="test",
                source_type="youtube",
                content_id="v1",
                title="Video 1",
                date=datetime(2026, 4, 1),
                body="Hello",
            ),
        ]
        scraper = DummyScraper({"id": "test", "type": "youtube"}, wiki, items)

        # First run saves
        saved1 = scraper.run(since=datetime(2020, 1, 1))
        assert len(saved1) == 1

        # Second run skips
        saved2 = scraper.run(since=datetime(2020, 1, 1))
        assert len(saved2) == 0

    def test_last_fetched_reads_dates(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        scraper = DummyScraper({"id": "test", "type": "youtube"}, wiki)

        # No files → default 2020
        assert scraper._last_fetched().year == 2020

        # Write a file with date
        raw_dir = wiki / "raw" / "test"
        raw_dir.mkdir(parents=True, exist_ok=True)
        rc = RawContent(
            source_id="test",
            source_type="youtube",
            content_id="v1",
            title="t",
            date=datetime(2026, 3, 15),
            body="x",
        )
        (raw_dir / "2026-03-15-v1.md").write_text(rc.to_markdown())

        last = scraper._last_fetched()
        assert last.year == 2026
        assert last.month == 3


class TestRegistry:
    def test_get_scraper_youtube(self, tmp_path):
        from ct.ingest.registry import get_scraper

        scraper = get_scraper({"id": "test", "type": "youtube", "channel_id": "UC123"}, tmp_path)
        assert scraper.__class__.__name__ == "YouTubeScraper"

    def test_get_scraper_naver(self, tmp_path):
        from ct.ingest.registry import get_scraper

        scraper = get_scraper({"id": "test", "type": "naver_blog", "blog_id": "xxx"}, tmp_path)
        assert scraper.__class__.__name__ == "NaverBlogScraper"

    def test_get_scraper_unknown_raises(self, tmp_path):
        from ct.ingest.registry import get_scraper

        with pytest.raises(ValueError, match="Unknown source type"):
            get_scraper({"id": "test", "type": "unknown"}, tmp_path)
