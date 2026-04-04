"""Telegram notification sender."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import frontmatter
import requests


class TelegramNotifier:
    """Send notifications via Telegram bot."""

    def __init__(self, bot_token: str | None = None, chat_id: str | None = None):
        self.bot_token = bot_token or os.environ.get("CT_TELEGRAM_BOT_TOKEN", "")
        self.chat_id = chat_id or os.environ.get("CT_TELEGRAM_CHAT_ID", "")

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send(self, message: str) -> bool:
        """Send a message. Returns True on success."""
        if not self.enabled:
            return False
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={"chat_id": self.chat_id, "text": message, "parse_mode": "Markdown"},
                timeout=10,
            )
            return resp.ok
        except Exception:
            return False

    def notify_signal(self, signal_path: Path) -> bool:
        """Send notification about a new signal."""
        post = frontmatter.load(signal_path)
        market = post.get("market", "?").upper()
        rules = post.get("triggered_rules", [])
        positions = post.get("positions", {})

        lines = [f"📡 *CT Signal — {market}* ({date.today()})", ""]
        lines.append(f"발동 규칙 {len(rules)}개:")
        for r in rules[:5]:
            lines.append(f"  • {r}")
        lines.append("")
        lines.append("포지션:")
        for ticker, weight in sorted(positions.items(), key=lambda x: -x[1])[:10]:
            lines.append(f"  {ticker}: {weight:.1%}")

        return self.send("\n".join(lines))

    def notify_trade(self, results: list, dry_run: bool = False) -> bool:
        """Send notification about trade execution."""
        prefix = "🧪 DRY RUN" if dry_run else "💰 매매 실행"
        lines = [f"{prefix} ({date.today()})", ""]

        for r in results:
            icon = "✅" if r.status in ("filled", "submitted", "dry_run") else "❌"
            lines.append(f"{icon} {r.side} {r.ticker} x{r.quantity} — {r.status}")

        return self.send("\n".join(lines))

    def notify_verify(self, hits: int, misses: int) -> bool:
        """Send verification results."""
        total = hits + misses
        if total == 0:
            return True
        rate = hits / total
        return self.send(
            f"📊 *검증 결과* ({date.today()})\n\n"
            f"HIT: {hits} / MISS: {misses}\n"
            f"적중률: {rate:.0%}"
        )

    def morning_report(self, wiki_dir: Path) -> bool:
        """Send daily morning briefing."""
        rules_dir = wiki_dir / "rules"
        signals_dir = wiki_dir / "signals"

        # Count active rules
        active = 0
        top_rules: list[tuple[str, float]] = []
        if rules_dir.exists():
            for f in rules_dir.glob("*.md"):
                try:
                    post = frontmatter.load(f)
                    if post.get("status") != "deprecated":
                        active += 1
                        top_rules.append((post.get("name", f.stem), post.get("confidence", 0.5)))
                except Exception:
                    continue

        top_rules.sort(key=lambda x: -x[1])

        # Recent signals
        recent_signals: list[str] = []
        if signals_dir.exists():
            for f in sorted(signals_dir.glob("*.md"), reverse=True)[:3]:
                try:
                    post = frontmatter.load(f)
                    d = post.get("date", "?")
                    m = post.get("market", "?").upper()
                    n = len(post.get("triggered_rules", []))
                    recent_signals.append(f"  {d} {m}: {n}개 규칙")
                except Exception:
                    continue

        lines = [f"☀️ *CT 모닝 리포트* ({date.today()})", ""]
        lines.append(f"활성 규칙: {active}개")
        if top_rules:
            lines.append("Top 규칙:")
            for name, conf in top_rules[:5]:
                lines.append(f"  • {name} ({conf:.0%})")
        lines.append("")
        if recent_signals:
            lines.append("최근 신호:")
            lines.extend(recent_signals)

        return self.send("\n".join(lines))
