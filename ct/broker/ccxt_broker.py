"""CCXT broker adapter for crypto exchanges."""

from __future__ import annotations

from datetime import datetime

from ct.broker.base import BaseBroker
from ct.types import Holding, OrderRequest, OrderResult, Portfolio


class CCXTBroker(BaseBroker):
    """Broker adapter for crypto via CCXT (Binance, etc.)."""

    def __init__(self, config: dict):
        import ccxt

        exchange_id = config.get("exchange", "binance")
        exchange_class = getattr(ccxt, exchange_id)
        self._exchange = exchange_class({
            "apiKey": config.get("api_key", ""),
            "secret": config.get("api_secret", ""),
            "options": {"defaultType": config.get("default_type", "spot")},
        })
        if config.get("sandbox", True):
            self._exchange.set_sandbox_mode(True)

    def get_price(self, ticker: str) -> float:
        t = self._exchange.fetch_ticker(ticker)
        return float(t.get("last", 0) or 0)

    def get_portfolio(self) -> Portfolio:
        balance = self._exchange.fetch_balance()
        holdings: list[Holding] = []

        for coin, amount in balance.get("total", {}).items():
            if not amount or amount <= 0 or coin in ("USDT", "BUSD", "USD"):
                continue
            symbol = f"{coin}/USDT"
            try:
                price = self.get_price(symbol)
            except Exception:
                price = 0
            holdings.append(Holding(
                ticker=symbol, quantity=int(amount), avg_cost=0,
                current_price=price, market_value=amount * price,
            ))

        cash = float(balance.get("total", {}).get("USDT", 0) or 0)
        total = sum(h.market_value for h in holdings) + cash
        return Portfolio(
            holdings=holdings, cash=cash, total_value=total,
            currency="USDT", as_of=datetime.now().isoformat(),
        )

    def submit_order(self, order: OrderRequest) -> OrderResult:
        try:
            side = order.side.lower()
            if order.order_type == "LIMIT" and order.limit_price:
                result = self._exchange.create_limit_order(
                    order.ticker, side, order.quantity, order.limit_price,
                )
            else:
                result = self._exchange.create_market_order(
                    order.ticker, side, order.quantity,
                )
            return OrderResult(
                order_id=result.get("id", ""),
                ticker=order.ticker, side=order.side,
                quantity=order.quantity, status=result.get("status", "submitted"),
                filled_quantity=int(result.get("filled", 0) or 0),
                filled_price=float(result.get("average", 0) or 0),
            )
        except Exception as e:
            return OrderResult(
                order_id="", ticker=order.ticker, side=order.side,
                quantity=order.quantity, status="rejected", message=str(e),
            )
