"""TradingView ideas/blog scraper."""

from __future__ import annotations

import re
from datetime import datetime

import requests
from bs4 import BeautifulSoup

from ct.ingest.base import BaseScraper, RawContent
from ct.ingest.registry import register


@register("tradingview")
class TradingViewScraper(BaseScraper):
    """Scrape published ideas from a TradingView user profile."""

    BASE_URL = "https://www.tradingview.com"

    def fetch_new(self, since: datetime) -> list[RawContent]:
        username = self.config.get("username", "")
        max_ideas = self.config.get("max_ideas", 20)

        if not username:
            raise ValueError("TradingView username이 설정되지 않았습니다")

        ideas = self._list_ideas(username, max_ideas)
        results: list[RawContent] = []

        for idea in ideas:
            if idea["date"] <= since:
                continue

            body = self._get_idea_body(idea["url"])
            if not body:
                continue

            results.append(
                RawContent(
                    source_id=self.source_id,
                    source_type="tradingview",
                    content_id=idea["id"],
                    title=idea["title"],
                    date=idea["date"],
                    body=body,
                    url=idea["url"],
                    language=self.config.get("language", "en"),
                    metadata={"symbol": idea.get("symbol", "")},
                )
            )

        return results

    def _list_ideas(self, username: str, max_count: int) -> list[dict]:
        """List recent ideas from user's profile page."""
        url = f"{self.BASE_URL}/u/{username}/"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }

        try:
            resp = requests.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
        except requests.RequestException:
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        ideas: list[dict] = []

        # TradingView ideas are in article cards
        for article in soup.select("article, div[class*='idea'], a[href*='/chart/']"):
            link = article.find("a", href=True)
            if not link:
                continue

            href = link.get("href", "")
            if "/chart/" not in href and "/ideas/" not in href:
                continue

            idea_url = href if href.startswith("http") else f"{self.BASE_URL}{href}"
            idea_id = href.rstrip("/").split("/")[-1]

            title_el = article.find(["h2", "h3", "span"])
            title = title_el.get_text(strip=True) if title_el else idea_id

            # Try to find date
            time_el = article.find("time")
            if time_el and time_el.get("datetime"):
                try:
                    idea_date = datetime.fromisoformat(time_el["datetime"].replace("Z", "+00:00")).replace(tzinfo=None)
                except ValueError:
                    idea_date = datetime.now()
            else:
                idea_date = datetime.now()

            # Try to find symbol
            symbol = ""
            symbol_el = article.find(string=re.compile(r"^[A-Z]{1,5}$"))
            if symbol_el:
                symbol = symbol_el.strip()

            ideas.append({
                "id": idea_id,
                "title": title,
                "url": idea_url,
                "date": idea_date,
                "symbol": symbol,
            })

            if len(ideas) >= max_count:
                break

        return ideas

    def _get_idea_body(self, url: str) -> str:
        """Fetch and extract the body text of a single idea."""
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }

        try:
            resp = requests.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
        except requests.RequestException:
            return ""

        soup = BeautifulSoup(resp.text, "html.parser")

        # Try various content selectors
        for selector in [
            "div[class*='body']",
            "div[class*='content']",
            "div[class*='description']",
            "article",
        ]:
            content = soup.select_one(selector)
            if content and len(content.get_text(strip=True)) > 50:
                for tag in content.select("script, style, nav"):
                    tag.decompose()
                return content.get_text("\n", strip=True)

        return ""
