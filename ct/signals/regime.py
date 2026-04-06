"""Market regime detection for strategy switching.

Rule-based regime indicators. No ML/HMM — pure price action.
Backtest validation: Price>MA200 and Composite achieved 6/6 alpha
across BTC, ETH, SOL, XRP, DOGE, PEPE (see data/regime_backtest_report.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import numpy as np


class Trend(str, Enum):
    BULL = "bull"
    BEAR = "bear"
    NEUTRAL = "neutral"


@dataclass
class RegimeState:
    """Current market regime assessment."""

    trend: Trend
    confidence: float  # 0-1
    indicator_name: str
    indicator_values: dict = field(default_factory=dict)


class RegimeDetector:
    """Detect market regime from price arrays.

    Methods:
      - ath_20pct: Bull if within 20% of all-time high
      - return_60d: Bull if 60-bar return > 0
      - price_above_ma200: Bull if close > SMA(200)
      - composite: 2/3 majority vote of above three
    """

    INDICATORS = {
        "ath_20pct": "_detect_ath",
        "return_60d": "_detect_return60",
        "price_above_ma200": "_detect_ma200",
        "composite": "_detect_composite",
    }

    def __init__(self, method: str = "composite", config: dict | None = None):
        self.method = method
        self.config = config or {}
        if method not in self.INDICATORS:
            raise ValueError(f"Unknown regime method: {method}. Choose from {list(self.INDICATORS)}")

    def detect(self, closes: np.ndarray, highs: np.ndarray | None = None) -> RegimeState:
        """Detect current regime from price arrays (most recent last)."""
        fn = getattr(self, self.INDICATORS[self.method])
        return fn(closes, highs)

    def _detect_ath(self, closes: np.ndarray, highs: np.ndarray | None) -> RegimeState:
        threshold = self.config.get("ath_threshold", 0.20)
        prices = highs if highs is not None else closes
        ath = float(np.maximum.accumulate(prices).max())
        current = float(closes[-1])
        distance = (ath - current) / ath
        is_bull = distance <= threshold
        return RegimeState(
            trend=Trend.BULL if is_bull else Trend.BEAR,
            confidence=round(1.0 - min(distance / threshold, 1.0) if is_bull else min(distance / threshold, 1.0), 4),
            indicator_name="ath_20pct",
            indicator_values={"ath": round(ath, 2), "distance_pct": round(-distance * 100, 2)},
        )

    def _detect_return60(self, closes: np.ndarray, highs: np.ndarray | None) -> RegimeState:
        lookback = self.config.get("return_lookback", 60)
        if len(closes) < lookback + 1:
            return RegimeState(trend=Trend.NEUTRAL, confidence=0.0, indicator_name="return_60d")
        ret = (float(closes[-1]) / float(closes[-lookback - 1]) - 1) * 100
        is_bull = ret > 0
        return RegimeState(
            trend=Trend.BULL if is_bull else Trend.BEAR,
            confidence=round(min(abs(ret) / 20, 1.0), 4),
            indicator_name="return_60d",
            indicator_values={"return_60d_pct": round(ret, 2)},
        )

    def _detect_ma200(self, closes: np.ndarray, highs: np.ndarray | None) -> RegimeState:
        period = self.config.get("ma_period", 200)
        if len(closes) < period:
            return RegimeState(trend=Trend.NEUTRAL, confidence=0.0, indicator_name="price_above_ma200")
        ma = float(np.mean(closes[-period:]))
        current = float(closes[-1])
        pct = (current - ma) / ma * 100
        return RegimeState(
            trend=Trend.BULL if current > ma else Trend.BEAR,
            confidence=round(min(abs(pct) / 10, 1.0), 4),
            indicator_name="price_above_ma200",
            indicator_values={"ma200": round(ma, 2), "pct_from_ma200": round(pct, 2)},
        )

    def _detect_composite(self, closes: np.ndarray, highs: np.ndarray | None) -> RegimeState:
        sub = [
            self._detect_ath(closes, highs),
            self._detect_return60(closes, highs),
            self._detect_ma200(closes, highs),
        ]
        bull_votes = sum(1 for r in sub if r.trend == Trend.BULL)
        avg_conf = sum(r.confidence for r in sub) / len(sub)
        values = {}
        for r in sub:
            values.update(r.indicator_values)
        return RegimeState(
            trend=Trend.BULL if bull_votes >= 2 else Trend.BEAR,
            confidence=round(avg_conf, 4),
            indicator_name="composite",
            indicator_values=values,
        )
