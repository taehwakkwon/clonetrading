"""Abstract broker interface."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ct.types import Holding, OrderRequest, OrderResult, Portfolio


class BaseBroker(ABC):
    """Abstract base for all broker adapters."""

    @abstractmethod
    def get_portfolio(self) -> Portfolio:
        """Get current portfolio holdings and cash."""

    @abstractmethod
    def get_price(self, ticker: str) -> float:
        """Get current price for a ticker."""

    @abstractmethod
    def submit_order(self, order: OrderRequest) -> OrderResult:
        """Submit a single order."""

    def submit_orders(self, orders: list[OrderRequest]) -> list[OrderResult]:
        """Submit multiple orders sequentially."""
        return [self.submit_order(o) for o in orders]
