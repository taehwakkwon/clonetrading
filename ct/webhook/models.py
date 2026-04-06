"""Webhook data models."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum

from pydantic import BaseModel, Field


class AlertType(str, Enum):
    PULLBACK_50 = "pullback_50"
    VOLUME_SPIKE = "volume_spike"
    PATTERN_NIEUN = "pattern_nieun"
    PATTERN_GUN = "pattern_gun"
    TREND_CHANGE = "trend_change"
    LIQ_CASCADE_SHORT = "liq_cascade_short"
    LIQ_CASCADE_LONG = "liq_cascade_long"
    CASCADE_EXHAUSTION = "cascade_exhaustion"
    TP_HIT = "tp_hit"
    SL_HIT = "sl_hit"


class TVAlert(BaseModel):
    """Incoming TradingView alert payload."""

    alert: AlertType
    symbol: str
    price: float
    direction: str = "long"  # "long" or "short"
    timeframe: str = "1h"
    timestamp: datetime | None = None

    def to_vote_weight(self, base_weight: float = 0.3) -> float:
        """Convert alert type to a directional vote weight."""
        # Pattern alerts are stronger signals than volume
        # Weights calibrated by backtest PF:
        # liq_cascade_short PF=1.29, trend_change PF=1.42, pullback PF=1.19
        multipliers = {
            AlertType.LIQ_CASCADE_SHORT: 1.5,   # PF 1.29, strongest cascade signal
            AlertType.TREND_CHANGE: 1.5,
            AlertType.LIQ_CASCADE_LONG: 1.2,    # PF 1.27, only valid with MA50 support
            AlertType.PULLBACK_50: 1.2,
            AlertType.PATTERN_NIEUN: 1.0,
            AlertType.PATTERN_GUN: 1.0,
            AlertType.CASCADE_EXHAUSTION: 0.8,   # supplementary
            AlertType.VOLUME_SPIKE: 0.4,         # unreliable standalone
        }
        return base_weight * multipliers.get(self.alert, 1.0)


class WebhookEvent(BaseModel):
    """Stored webhook event record."""

    id: int | None = None
    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    alert_type: str
    symbol: str
    direction: str
    price: float
    timeframe: str
    processed: bool = False
    result: str = ""  # "executed", "rate_limited", "safety_blocked", "error"
    detail: str = ""
