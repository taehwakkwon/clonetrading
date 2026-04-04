"""Trade executor — converts signal positions into broker orders."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import frontmatter

from ct.broker.base import BaseBroker
from ct.broker.safety import TradeSafety
from ct.types import OrderRequest, OrderResult, Portfolio


@dataclass
class TradeReport:
    """Summary of a trade execution."""

    orders_submitted: list[OrderResult]
    orders_skipped: list[str]
    safety_warnings: list[str]
    dry_run: bool


class TradeExecutor:
    """Execute trades based on signal positions."""

    def __init__(self, broker: BaseBroker, safety: TradeSafety):
        self.broker = broker
        self.safety = safety

    def execute(
        self,
        target_positions: dict[str, float],
        dry_run: bool = False,
    ) -> TradeReport:
        """Calculate diff between target and current, generate and execute orders."""
        portfolio = self.broker.get_portfolio()
        orders = self._calculate_orders(target_positions, portfolio)

        if not orders:
            return TradeReport([], ["포지션 변경 불필요"], [], dry_run)

        # Safety check
        peak = getattr(self, "_peak_value", portfolio.total_value)
        passed, warnings, exposure = self.safety.check_all(orders, portfolio, peak)

        if not passed:
            return TradeReport([], [o.ticker for o in orders], warnings, dry_run)

        # Apply exposure multiplier
        if exposure < 1.0:
            for o in orders:
                o.quantity = max(1, int(o.quantity * exposure))

        if dry_run:
            results = [
                OrderResult(
                    order_id="DRY", ticker=o.ticker, side=o.side,
                    quantity=o.quantity, status="dry_run",
                    message=f"${o.quantity * (o.limit_price or 0):,.0f}",
                )
                for o in orders
            ]
            return TradeReport(results, [], warnings, dry_run=True)

        # Execute: sells first, then buys
        sells = [o for o in orders if o.side == "SELL"]
        buys = [o for o in orders if o.side == "BUY"]
        results = self.broker.submit_orders(sells) + self.broker.submit_orders(buys)

        return TradeReport(results, [], warnings, dry_run=False)

    def _calculate_orders(
        self, target: dict[str, float], portfolio: Portfolio
    ) -> list[OrderRequest]:
        """Convert target weights to concrete orders."""
        total_value = portfolio.total_value
        if total_value <= 0:
            return []

        # Current weights
        current: dict[str, float] = {}
        prices: dict[str, float] = {}
        for h in portfolio.holdings:
            current[h.ticker] = h.market_value / total_value
            prices[h.ticker] = h.current_price

        orders: list[OrderRequest] = []

        # Sell positions not in target or overweight
        for ticker in set(current) | set(target):
            cur_w = current.get(ticker, 0)
            tgt_w = target.get(ticker, 0)
            diff = tgt_w - cur_w

            # Skip small diffs (< 2% of portfolio)
            if abs(diff) < 0.02:
                continue

            price = prices.get(ticker) or self.broker.get_price(ticker)
            if price <= 0:
                continue
            prices[ticker] = price

            dollar_diff = diff * total_value
            quantity = int(abs(dollar_diff) / price)
            if quantity <= 0:
                continue

            orders.append(OrderRequest(
                ticker=ticker,
                side="BUY" if diff > 0 else "SELL",
                quantity=quantity,
                limit_price=price,
                reason="signal_rebalance",
            ))

        return orders


def load_latest_signal(wiki_dir: Path, market: str) -> dict[str, float] | None:
    """Load the most recent signal positions for a market."""
    signals_dir = wiki_dir / "signals"
    if not signals_dir.exists():
        return None

    pattern = f"*-{market}.md"
    files = sorted(signals_dir.glob(pattern), reverse=True)
    if not files:
        return None

    post = frontmatter.load(files[0])
    positions = post.get("positions")
    if isinstance(positions, dict):
        return {k: float(v) for k, v in positions.items()}
    return None
