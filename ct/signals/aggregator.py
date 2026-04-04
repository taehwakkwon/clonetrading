"""Aggregate matched rules into position targets."""

from __future__ import annotations

import re
from pathlib import Path

import frontmatter

from ct.signals.rule_matcher import RuleMatch


class SignalAggregator:
    """Aggregate multiple rule matches into final position targets."""

    def aggregate(self, matches: list[RuleMatch]) -> dict[str, float]:
        """Combine matched rules into target positions.

        Each rule's action is parsed for ticker mentions and weights.
        Rules are weighted by (confidence * match_score).
        """
        raw_positions: dict[str, float] = {}
        total_weight = 0.0

        for match in matches:
            weight = match.confidence * match.match_score
            positions = self._parse_action(match.action)
            for ticker, pos_weight in positions.items():
                raw_positions[ticker] = raw_positions.get(ticker, 0) + pos_weight * weight
            total_weight += weight

        if not raw_positions or total_weight == 0:
            return {}

        # Normalize to sum to 1.0
        total = sum(abs(v) for v in raw_positions.values())
        if total > 0:
            return {t: round(v / total, 4) for t, v in raw_positions.items() if v > 0}
        return raw_positions

    def _parse_action(self, action: str) -> dict[str, float]:
        """Parse action text into ticker -> weight mapping.

        Handles patterns like:
        - "increase XLU,XLP,SHY" -> {XLU: 0.33, XLP: 0.33, SHY: 0.33}
        - "매수 AAPL 20%" -> {AAPL: 0.20}
        - "reduce_equity_to 40%, increase XLU" -> {XLU: 1.0}
        """
        positions: dict[str, float] = {}

        # Find ticker symbols (2-5 uppercase letters)
        tickers = re.findall(r"\b([A-Z]{2,5})\b", action)
        # Filter out common non-ticker words
        skip = {"ETF", "VIX", "USD", "KRW", "BTC", "ETH", "THE", "AND", "FOR"}
        tickers = [t for t in tickers if t not in skip]

        if not tickers:
            return positions

        # Try to find explicit percentages
        for ticker in tickers:
            pattern = rf"{ticker}\s*[\:\=]?\s*(\d+(?:\.\d+)?)\s*%"
            match = re.search(pattern, action)
            if match:
                positions[ticker] = float(match.group(1)) / 100
            else:
                # Equal weight among mentioned tickers
                positions[ticker] = 1.0 / len(tickers)

        return positions

    def save_signal(
        self,
        path: Path,
        market: str,
        matches: list[RuleMatch],
        positions: dict[str, float],
    ) -> None:
        """Save signal to a markdown file."""
        path.parent.mkdir(parents=True, exist_ok=True)

        meta = {
            "date": __import__("datetime").date.today().isoformat(),
            "market": market,
            "triggered_rules": [m.rule_slug for m in matches],
            "positions": positions,
        }

        body_lines = ["## Triggered Rules\n"]
        for m in matches:
            body_lines.append(
                f"### {m.rule_name}\n"
                f"- **Condition**: {m.condition}\n"
                f"- **Action**: {m.action}\n"
                f"- **Confidence**: {m.confidence:.2f}\n"
                f"- **Match Score**: {m.match_score:.2f}\n"
                f"- **Reasoning**: {m.reasoning}\n"
            )

        body_lines.append("## Positions\n")
        for ticker, weight in sorted(positions.items(), key=lambda x: -x[1]):
            body_lines.append(f"- {ticker}: {weight:.1%}")

        post = frontmatter.Post("\n".join(body_lines), **meta)
        path.write_text(frontmatter.dumps(post), encoding="utf-8")
