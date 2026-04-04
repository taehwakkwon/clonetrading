"""Naver Blog scraper."""

from __future__ import annotations

import re
from datetime import datetime

import requests
from bs4 import BeautifulSoup

from ct.ingest.base import BaseScraper, RawContent
from ct.ingest.registry import register


@register("naver_blog")
class NaverBlogScraper(BaseScraper):
    """Scrape posts from a Naver Blog."""

    BASE_URL = "https://blog.naver.com"

    def fetch_new(self, since: datetime) -> list[RawContent]:
        blog_id = self.config["blog_id"]
        max_posts = self.config.get("max_posts", 20)

        post_list = self._list_posts(blog_id, max_posts)
        results: list[RawContent] = []

        for post_info in post_list:
            post_date = post_info.get("date")
            if not post_date or post_date <= since:
                continue

            body = self._get_post_body(blog_id, post_info["log_no"])
            if not body:
                continue

            results.append(
                RawContent(
                    source_id=self.source_id,
                    source_type="naver_blog",
                    content_id=post_info["log_no"],
                    title=post_info.get("title", ""),
                    date=post_date,
                    body=body,
                    url=f"{self.BASE_URL}/{blog_id}/{post_info['log_no']}",
                )
            )

        return results

    def _list_posts(self, blog_id: str, max_count: int) -> list[dict]:
        """List recent posts using Naver blog's post list page."""
        posts: list[dict] = []
        page = 1

        while len(posts) < max_count:
            url = f"{self.BASE_URL}/PostList.naver"
            params = {
                "blogId": blog_id,
                "currentPage": page,
                "countPerPage": min(max_count - len(posts), 10),
            }
            headers = {"User-Agent": "Mozilla/5.0"}

            try:
                resp = requests.get(url, params=params, headers=headers, timeout=15)
                resp.raise_for_status()
            except requests.RequestException:
                break

            soup = BeautifulSoup(resp.text, "html.parser")

            # Extract post entries from the listing
            entries = soup.select("a[href*='logNo=']")
            if not entries:
                break

            for a_tag in entries:
                href = a_tag.get("href", "")
                match = re.search(r"logNo=(\d+)", href)
                if not match:
                    continue
                log_no = match.group(1)
                if any(p["log_no"] == log_no for p in posts):
                    continue

                title = a_tag.get_text(strip=True) or ""
                post_date = self._extract_date_from_listing(soup, log_no)

                posts.append(
                    {"log_no": log_no, "title": title, "date": post_date}
                )

                if len(posts) >= max_count:
                    break

            page += 1
            if page > 10:
                break

        return posts

    def _extract_date_from_listing(self, soup: BeautifulSoup, log_no: str) -> datetime | None:
        """Try to extract date for a post from listing page."""
        # Naver blog dates are often in spans near the post link
        for span in soup.select("span.date, span.se_publishDate"):
            text = span.get_text(strip=True)
            parsed = self._parse_date(text)
            if parsed:
                return parsed
        return datetime.now()

    def _parse_date(self, text: str) -> datetime | None:
        """Parse Korean date formats."""
        for fmt in ("%Y. %m. %d.", "%Y.%m.%d.", "%Y-%m-%d", "%Y. %m. %d. %H:%M"):
            try:
                return datetime.strptime(text.strip(), fmt)
            except ValueError:
                continue
        return None

    def _get_post_body(self, blog_id: str, log_no: str) -> str:
        """Fetch and extract post body text."""
        # Naver blog posts are in an iframe
        iframe_url = (
            f"{self.BASE_URL}/PostView.naver"
            f"?blogId={blog_id}&logNo={log_no}&redirect=Dlog&widgetTypeCall=true"
        )
        headers = {"User-Agent": "Mozilla/5.0"}

        try:
            resp = requests.get(iframe_url, headers=headers, timeout=15)
            resp.raise_for_status()
        except requests.RequestException:
            return ""

        soup = BeautifulSoup(resp.text, "html.parser")

        # Try different content selectors (Naver uses various editors)
        for selector in [
            "div.se-main-container",  # Smart Editor 3
            "div#postViewArea",  # Old editor
            "div.post-view",
            "div#content-area",
        ]:
            content = soup.select_one(selector)
            if content:
                # Remove scripts and styles
                for tag in content.select("script, style"):
                    tag.decompose()
                return content.get_text("\n", strip=True)

        return soup.get_text("\n", strip=True)[:5000]
