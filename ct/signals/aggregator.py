"""Aggregate matched rules into position targets."""

from __future__ import annotations

import re
from pathlib import Path

import frontmatter

from ct.signals.direction_extractor import DirectionBias
from ct.signals.rule_matcher import RuleMatch
from ct.types import FuturesSignal


class SignalAggregator:
    """Aggregate multiple rule matches into final position targets."""

    def __init__(self, wiki_dir: Path | None = None, optimize: str | None = None):
        self.wiki_dir = wiki_dir
        self.optimize_method = optimize

    def aggregate(self, matches: list[RuleMatch]) -> dict[str, float]:
        """Combine matched rules into target positions.

        Each rule's action is parsed for ticker mentions and weights.
        Rules are weighted by (confidence * match_score).

        If wiki_dir is set, applies rule interaction analysis
        (conflict resolution + complement boosting) before aggregation.
        If optimize is set, applies portfolio optimization.
        """
        if not matches:
            return {}

        # Apply rule interactions if wiki available
        if self.wiki_dir:
            matches = self._apply_interactions(matches)

        raw_positions: dict[str, float] = {}
        signal_scores: dict[str, float] = {}
        total_weight = 0.0

        for match in matches:
            weight = match.confidence * match.match_score
            positions = self._parse_action(match.action)
            for ticker, pos_weight in positions.items():
                raw_positions[ticker] = raw_positions.get(ticker, 0) + pos_weight * weight
                # Track best signal score per ticker
                signal_scores[ticker] = max(signal_scores.get(ticker, 0), weight)
            total_weight += weight

        if not raw_positions or total_weight == 0:
            return {}

        # Normalize to sum to 1.0
        total = sum(abs(v) for v in raw_positions.values())
        if total > 0:
            normalized = {t: round(v / total, 4) for t, v in raw_positions.items() if v > 0}
        else:
            return {}

        # Apply portfolio optimization if requested
        if self.optimize_method and normalized:
            from ct.signals.optimizer import PortfolioOptimizer

            optimizer = PortfolioOptimizer(method=self.optimize_method)
            result = optimizer.optimize(normalized, signal_scores)
            return result.weights

        return normalized

    def _apply_interactions(self, matches: list[RuleMatch]) -> list[RuleMatch]:
        """Apply rule interaction analysis: resolve conflicts, boost complements."""
        from ct.knowledge.rule_interactions import RuleInteractionDetector

        detector = RuleInteractionDetector(self.wiki_dir / "rules")
        if not detector.rules:
            return matches

        slugs = [m.rule_slug for m in matches]
        scores = {m.rule_slug: m.confidence * m.match_score for m in matches}

        # Resolve conflicts (remove lower-scored side)
        resolved = detector.resolve_conflicts(slugs, scores)

        # Boost complements (increase score when both fire)
        boosted = detector.boost_complements(resolved, scores)

        # Apply boosted scores back to matches
        result = []
        for m in matches:
            if m.rule_slug not in resolved:
                continue
            boost_ratio = boosted.get(m.rule_slug, 0) / max(scores.get(m.rule_slug, 1), 1e-8)
            result.append(
                RuleMatch(
                    rule_name=m.rule_name,
                    rule_slug=m.rule_slug,
                    condition=m.condition,
                    action=m.action,
                    confidence=min(m.confidence * boost_ratio, 1.0),
                    match_score=m.match_score,
                    reasoning=m.reasoning,
                )
            )
        return result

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


