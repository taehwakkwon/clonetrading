"""Market state snapshot provider."""

from __future__ import annotations

from datetime import date
from pathlib import Path


class MarketStateProvider:
    """Fetch current market data for rule matching."""

    def __init__(self, market: str, config: dict, wiki_dir: Path | None = None, llm_config: dict | None = None):
        self.market = market
        self.config = config
        self.wiki_dir = wiki_dir
        self.llm_config = llm_config

    def snapshot(self) -> dict:
        """Get current market state as a dict."""
        if self.market == "us":
            return self._us_snapshot()
        elif self.market == "kr":
            return self._kr_snapshot()
        elif self.market == "crypto":
            return self._crypto_snapshot()
        else:
            raise ValueError(f"Unknown market: {self.market}")

    def _us_snapshot(self) -> dict:
        """US market snapshot via yfinance."""
        import yfinance as yf

        state: dict = {"market": "us", "date": date.today().isoformat()}

        # Fetch indices
        indices = self.config.get("indices", ["^VIX", "^GSPC"])
        for symbol in indices:
            try:
                ticker = yf.Ticker(symbol)
                hist = ticker.history(period="5d")
                if hist.empty:
                    continue
                name = symbol.replace("^", "")
                state[name] = round(hist["Close"].iloc[-1], 2)
                if len(hist) >= 2:
                    prev = hist["Close"].iloc[-2]
                    state[f"{name}_change"] = round(
                        (hist["Close"].iloc[-1] / prev - 1) * 100, 2
                    )
            except Exception:
                continue

        # Sector ETFs
        sector_etfs = self.config.get("sector_etfs", [])
        sector_data: dict[str, float] = {}
        for sym in sector_etfs:
            try:
                ticker = yf.Ticker(sym)
                hist = ticker.history(period="5d")
                if not hist.empty and len(hist) >= 2:
                    change = (hist["Close"].iloc[-1] / hist["Close"].iloc[-2] - 1) * 100
                    sector_data[sym] = round(change, 2)
            except Exception:
                continue
        state["sector_performance"] = sector_data

        # Benchmark
        benchmark = self.config.get("benchmark", "SPY")
        try:
            ticker = yf.Ticker(benchmark)
            hist = ticker.history(period="22d")
            if not hist.empty:
                state[f"{benchmark}_price"] = round(hist["Close"].iloc[-1], 2)
                state[f"{benchmark}_1m_return"] = round(
                    (hist["Close"].iloc[-1] / hist["Close"].iloc[0] - 1) * 100, 2
                )
        except Exception:
            pass

        return state

    def _kr_snapshot(self) -> dict:
        """Korean market snapshot. Placeholder for pykrx integration."""
        return {
            "market": "kr",
            "date": date.today().isoformat(),
            "note": "KR market data not yet implemented (Phase 3)",
        }

    def _crypto_snapshot(self) -> dict:
        """Crypto market snapshot via CCXT (Binance public API, no auth)."""
        import numpy as np

        state: dict = {"market": "crypto", "date": date.today().isoformat()}

        exchange = self._get_crypto_exchange()
        symbol = self.config.get("symbols", ["BTC/USDT:USDT"])[0]
        timeframe = self.config.get("timeframe", "4h")
        indicators = self.config.get("indicators", {})

        # Ticker: price, 24h change, volume
        try:
            ticker = exchange.fetch_ticker(symbol)
            state["price"] = ticker.get("last", 0)
            state["price_change_24h_pct"] = round(ticker.get("percentage", 0) or 0, 2)
            state["volume_24h"] = ticker.get("quoteVolume", 0)
            state["high_24h"] = ticker.get("high", 0)
            state["low_24h"] = ticker.get("low", 0)
        except Exception:
            pass

        # Funding rate
        try:
            funding = exchange.fetch_funding_rate(symbol)
            state["funding_rate"] = funding.get("fundingRate", 0)
        except Exception:
            state["funding_rate"] = None

        # Open interest
        try:
            oi = exchange.fetch_open_interest(symbol)
            state["open_interest"] = oi.get("openInterestAmount", 0)
        except Exception:
            state["open_interest"] = None

        # OHLCV for technical indicators
        regime_config = self.config.get("regime", {})
        ohlcv_limit = 1500 if regime_config.get("enabled", False) else 500
        try:
            ohlcv = exchange.fetch_ohlcv(symbol, timeframe, limit=ohlcv_limit)
            if ohlcv:
                closes = np.array([c[4] for c in ohlcv], dtype=float)

                # RSI
                rsi_period = indicators.get("rsi_period", 14)
                state["rsi_14"] = round(self._calc_rsi(closes, rsi_period), 2)

                # Moving averages
                for period in indicators.get("ma_periods", [25, 50, 200]):
                    if len(closes) >= period:
                        state[f"ma_{period}"] = round(float(np.mean(closes[-period:])), 2)

                # Bollinger Bands
                bb_period = indicators.get("bollinger_period", 20)
                if len(closes) >= bb_period:
                    bb_ma = float(np.mean(closes[-bb_period:]))
                    bb_std = float(np.std(closes[-bb_period:]))
                    state["bb_upper"] = round(bb_ma + 2 * bb_std, 2)
                    state["bb_middle"] = round(bb_ma, 2)
                    state["bb_lower"] = round(bb_ma - 2 * bb_std, 2)
        except Exception:
            pass

        # Regime detection (optional)
        if regime_config.get("enabled", False):
            try:
                from ct.signals.regime import RegimeDetector

                closes_arr = np.array([c[4] for c in ohlcv], dtype=float) if ohlcv else np.array([])
                highs_arr = np.array([c[2] for c in ohlcv], dtype=float) if ohlcv else None
                detector = RegimeDetector(
                    method=regime_config.get("method", "composite"),
                    config=regime_config,
                )
                regime = detector.detect(closes_arr, highs_arr)
                state["regime"] = {
                    "trend": regime.trend.value,
                    "confidence": regime.confidence,
                    "indicator": regime.indicator_name,
                    "values": regime.indicator_values,
                }
            except Exception:
                pass

        # Streamer directional bias (optional)
        if self.wiki_dir and self.llm_config:
            try:
                from ct.signals.direction_extractor import DirectionExtractor

                extractor = DirectionExtractor(self.wiki_dir, self.llm_config)
                bias = extractor.extract()
                if bias:
                    state["streamer_bias"] = {
                        "direction": bias.direction,
                        "confidence": bias.confidence,
                        "key_levels": bias.key_levels,
                        "entry_zone": bias.entry_zone,
                        "stop_loss": bias.stop_loss,
                        "take_profit": bias.take_profit,
                        "reasoning": bias.reasoning,
                        "source_date": bias.source_date,
                    }
            except Exception:
                pass

        return state

    def _get_crypto_exchange(self):
        """Create a CCXT exchange instance for data (public, no auth)."""
        import ccxt

        exchange_id = self.config.get("data_exchange", "binance")
        exchange_class = getattr(ccxt, exchange_id)
        exchange = exchange_class({"options": {"defaultType": "swap"}})
        return exchange

    @staticmethod
    def _calc_rsi(closes: "np.ndarray", period: int = 14) -> float:
        """Calculate RSI from a close price array."""
        import numpy as np

        if len(closes) < period + 1:
            return 50.0
        deltas = np.diff(closes)
        gains = np.where(deltas > 0, deltas, 0.0)
        losses = np.where(deltas < 0, -deltas, 0.0)

        avg_gain = float(np.mean(gains[-period:]))
        avg_loss = float(np.mean(losses[-period:]))

        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100.0 - (100.0 / (1.0 + rs))
