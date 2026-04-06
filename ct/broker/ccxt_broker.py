"""CCXT broker adapters for crypto exchanges (spot + futures)."""

from __future__ import annotations

import os
from datetime import datetime

from ct.broker.base import BaseBroker
from ct.types import FuturesPosition, Holding, OrderRequest, OrderResult, Portfolio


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


class CCXTFuturesBroker(BaseBroker):
    """Broker adapter for crypto USDT-M futures via CCXT (OKX default)."""

    def __init__(self, config: dict):
        import ccxt

        exchange_id = config.get("exec_exchange", "okx")
        exchange_class = getattr(ccxt, exchange_id)
        self._exchange = exchange_class({
            "apiKey": os.environ.get("CT_OKX_API_KEY", config.get("api_key", "")),
            "secret": os.environ.get("CT_OKX_SECRET", config.get("api_secret", "")),
            "password": os.environ.get("CT_OKX_PASSPHRASE", config.get("passphrase", "")),
            "options": {"defaultType": "swap"},
        })
        if config.get("safety", {}).get("paper_mode", True):
            self._exchange.set_sandbox_mode(True)

    def get_price(self, ticker: str) -> float:
        t = self._exchange.fetch_ticker(ticker)
        return float(t.get("last", 0) or 0)

    def get_portfolio(self) -> Portfolio:
        balance = self._exchange.fetch_balance({"type": "swap"})
        usdt = float(balance.get("total", {}).get("USDT", 0) or 0)

        # Include unrealized PnL from open positions
        positions = self.get_positions()
        unrealized = sum(p.unrealized_pnl for p in positions)

        holdings: list[Holding] = []
        for pos in positions:
            holdings.append(Holding(
                ticker=pos.symbol,
                quantity=int(pos.size),
                avg_cost=pos.entry_price,
                current_price=pos.current_price,
                market_value=pos.size * pos.current_price,
                pnl_pct=(pos.current_price / pos.entry_price - 1) if pos.entry_price else 0,
            ))

        total = usdt + unrealized
        return Portfolio(
            holdings=holdings, cash=usdt, total_value=total,
            currency="USDT", as_of=datetime.now().isoformat(),
        )

    def submit_order(self, order: OrderRequest) -> OrderResult:
        """Submit a simple market/limit order (spot-style interface for compatibility)."""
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

    def set_leverage(self, symbol: str, leverage: int) -> None:
        """Set leverage for a symbol."""
        self._exchange.set_leverage(leverage, symbol)

    def get_positions(self) -> list[FuturesPosition]:
        """Fetch all open futures positions."""
        raw = self._exchange.fetch_positions()
        positions: list[FuturesPosition] = []
        for p in raw:
            size = float(p.get("contracts", 0) or 0)
            if size == 0:
                continue
            positions.append(FuturesPosition(
                symbol=p.get("symbol", ""),
                direction="long" if p.get("side") == "long" else "short",
                size=size,
                entry_price=float(p.get("entryPrice", 0) or 0),
                current_price=float(p.get("markPrice", 0) or 0),
                unrealized_pnl=float(p.get("unrealizedPnl", 0) or 0),
                liquidation_price=float(p.get("liquidationPrice", 0) or 0),
                leverage=int(p.get("leverage", 1) or 1),
                margin=float(p.get("initialMargin", 0) or 0),
            ))
        return positions

    def open_position(
        self,
        symbol: str,
        direction: str,
        size: float,
        leverage: int,
        tp: float | None = None,
        sl: float | None = None,
    ) -> OrderResult:
        """Open a futures position with optional TP/SL."""
        self.set_leverage(symbol, leverage)

        side = "buy" if direction == "long" else "sell"
        try:
            result = self._exchange.create_market_order(symbol, side, size)
            order_id = result.get("id", "")

            # Set TP/SL as separate orders
            close_side = "sell" if direction == "long" else "buy"
            if tp:
                try:
                    self._exchange.create_order(
                        symbol, "take_profit_market", close_side, size,
                        None, {"stopPrice": tp, "reduceOnly": True},
                    )
                except Exception:
                    pass
            if sl:
                try:
                    self._exchange.create_order(
                        symbol, "stop_market", close_side, size,
                        None, {"stopPrice": sl, "reduceOnly": True},
                    )
                except Exception:
                    pass

            return OrderResult(
                order_id=order_id,
                ticker=symbol, side=side.upper(),
                quantity=int(size),
                status=result.get("status", "submitted"),
                filled_quantity=int(result.get("filled", 0) or 0),
                filled_price=float(result.get("average", 0) or 0),
            )
        except Exception as e:
            return OrderResult(
                order_id="", ticker=symbol, side=side.upper(),
                quantity=int(size), status="rejected", message=str(e),
            )

    def close_position(self, symbol: str) -> OrderResult | None:
        """Close an existing position by placing an opposite market order."""
        positions = self.get_positions()
        pos = next((p for p in positions if p.symbol == symbol), None)
        if not pos:
            return None

        close_side = "sell" if pos.direction == "long" else "buy"
        try:
            result = self._exchange.create_market_order(
                symbol, close_side, pos.size, params={"reduceOnly": True},
            )
            return OrderResult(
                order_id=result.get("id", ""),
                ticker=symbol, side=close_side.upper(),
                quantity=int(pos.size),
                status=result.get("status", "submitted"),
                filled_quantity=int(result.get("filled", 0) or 0),
                filled_price=float(result.get("average", 0) or 0),
            )
        except Exception as e:
            return OrderResult(
                order_id="", ticker=symbol, side=close_side.upper(),
                quantity=int(pos.size), status="rejected", message=str(e),
            )
