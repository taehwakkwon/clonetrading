"""Core data types for CloneTrading."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class OrderRequest:
    """A concrete order to send to the broker."""

    ticker: str
    side: str  # "BUY" or "SELL"
    quantity: int
    order_type: str = "MOC"  # "MOC", "LOC", "LIMIT"
    limit_price: float | None = None
    reason: str = ""


@dataclass
class OrderResult:
    """Result from a placed order."""

    order_id: str
    ticker: str
    side: str
    quantity: int
    status: str  # "submitted", "filled", "rejected", "cancelled"
    filled_quantity: int = 0
    filled_price: float = 0.0
    message: str = ""
    timestamp: str = ""


@dataclass
class Holding:
    """A single holding from the broker."""

    ticker: str
    quantity: int
    avg_cost: float
    current_price: float
    market_value: float
    pnl_pct: float = 0.0


@dataclass
class Portfolio:
    """Complete portfolio state from the broker."""

    holdings: list[Holding]
    cash: float
    total_value: float
    currency: str = "USD"
    as_of: str = ""


@dataclass
class FuturesPosition:
    """A single futures position."""

    symbol: str
    direction: str  # "long", "short"
    size: float
    entry_price: float
    current_price: float
    unrealized_pnl: float
    liquidation_price: float
    leverage: int
    margin: float


@dataclass
class FuturesSignal:
    """Signal for a futures trade."""

    direction: str  # "long", "short", "flat"
    size: float  # 0-1 fraction of portfolio
    entry: float
    tp: float
    sl: float
    leverage: int
    confidence: float
