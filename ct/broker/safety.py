"""Pre-trade safety checks — adapted from QTS."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from ct.types import FuturesSignal, OrderRequest, Portfolio


class DrawdownGuard:
    """Reduces exposure when drawdown approaches limit."""

    def __init__(self, max_drawdown: float = -0.25, deleverage_factor: float = 0.5):
        self.max_drawdown = max_drawdown
        self.deleverage_factor = deleverage_factor

    def check(self, portfolio_value: float, peak_value: float) -> tuple[bool, float]:
        if peak_value <= 0:
            return False, 1.0
        drawdown = (portfolio_value - peak_value) / peak_value
        if drawdown <= self.max_drawdown:
            return True, self.deleverage_factor
        warning_level = self.max_drawdown * 0.7
        if drawdown <= warning_level:
            progress = (drawdown - warning_level) / (self.max_drawdown - warning_level)
            return False, 1.0 - (1.0 - self.deleverage_factor) * abs(progress)
        return False, 1.0


class TradeSafety:
    """Run safety checks before executing orders."""

    def __init__(self, config: dict, market: str = "us"):
        self.max_single_order = config.get("max_single_order", 50000)
        self.max_daily_orders = config.get("max_daily_orders", 30)
        self.require_market_hours = config.get("require_market_hours", True)
        self.market = market
        self.environment = config.get("environment", "paper")
        self.drawdown_guard = DrawdownGuard(
            max_drawdown=config.get("drawdown_limit", -0.25)
        )

    def check_all(
        self,
        orders: list[OrderRequest],
        portfolio: Portfolio,
        peak_value: float,
    ) -> tuple[bool, list[str], float]:
        """Returns (passed, warnings, exposure_multiplier)."""
        warnings: list[str] = []
        exposure = 1.0

        # Market hours (skip for paper or crypto)
        if (
            self.require_market_hours
            and self.environment != "paper"
            and self.market != "crypto"
            and not self._is_market_hours()
        ):
            mkt_name = "US" if self.market == "us" else "KR"
            warnings.append(f"{mkt_name} 시장이 닫혀있습니다")
            return False, warnings, 0.0

        # Drawdown guard
        if peak_value > 0:
            breached, multiplier = self.drawdown_guard.check(portfolio.total_value, peak_value)
            exposure = multiplier
            if breached:
                dd_pct = portfolio.total_value / peak_value - 1
                warnings.append(
                    f"드로다운 한도! ${portfolio.total_value:,.0f} "
                    f"(고점 대비 {dd_pct:.1%}). 노출 {multiplier:.0%}로 축소."
                )

        # Single order size
        for o in orders:
            est_value = o.quantity * (o.limit_price or 0)
            if est_value > self.max_single_order:
                warnings.append(f"{o.ticker} {o.side} ${est_value:,.0f} > 한도 ${self.max_single_order:,.0f}")
                return False, warnings, exposure

        # Daily order count
        if len(orders) > self.max_daily_orders:
            warnings.append(f"주문 {len(orders)}건 > 일일 한도 {self.max_daily_orders}건")
            return False, warnings, exposure

        return True, warnings, exposure

    def _is_market_hours(self) -> bool:
        if self.market == "us":
            now = datetime.now(ZoneInfo("America/New_York"))
            if now.weekday() >= 5:
                return False
            mins = now.hour * 60 + now.minute
            return 570 <= mins <= 960  # 09:30-16:00 ET
        elif self.market == "kr":
            now = datetime.now(ZoneInfo("Asia/Seoul"))
            if now.weekday() >= 5:
                return False
            mins = now.hour * 60 + now.minute
            return 540 <= mins <= 930  # 09:00-15:30 KST
        return True  # crypto: always open


class FuturesTradeSafety:
    """Safety checks specific to crypto futures trading."""

    def __init__(self, config: dict):
        self.max_leverage = config.get("max_leverage", 5)
        self.max_position_pct = config.get("max_position_pct", 0.3)
        self.max_single_order = config.get("max_single_order", 10000)
        self.min_liq_distance = config.get("min_liq_distance", 0.05)  # 5%
        self.drawdown_guard = DrawdownGuard(
            max_drawdown=config.get("drawdown_limit", -0.25)
        )

    def check(
        self,
        signal: FuturesSignal,
        portfolio_value: float,
        peak_value: float,
        current_price: float,
    ) -> tuple[bool, list[str], float]:
        """Returns (passed, warnings, exposure_multiplier)."""
        warnings: list[str] = []
        exposure = 1.0

        # Drawdown guard
        if peak_value > 0:
            breached, multiplier = self.drawdown_guard.check(portfolio_value, peak_value)
            exposure = multiplier
            if breached:
                dd_pct = portfolio_value / peak_value - 1
                warnings.append(
                    f"드로다운 한도! (고점 대비 {dd_pct:.1%}). 노출 {multiplier:.0%}로 축소."
                )

        # Leverage cap (hard ceiling)
        if signal.leverage > self.max_leverage:
            warnings.append(
                f"레버리지 {signal.leverage}x > 한도 {self.max_leverage}x → 거부"
            )
            return False, warnings, exposure

        # Position size cap — scale down to fit limit instead of rejecting
        if signal.size > self.max_position_pct:
            warnings.append(
                f"포지션 비중 {signal.size:.0%} > 한도 {self.max_position_pct:.0%} → {self.max_position_pct:.0%}로 축소"
            )
            signal.size = self.max_position_pct

        # Single order size
        margin_required = signal.size * portfolio_value
        if margin_required > self.max_single_order:
            warnings.append(
                f"주문 마진 ${margin_required:,.0f} > 한도 ${self.max_single_order:,.0f}"
            )
            return False, warnings, exposure

        # Liquidation distance check
        if signal.sl and current_price > 0:
            if signal.direction == "long":
                liq_est = current_price * (1 - 1.0 / signal.leverage)
                distance = (current_price - liq_est) / current_price
            else:
                liq_est = current_price * (1 + 1.0 / signal.leverage)
                distance = (liq_est - current_price) / current_price

            if distance < self.min_liq_distance:
                warnings.append(
                    f"청산가 거리 {distance:.1%} < 최소 {self.min_liq_distance:.1%} → 거부"
                )
                return False, warnings, exposure

        # Funding rate warning (informational only)
        # This would be checked by the caller if needed

        return True, warnings, exposure
