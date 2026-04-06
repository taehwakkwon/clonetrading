"""Trade executor — converts signal positions into broker orders."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import frontmatter

from ct.broker.base import BaseBroker
from ct.broker.safety import FuturesTradeSafety, TradeSafety
from ct.types import FuturesSignal, OrderRequest, OrderResult, Portfolio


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


def load_latest_futures_signal(wiki_dir: Path) -> FuturesSignal | None:
    """Load the most recent crypto futures signal."""
    signals_dir = wiki_dir / "signals"
    if not signals_dir.exists():
        return None

    files = sorted(signals_dir.glob("*-crypto.md"), reverse=True)
    if not files:
        return None

    post = frontmatter.load(files[0])
    fs = post.get("futures_signal")
    if not isinstance(fs, dict):
        return None

    return FuturesSignal(
        direction=fs.get("direction", "flat"),
        size=float(fs.get("size", 0)),
        entry=float(fs.get("entry", 0)),
        tp=float(fs.get("tp", 0)),
        sl=float(fs.get("sl", 0)),
        leverage=int(fs.get("leverage", 1)),
        confidence=float(fs.get("confidence", 0)),
    )


class FuturesTradeExecutor:
    """Execute futures trades based on FuturesSignal."""

    def __init__(self, broker, safety: FuturesTradeSafety):
        from ct.broker.ccxt_broker import CCXTFuturesBroker

        self.broker: CCXTFuturesBroker = broker
        self.safety = safety

    def execute(
        self,
        signal: FuturesSignal,
        symbol: str = "BTC/USDT:USDT",
        dry_run: bool = False,
    ) -> TradeReport:
        """Execute a futures trade from signal."""
        if signal.direction == "flat":
            return self._close_existing(symbol, dry_run)

        portfolio = self.broker.get_portfolio()
        current_price = self.broker.get_price(symbol)
        peak = getattr(self, "_peak_value", portfolio.total_value)

        # Safety check
        passed, warnings, exposure = self.safety.check(
            signal, portfolio.total_value, peak, current_price,
        )

        if not passed:
            return TradeReport([], [f"{symbol} safety rejected"], warnings, dry_run)

        # Apply exposure multiplier to size
        effective_size = signal.size * exposure

        # Calculate contract size (in base currency units)
        margin = portfolio.total_value * effective_size
        notional = margin * signal.leverage
        contract_size = notional / current_price if current_price else 0

        if contract_size <= 0:
            return TradeReport([], ["계산된 포지션 크기 0"], warnings, dry_run)

        # Check current positions
        positions = self.broker.get_positions()
        current_pos = next((p for p in positions if p.symbol == symbol), None)

        # Skip if already in same direction (avoid duplicate entries)
        if current_pos and current_pos.direction == signal.direction:
            return TradeReport(
                [], [f"이미 {current_pos.direction} 포지션 보유 중 — 스킵"], warnings, dry_run,
            )

        if dry_run:
            action = "OPEN" if not current_pos else "FLIP"
            results = [OrderResult(
                order_id="DRY",
                ticker=symbol,
                side=signal.direction.upper(),
                quantity=int(contract_size),
                status="dry_run",
                message=(
                    f"{action} {signal.direction} {contract_size:.4f} "
                    f"@{current_price:,.0f} lev={signal.leverage}x "
                    f"TP={signal.tp:,.0f} SL={signal.sl:,.0f} "
                    f"margin=${margin:,.0f}"
                ),
            )]
            return TradeReport(results, [], warnings, dry_run=True)

        # Live execution
        results: list[OrderResult] = []

        # If existing position in opposite direction, close first
        if current_pos and current_pos.direction != signal.direction:
            close_result = self.broker.close_position(symbol)
            if close_result:
                results.append(close_result)

        # Open new position
        open_result = self.broker.open_position(
            symbol=symbol,
            direction=signal.direction,
            size=contract_size,
            leverage=signal.leverage,
            tp=signal.tp or None,
            sl=signal.sl or None,
        )
        results.append(open_result)

        return TradeReport(results, [], warnings, dry_run=False)

    def _close_existing(self, symbol: str, dry_run: bool) -> TradeReport:
        """Close any existing position (flat signal)."""
        positions = self.broker.get_positions()
        current_pos = next((p for p in positions if p.symbol == symbol), None)

        if not current_pos:
            return TradeReport([], ["포지션 없음, 청산 불필요"], [], dry_run)

        if dry_run:
            results = [OrderResult(
                order_id="DRY",
                ticker=symbol,
                side="CLOSE",
                quantity=int(current_pos.size),
                status="dry_run",
                message=f"CLOSE {current_pos.direction} {current_pos.size:.4f}",
            )]
            return TradeReport(results, [], [], dry_run=True)

        close_result = self.broker.close_position(symbol)
        results = [close_result] if close_result else []
        return TradeReport(results, [], [], dry_run=False)
