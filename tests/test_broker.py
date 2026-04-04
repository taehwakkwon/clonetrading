"""Tests for broker module."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ct.broker.paper import PaperBroker
from ct.broker.safety import DrawdownGuard, TradeSafety
from ct.broker.executor import TradeExecutor, load_latest_signal
from ct.types import Holding, OrderRequest, OrderResult, Portfolio


class TestDrawdownGuard:
    def test_no_drawdown(self):
        guard = DrawdownGuard(max_drawdown=-0.25)
        breached, mult = guard.check(100000, 100000)
        assert not breached
        assert mult == 1.0

    def test_small_drawdown(self):
        guard = DrawdownGuard(max_drawdown=-0.25)
        breached, mult = guard.check(90000, 100000)  # -10%
        assert not breached

    def test_breach(self):
        guard = DrawdownGuard(max_drawdown=-0.25)
        breached, mult = guard.check(74000, 100000)  # -26%
        assert breached
        assert mult == 0.5

    def test_zero_peak(self):
        guard = DrawdownGuard()
        breached, mult = guard.check(100, 0)
        assert not breached
        assert mult == 1.0


class TestTradeSafety:
    def test_order_size_limit(self):
        safety = TradeSafety({"max_single_order": 1000, "require_market_hours": False})
        orders = [OrderRequest(ticker="SPY", side="BUY", quantity=100, limit_price=500)]
        portfolio = Portfolio(holdings=[], cash=100000, total_value=100000)
        passed, warnings, _ = safety.check_all(orders, portfolio, 100000)
        assert not passed
        assert any("한도" in w for w in warnings)

    def test_daily_order_limit(self):
        safety = TradeSafety({"max_daily_orders": 2, "require_market_hours": False})
        orders = [OrderRequest(ticker=f"T{i}", side="BUY", quantity=1, limit_price=10) for i in range(5)]
        portfolio = Portfolio(holdings=[], cash=100000, total_value=100000)
        passed, warnings, _ = safety.check_all(orders, portfolio, 100000)
        assert not passed

    def test_passes_clean(self):
        safety = TradeSafety({"require_market_hours": False})
        orders = [OrderRequest(ticker="SPY", side="BUY", quantity=10, limit_price=100)]
        portfolio = Portfolio(holdings=[], cash=100000, total_value=100000)
        passed, warnings, exposure = safety.check_all(orders, portfolio, 100000)
        assert passed
        assert exposure == 1.0


class TestPaperBroker:
    def test_buy_and_portfolio(self, tmp_path):
        broker = PaperBroker(tmp_path / "paper.json", initial_cash=10000)
        # Mock get_price to avoid yfinance calls
        broker.get_price = lambda t: 100.0

        result = broker.submit_order(OrderRequest(ticker="TEST", side="BUY", quantity=10))
        assert result.status == "filled"
        assert result.filled_price == 100.0

        portfolio = broker.get_portfolio()
        assert portfolio.cash == 9000.0
        assert len(portfolio.holdings) == 1
        assert portfolio.holdings[0].ticker == "TEST"
        assert portfolio.holdings[0].quantity == 10

    def test_sell(self, tmp_path):
        broker = PaperBroker(tmp_path / "paper.json", initial_cash=10000)
        broker.get_price = lambda t: 100.0

        broker.submit_order(OrderRequest(ticker="TEST", side="BUY", quantity=10))
        result = broker.submit_order(OrderRequest(ticker="TEST", side="SELL", quantity=5))
        assert result.status == "filled"

        portfolio = broker.get_portfolio()
        assert portfolio.holdings[0].quantity == 5
        assert portfolio.cash == 9500.0

    def test_buy_insufficient_cash(self, tmp_path):
        broker = PaperBroker(tmp_path / "paper.json", initial_cash=100)
        broker.get_price = lambda t: 100.0

        result = broker.submit_order(OrderRequest(ticker="TEST", side="BUY", quantity=10))
        assert result.status == "rejected"

    def test_state_persistence(self, tmp_path):
        state_path = tmp_path / "paper.json"
        broker1 = PaperBroker(state_path, initial_cash=10000)
        broker1.get_price = lambda t: 50.0
        broker1.submit_order(OrderRequest(ticker="XYZ", side="BUY", quantity=10))

        # Load same state in new broker
        broker2 = PaperBroker(state_path)
        broker2.get_price = lambda t: 50.0
        portfolio = broker2.get_portfolio()
        assert len(portfolio.holdings) == 1
        assert portfolio.holdings[0].ticker == "XYZ"


class TestTradeExecutor:
    def test_calculate_orders(self, tmp_path):
        broker = PaperBroker(tmp_path / "paper.json", initial_cash=100000)
        broker.get_price = lambda t: 100.0
        safety = TradeSafety({"require_market_hours": False})
        executor = TradeExecutor(broker, safety)

        target = {"AAPL": 0.5, "MSFT": 0.3}
        portfolio = Portfolio(holdings=[], cash=100000, total_value=100000)
        orders = executor._calculate_orders(target, portfolio)
        assert len(orders) == 2
        assert any(o.ticker == "AAPL" and o.side == "BUY" for o in orders)

    def test_dry_run(self, tmp_path):
        broker = PaperBroker(tmp_path / "paper.json", initial_cash=100000)
        broker.get_price = lambda t: 100.0
        safety = TradeSafety({"require_market_hours": False})
        executor = TradeExecutor(broker, safety)

        report = executor.execute({"AAPL": 0.5}, dry_run=True)
        assert report.dry_run
        assert len(report.orders_submitted) > 0
        assert report.orders_submitted[0].status == "dry_run"


class TestLoadLatestSignal:
    def test_load(self, tmp_path):
        import frontmatter

        signals_dir = tmp_path / "signals"
        signals_dir.mkdir()
        post = frontmatter.Post("body", date="2026-04-04", market="us",
                                triggered_rules=["r1"], positions={"SPY": 0.6, "SHY": 0.4})
        (signals_dir / "2026-04-04-us.md").write_text(frontmatter.dumps(post))

        result = load_latest_signal(tmp_path, "us")
        assert result is not None
        assert "SPY" in result
        assert result["SPY"] == 0.6

    def test_no_signals(self, tmp_path):
        assert load_latest_signal(tmp_path, "us") is None
