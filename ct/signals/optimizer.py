"""Portfolio optimization — correlation-aware position sizing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
import yfinance as yf


@dataclass
class OptimizedPositions:
    """Result of portfolio optimization."""

    weights: dict[str, float]  # ticker -> weight (0-1, sums to 1)
    method: str
    metadata: dict  # correlation info, risk metrics, etc.


class PortfolioOptimizer:
    """Optimize position weights using historical return correlations."""

    MAX_SINGLE_WEIGHT = 0.35  # No single position > 35%
    MIN_WEIGHT = 0.02  # Drop positions below 2%

    def __init__(self, method: str = "risk_parity", lookback_days: int = 252):
        self.method = method
        self.lookback_days = lookback_days

    def optimize(
        self, raw_weights: dict[str, float], signal_scores: dict[str, float] | None = None
    ) -> OptimizedPositions:
        """Optimize weights from raw signal-aggregated weights.

        Args:
            raw_weights: {ticker: weight} from SignalAggregator (confidence-weighted)
            signal_scores: optional {ticker: score} to blend with optimization
        """
        if not raw_weights:
            return OptimizedPositions(weights={}, method=self.method, metadata={})

        tickers = list(raw_weights.keys())

        if len(tickers) == 1:
            return OptimizedPositions(
                weights={tickers[0]: 1.0}, method="single", metadata={}
            )

        # Fetch returns and compute covariance
        returns = self._fetch_returns(tickers)
        if returns is None or returns.shape[1] < 2:
            # Fallback to signal-weighted if data unavailable
            return OptimizedPositions(
                weights=self._normalize(raw_weights),
                method="signal_weighted",
                metadata={"reason": "insufficient_data"},
            )

        cov = returns.cov().values
        vols = returns.std().values
        corr = returns.corr().values
        mean_returns = returns.mean().values

        # Choose optimization method
        if self.method == "risk_parity":
            weights = self._risk_parity(cov, vols, tickers)
        elif self.method == "min_variance":
            weights = self._min_variance(cov, tickers)
        elif self.method == "signal_blend":
            weights = self._signal_blend(cov, vols, raw_weights, signal_scores, tickers)
        else:
            weights = self._normalize(raw_weights)

        # Apply constraints
        weights = self._apply_constraints(weights)

        # Compute portfolio risk metrics
        w_arr = np.array([weights.get(t, 0) for t in tickers])
        port_vol = float(np.sqrt(w_arr @ cov @ w_arr) * np.sqrt(252))
        avg_corr = float(np.mean(corr[np.triu_indices_from(corr, k=1)])) if len(tickers) > 1 else 0

        return OptimizedPositions(
            weights=weights,
            method=self.method,
            metadata={
                "portfolio_vol": round(port_vol, 4),
                "avg_correlation": round(avg_corr, 4),
                "n_assets": len(weights),
            },
        )

    def _fetch_returns(self, tickers: list[str]):
        """Fetch daily returns for tickers."""
        end = datetime.now()
        start = end - timedelta(days=self.lookback_days + 30)

        try:
            data = yf.download(
                tickers, start=start.strftime("%Y-%m-%d"),
                end=end.strftime("%Y-%m-%d"),
                auto_adjust=True, progress=False,
            )
        except Exception:
            return None

        if data.empty:
            return None

        # Handle single vs multi-ticker
        if len(tickers) == 1:
            prices = data[["Close"]] if "Close" in data.columns else data
            prices.columns = tickers
        else:
            prices = data["Close"] if "Close" in data.columns else data

        # Drop tickers with insufficient data
        min_obs = min(60, self.lookback_days // 2)
        prices = prices.dropna(axis=1, thresh=min_obs)

        if prices.empty or prices.shape[1] < 1:
            return None

        returns = prices.pct_change().dropna()
        return returns

    def _risk_parity(
        self, cov: np.ndarray, vols: np.ndarray, tickers: list[str]
    ) -> dict[str, float]:
        """Inverse-volatility weighting (simple risk parity)."""
        inv_vol = 1.0 / np.maximum(vols, 1e-8)
        raw = inv_vol / inv_vol.sum()
        return {t: float(w) for t, w in zip(tickers, raw)}

    def _min_variance(
        self, cov: np.ndarray, tickers: list[str]
    ) -> dict[str, float]:
        """Analytical minimum variance portfolio (long-only approximation)."""
        n = len(tickers)
        try:
            cov_inv = np.linalg.inv(cov + np.eye(n) * 1e-8)
        except np.linalg.LinAlgError:
            return {t: 1.0 / n for t in tickers}

        ones = np.ones(n)
        raw = cov_inv @ ones
        # Force long-only
        raw = np.maximum(raw, 0)
        total = raw.sum()
        if total <= 0:
            return {t: 1.0 / n for t in tickers}

        weights = raw / total
        return {t: float(w) for t, w in zip(tickers, weights)}

    def _signal_blend(
        self,
        cov: np.ndarray,
        vols: np.ndarray,
        raw_weights: dict[str, float],
        signal_scores: dict[str, float] | None,
        tickers: list[str],
    ) -> dict[str, float]:
        """Blend signal-based weights with risk parity (50/50)."""
        rp = self._risk_parity(cov, vols, tickers)

        signal_w = self._normalize(raw_weights)
        # Ensure all tickers present
        for t in tickers:
            signal_w.setdefault(t, 0)
            rp.setdefault(t, 0)

        # 50% signal + 50% risk parity
        blended = {}
        for t in tickers:
            s = signal_w.get(t, 0)
            r = rp.get(t, 0)
            # If signal scores available, tilt more toward signal for high-conviction
            if signal_scores and t in signal_scores:
                conviction = signal_scores[t]
                signal_weight = 0.3 + 0.4 * conviction  # 30-70% signal weight
            else:
                signal_weight = 0.5
            blended[t] = s * signal_weight + r * (1 - signal_weight)

        return self._normalize(blended)

    def _apply_constraints(self, weights: dict[str, float]) -> dict[str, float]:
        """Apply max weight and min weight constraints."""
        # Remove tiny positions
        weights = {t: w for t, w in weights.items() if w >= self.MIN_WEIGHT}
        if not weights:
            return weights

        # Normalize first
        weights = self._normalize(weights)

        # With N assets, max feasible cap is 1/N if all exceed it
        n = len(weights)
        effective_cap = max(self.MAX_SINGLE_WEIGHT, 1.0 / n)

        # Iteratively cap and redistribute
        for _ in range(10):
            excess = 0.0
            uncapped = []
            for t, w in weights.items():
                if w > effective_cap:
                    excess += w - effective_cap
                    weights[t] = effective_cap
                else:
                    uncapped.append(t)

            if excess <= 0 or not uncapped:
                break

            uncapped_total = sum(weights[t] for t in uncapped)
            if uncapped_total > 0:
                for t in uncapped:
                    weights[t] += excess * (weights[t] / uncapped_total)

        return self._normalize(weights)

    @staticmethod
    def _normalize(weights: dict[str, float]) -> dict[str, float]:
        total = sum(abs(v) for v in weights.values())
        if total <= 0:
            return weights
        return {t: round(v / total, 4) for t, v in weights.items() if v > 0}
