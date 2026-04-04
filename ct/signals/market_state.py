"""Market state snapshot provider."""

from __future__ import annotations

from datetime import date


class MarketStateProvider:
    """Fetch current market data for rule matching."""

    def __init__(self, market: str, config: dict):
        self.market = market
        self.config = config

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
        """Crypto market snapshot. Placeholder for CCXT integration."""
        return {
            "market": "crypto",
            "date": date.today().isoformat(),
            "note": "Crypto market data not yet implemented (Phase 3)",
        }
