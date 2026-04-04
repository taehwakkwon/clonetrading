"""Verification tracker — checks past signals against actual market performance."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import frontmatter


@dataclass
class VerifyResult:
    """Result of verifying a single signal."""

    hits: int = 0
    misses: int = 0


class VerificationTracker:
    """Track past signal performance and update rule confidence."""

    def __init__(self, wiki_dir: Path, market_config: dict, lookback_days: int = 20):
        self.wiki_dir = wiki_dir
        self.signals_dir = wiki_dir / "signals"
        self.rules_dir = wiki_dir / "rules"
        self.market_config = market_config
        self.lookback_days = lookback_days

    def find_pending(self) -> list[Path]:
        """Find signals old enough to verify but not yet verified."""
        if not self.signals_dir.exists():
            return []

        cutoff = date.today() - timedelta(days=self.lookback_days)
        pending: list[Path] = []

        for f in sorted(self.signals_dir.glob("*.md")):
            try:
                post = frontmatter.load(f)
                if post.get("verified"):
                    continue
                sig_date = post.get("date")
                if isinstance(sig_date, str):
                    sig_date = date.fromisoformat(sig_date)
                if sig_date and sig_date <= cutoff:
                    pending.append(f)
            except Exception:
                continue

        return pending

    def verify_one(self, signal_path: Path) -> VerifyResult:
        """Verify a single signal against actual market performance."""
        post = frontmatter.load(signal_path)
        sig_date = post.get("date")
        if isinstance(sig_date, str):
            sig_date = date.fromisoformat(sig_date)

        market = post.get("market", "us")
        positions = post.get("positions", {})
        triggered_rules = post.get("triggered_rules", [])

        if not positions or not sig_date:
            return VerifyResult()

        # Get actual performance
        perf = self._get_performance(positions, market, sig_date)

        # Get benchmark performance
        mkt_cfg = self.market_config.get("markets", {}).get(market, {})
        benchmark = mkt_cfg.get("benchmark", "SPY")
        bench_perf = self._get_ticker_return(benchmark, sig_date)

        # Signal beat benchmark?
        signal_return = sum(
            weight * self._get_ticker_return(ticker, sig_date)
            for ticker, weight in positions.items()
        )
        is_hit = signal_return > bench_perf

        result = VerifyResult()

        # Update each triggered rule
        for rule_slug in triggered_rules:
            rule_path = self.rules_dir / f"{rule_slug}.md"
            if not rule_path.exists():
                continue

            if is_hit:
                result.hits += 1
                self._update_rule(rule_path, sig_date, "HIT", signal_return, bench_perf)
            else:
                result.misses += 1
                self._update_rule(rule_path, sig_date, "MISS", signal_return, bench_perf)

        # Mark signal as verified
        post["verified"] = True
        post["verified_date"] = date.today().isoformat()
        post["signal_return"] = round(signal_return, 4)
        post["benchmark_return"] = round(bench_perf, 4)
        post["result"] = "HIT" if is_hit else "MISS"
        signal_path.write_text(frontmatter.dumps(post), encoding="utf-8")

        return result

    def _get_ticker_return(self, ticker: str, start_date: date) -> float:
        """Get return of a ticker from start_date to now."""
        import yfinance as yf

        end = date.today()
        try:
            hist = yf.download(
                ticker, start=start_date.isoformat(),
                end=end.isoformat(), progress=False,
            )
            if hist.empty or len(hist) < 2:
                return 0.0
            return float((hist["Close"].iloc[-1] / hist["Close"].iloc[0]) - 1)
        except Exception:
            return 0.0

    def _get_performance(
        self, positions: dict[str, float], market: str, start_date: date
    ) -> dict[str, float]:
        """Get return for each position."""
        perf: dict[str, float] = {}
        for ticker in positions:
            perf[ticker] = self._get_ticker_return(ticker, start_date)
        return perf

    def _update_rule(
        self, rule_path: Path, sig_date: date,
        result: str, signal_ret: float, bench_ret: float,
    ) -> None:
        """Update rule's hit/miss counts and confidence."""
        post = frontmatter.load(rule_path)

        hit_count = post.get("hit_count", 0)
        miss_count = post.get("miss_count", 0)

        if result == "HIT":
            hit_count += 1
        else:
            miss_count += 1

        # Bayesian confidence: (hits + 1) / (hits + misses + 2)
        confidence = (hit_count + 1) / (hit_count + miss_count + 2)

        post["hit_count"] = hit_count
        post["miss_count"] = miss_count
        post["confidence"] = round(confidence, 4)
        post["last_verified"] = date.today().isoformat()

        # Deprecate low-confidence rules
        if confidence < 0.3 and (hit_count + miss_count) >= 5:
            post["status"] = "deprecated"

        # Append to verification history table
        excess = signal_ret - bench_ret
        row = f"| {sig_date} | {result} | {signal_ret:+.1%} vs {bench_ret:+.1%} | {excess:+.1%} |"
        body = post.content
        if "## 검증 이력" in body and "|---" in body:
            # Insert after last table row
            lines = body.split("\n")
            insert_idx = len(lines)
            for i, line in enumerate(lines):
                if line.startswith("|") and "---" not in line and "날짜" not in line:
                    insert_idx = i + 1
            lines.insert(insert_idx, row)
            post.content = "\n".join(lines)

        rule_path.write_text(frontmatter.dumps(post), encoding="utf-8")