class FuturesSignalAggregator:
    """Aggregate futures rule matches + streamer bias into a single FuturesSignal."""

    def __init__(self, safety_config: dict | None = None):
        self.max_leverage = (safety_config or {}).get("max_leverage", 5)
        self.regime_vote_weight = (safety_config or {}).get("regime_vote_weight", 0.5)

    def aggregate(
        self,
        matches: list[RuleMatch],
        streamer_bias: DirectionBias | None = None,
        tv_alerts: list | None = None,
        tv_alert_weight: float = 0.3,
        regime: dict | None = None,
    ) -> FuturesSignal | None:
        """Combine matched rules, streamer bias, TV alerts, and regime into a futures signal.

        tv_alerts: list of TVAlert objects from TradingView webhook.
        tv_alert_weight: base weight for TV alert votes (default 0.3).
        regime: regime state dict with trend/confidence from RegimeDetector.
        """
        if not matches and not streamer_bias and not tv_alerts:
            return None

        # Direction voting: weighted by confidence * match_score
        long_score = 0.0
        short_score = 0.0
        flat_score = 0.0
        leverages: list[tuple[int, float]] = []  # (leverage, weight)
        entry_prices: list[float] = []
        tp_prices: list[float] = []
        sl_prices: list[float] = []

        for m in matches:
            weight = m.confidence * m.match_score
            # Determine direction from action text or rule frontmatter
            direction = self._extract_direction(m.action)
            if direction == "long":
                long_score += weight
            elif direction == "short":
                short_score += weight
            else:
                flat_score += weight

            # Parse numeric levels from action
            self._extract_levels(m.action, entry_prices, tp_prices, sl_prices)
            lev = self._extract_leverage(m.action)
            if lev > 0:
                leverages.append((lev, weight))

        # Add streamer bias as a strong vote
        if streamer_bias:
            bias_weight = streamer_bias.confidence
            if streamer_bias.direction == "long":
                long_score += bias_weight
            elif streamer_bias.direction == "short":
                short_score += bias_weight
            else:
                flat_score += bias_weight

            # Use streamer's levels as primary
            if streamer_bias.entry_zone:
                ep = self._parse_first_number(streamer_bias.entry_zone)
                if ep:
                    entry_prices.insert(0, ep)
            if streamer_bias.take_profit:
                tp = self._parse_first_number(streamer_bias.take_profit)
                if tp:
                    tp_prices.insert(0, tp)
            if streamer_bias.stop_loss:
                sl = self._parse_first_number(streamer_bias.stop_loss)
                if sl:
                    sl_prices.insert(0, sl)

        # Add TradingView alert votes
        for tv in tv_alerts or []:
            vote_weight = tv.to_vote_weight(tv_alert_weight)
            if tv.direction == "long":
                long_score += vote_weight
            elif tv.direction == "short":
                short_score += vote_weight

        # Regime directional vote
        if regime:
            trend = regime.get("trend", "neutral")
            regime_weight = regime.get("confidence", 0) * self.regime_vote_weight
            if trend == "bull":
                long_score += regime_weight
            elif trend == "bear":
                short_score += regime_weight

        # Decide direction
        total = long_score + short_score + flat_score
        if total == 0:
            return None

        if flat_score > long_score and flat_score > short_score:
            return FuturesSignal(
                direction="flat", size=0, entry=0, tp=0, sl=0,
                leverage=0, confidence=flat_score / total,
            )

        if long_score >= short_score:
            direction = "long"
            confidence = long_score / total
        else:
            direction = "short"
            confidence = short_score / total

        # Size: proportional to confidence
        size = min(confidence, 1.0)

        # Leverage: weighted average, capped
        if leverages:
            total_lw = sum(w for _, w in leverages)
            avg_lev = sum(l * w for l, w in leverages) / total_lw if total_lw else 1
            leverage = min(int(round(avg_lev)), self.max_leverage)
        else:
            leverage = min(2, self.max_leverage)  # default conservative

        # Price levels: use first (streamer-priority) or 0
        entry = entry_prices[0] if entry_prices else 0.0
        tp = tp_prices[0] if tp_prices else 0.0
        sl = sl_prices[0] if sl_prices else 0.0

        return FuturesSignal(
            direction=direction,
            size=round(size, 4),
            entry=entry,
            tp=tp,
            sl=sl,
            leverage=leverage,
            confidence=round(confidence, 4),
        )

    @staticmethod
    def _extract_direction(action: str) -> str:
        action_lower = action.lower()
        if any(w in action_lower for w in ("롱", "long", "매수", "buy")):
            return "long"
        if any(w in action_lower for w in ("숏", "short", "매도", "sell")):
            return "short"
        if any(w in action_lower for w in ("관망", "flat", "청산", "close")):
            return "flat"
        return "flat"

    @staticmethod
    def _extract_leverage(action: str) -> int:
        m = re.search(r"(\d+)\s*[xX배]", action)
        return int(m.group(1)) if m else 0

    @staticmethod
    def _extract_levels(
        action: str,
        entries: list[float],
        tps: list[float],
        sls: list[float],
    ) -> None:
        # entry_zone / take_profit / stop_loss patterns
        for pattern, target in [
            (r"진입.*?(\d[\d,.]+)", entries),
            (r"(?:목표|TP|tp).*?(\d[\d,.]+)", tps),
            (r"(?:손절|SL|sl|스탑).*?(\d[\d,.]+)", sls),
        ]:
            m = re.search(pattern, action)
            if m:
                try:
                    target.append(float(m.group(1).replace(",", "")))
                except ValueError:
                    pass

    @staticmethod
    def _parse_first_number(s: str) -> float | None:
        m = re.search(r"(\d[\d,.]+)", s)
        if m:
            try:
                return float(m.group(1).replace(",", ""))
            except ValueError:
                pass
        return None
