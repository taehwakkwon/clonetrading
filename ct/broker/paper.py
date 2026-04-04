"""Paper trading broker — simulates orders without real execution."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ct.broker.base import BaseBroker
from ct.types import Holding, OrderRequest, OrderResult, Portfolio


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
