"""Paper trading broker — simulates orders without real execution."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ct.broker.base import BaseBroker
from ct.types import FuturesPosition, Holding, OrderRequest, OrderResult, Portfolio


class PaperBroker(BaseBroker):
    """Simulated broker for paper trading. Persists state to JSON."""

    def __init__(self, state_path: Path, initial_cash: float = 100000.0):
        self.state_path = state_path
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state = self._load_or_init(initial_cash)

    def _load_or_init(self, initial_cash: float) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {"cash": initial_cash, "holdings": {}, "orders": [], "peak": initial_cash}

    def _save(self) -> None:
        self.state_path.write_text(json.dumps(self._state, indent=2))

    def get_price(self, ticker: str) -> float:
        # CCXT-style symbols (e.g. BTC/USDT:USDT) → use ccxt
        if "/" in ticker:
            import ccxt

            exchange = ccxt.binance()
            t = exchange.fetch_ticker(ticker)
            return float(t["last"] or 0)

        import yfinance as yf

        t = yf.Ticker(ticker)
        hist = t.history(period="1d")
        if hist.empty:
            return 0.0
        return float(hist["Close"].iloc[-1])

    def get_portfolio(self) -> Portfolio:
        holdings: list[Holding] = []
        for ticker, info in self._state["holdings"].items():
            price = self.get_price(ticker)
            qty = info["quantity"]
            avg = info["avg_cost"]
            mv = qty * price
            pnl = (price / avg - 1) * 100 if avg > 0 else 0
            holdings.append(Holding(
                ticker=ticker, quantity=qty, avg_cost=avg,
                current_price=price, market_value=mv, pnl_pct=pnl,
            ))

        cash = self._state["cash"]
        total = sum(h.market_value for h in holdings) + cash

        # Track peak
        if total > self._state.get("peak", 0):
            self._state["peak"] = total
            self._save()

        return Portfolio(
            holdings=holdings, cash=cash, total_value=total,
            currency="USD", as_of=datetime.now().isoformat(),
        )

    def submit_order(self, order: OrderRequest) -> OrderResult:
        price = self.get_price(order.ticker)
        if price <= 0:
            return OrderResult(
                order_id="", ticker=order.ticker, side=order.side,
                quantity=order.quantity, status="rejected", message="가격 조회 실패",
            )

        cost = order.quantity * price

        if order.side == "BUY":
            if cost > self._state["cash"]:
                return OrderResult(
                    order_id="", ticker=order.ticker, side="BUY",
                    quantity=order.quantity, status="rejected",
                    message=f"잔고 부족: ${self._state['cash']:,.0f} < ${cost:,.0f}",
                )
            self._state["cash"] -= cost
            h = self._state["holdings"].get(order.ticker, {"quantity": 0, "avg_cost": 0})
            old_qty, old_avg = h["quantity"], h["avg_cost"]
            new_qty = old_qty + order.quantity
            new_avg = (old_qty * old_avg + order.quantity * price) / new_qty if new_qty > 0 else price
            self._state["holdings"][order.ticker] = {"quantity": new_qty, "avg_cost": new_avg}

        elif order.side == "SELL":
            h = self._state["holdings"].get(order.ticker)
            if not h or h["quantity"] < order.quantity:
                return OrderResult(
                    order_id="", ticker=order.ticker, side="SELL",
                    quantity=order.quantity, status="rejected",
                    message=f"보유수량 부족",
                )
            self._state["cash"] += cost
            h["quantity"] -= order.quantity
            if h["quantity"] == 0:
                del self._state["holdings"][order.ticker]

        order_id = f"PAPER-{datetime.now().strftime('%H%M%S')}-{order.ticker}"
        self._state["orders"].append({
            "id": order_id, "ticker": order.ticker, "side": order.side,
            "quantity": order.quantity, "price": price,
            "timestamp": datetime.now().isoformat(),
        })
        self._save()

        return OrderResult(
            order_id=order_id, ticker=order.ticker, side=order.side,
            quantity=order.quantity, status="filled",
            filled_quantity=order.quantity, filled_price=price,
            timestamp=datetime.now().isoformat(),
        )

    # --- Futures paper trading ---

    def get_positions(self) -> list[FuturesPosition]:
        """Return simulated futures positions."""
        positions: list[FuturesPosition] = []
        for symbol, pos in self._state.get("futures_positions", {}).items():
            current_price = self.get_price(symbol)
            entry = pos["entry_price"]
            size = pos["size"]
            lev = pos["leverage"]
            if pos["direction"] == "long":
                pnl = (current_price - entry) / entry * size * lev * entry
            else:
                pnl = (entry - current_price) / entry * size * lev * entry
            positions.append(FuturesPosition(
                symbol=symbol,
                direction=pos["direction"],
                size=size,
                entry_price=entry,
                current_price=current_price,
                unrealized_pnl=pnl,
                liquidation_price=0.0,
                leverage=lev,
                margin=pos.get("margin", 0),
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
        """Simulate opening a futures position."""
        price = self.get_price(symbol)
        if price <= 0:
            return OrderResult(
                order_id="", ticker=symbol, side=direction.upper(),
                quantity=int(size), status="rejected", message="가격 조회 실패",
            )

        margin = size * price / leverage
        if margin > self._state["cash"]:
            return OrderResult(
                order_id="", ticker=symbol, side=direction.upper(),
                quantity=int(size), status="rejected",
                message=f"마진 부족: ${self._state['cash']:,.0f} < ${margin:,.0f}",
            )

        self._state["cash"] -= margin
        fps = self._state.setdefault("futures_positions", {})
        fps[symbol] = {
            "direction": direction,
            "size": size,
            "entry_price": price,
            "leverage": leverage,
            "margin": margin,
            "tp": tp,
            "sl": sl,
            "opened_at": datetime.now().isoformat(),
        }

        order_id = f"PAPER-F-{datetime.now().strftime('%H%M%S')}-{symbol}"
        self._state["orders"].append({
            "id": order_id, "ticker": symbol, "side": direction.upper(),
            "quantity": size, "price": price, "leverage": leverage,
            "tp": tp, "sl": sl,
            "timestamp": datetime.now().isoformat(),
        })
        self._save()

        return OrderResult(
            order_id=order_id, ticker=symbol, side=direction.upper(),
            quantity=int(size), status="filled",
            filled_quantity=int(size), filled_price=price,
            timestamp=datetime.now().isoformat(),
            message=f"{direction} {size:.4f} @{price:,.0f} lev={leverage}x TP={tp} SL={sl} margin=${margin:,.0f}",
        )

    def close_position(self, symbol: str) -> OrderResult | None:
        """Simulate closing a futures position."""
        fps = self._state.get("futures_positions", {})
        pos = fps.get(symbol)
        if not pos:
            return None

        price = self.get_price(symbol)
        entry = pos["entry_price"]
        size = pos["size"]
        lev = pos["leverage"]

        if pos["direction"] == "long":
            pnl = (price - entry) / entry * size * lev * entry
        else:
            pnl = (entry - price) / entry * size * lev * entry

        # Return margin + PnL
        self._state["cash"] += pos["margin"] + pnl
        del fps[symbol]

        order_id = f"PAPER-FC-{datetime.now().strftime('%H%M%S')}-{symbol}"
        self._state["orders"].append({
            "id": order_id, "ticker": symbol, "side": "CLOSE",
            "quantity": size, "price": price, "pnl": pnl,
            "timestamp": datetime.now().isoformat(),
        })
        self._save()

        return OrderResult(
            order_id=order_id, ticker=symbol, side="CLOSE",
            quantity=int(size), status="filled",
            filled_quantity=int(size), filled_price=price,
            message=f"PnL: ${pnl:+,.2f}",
        )
