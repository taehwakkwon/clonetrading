"""Process TradingView alerts through the existing trading pipeline."""

from __future__ import annotations

import fcntl
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ct.webhook.models import AlertType, TVAlert, WebhookEvent

logger = logging.getLogger(__name__)


class WebhookProcessor:
    """Process incoming TV alerts by integrating with the existing futures pipeline."""

    def __init__(
        self,
        wiki_dir: Path,
        config_dir: Path,
        db_path: Path,
        lock_path: Path,
        rate_limit_seconds: int = 300,
        tv_alert_weight: float = 0.3,
    ):
        self.wiki_dir = wiki_dir
        self.config_dir = config_dir
        self.db_path = db_path
        self.lock_path = lock_path
        self.rate_limit_seconds = rate_limit_seconds
        self.tv_alert_weight = tv_alert_weight
        self._ensure_db()

    def _ensure_db(self) -> None:
        """Create webhook events table if it doesn't exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS webhook_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    received_at TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    price REAL NOT NULL,
                    timeframe TEXT NOT NULL,
                    processed INTEGER DEFAULT 0,
                    result TEXT DEFAULT '',
                    detail TEXT DEFAULT ''
                )
            """)
            conn.commit()
        finally:
            conn.close()

    def is_rate_limited(self, alert: TVAlert) -> bool:
        """Check if this alert type was received too recently."""
        cutoff = datetime.now(UTC) - timedelta(seconds=self.rate_limit_seconds)
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM webhook_events WHERE alert_type = ? AND received_at > ?",
                (alert.alert.value, cutoff.isoformat()),
            ).fetchone()
            return (row[0] or 0) > 0
        finally:
            conn.close()

    def save_event(self, event: WebhookEvent) -> int:
        """Save a webhook event and return its ID."""
        conn = sqlite3.connect(str(self.db_path))
        try:
            cur = conn.execute(
                """INSERT INTO webhook_events
                   (received_at, alert_type, symbol, direction, price, timeframe, processed, result, detail)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event.received_at.isoformat(),
                    event.alert_type,
                    event.symbol,
                    event.direction,
                    event.price,
                    event.timeframe,
                    int(event.processed),
                    event.result,
                    event.detail,
                ),
            )
            conn.commit()
            return cur.lastrowid or 0
        finally:
            conn.close()

    def update_event(self, event_id: int, result: str, detail: str = "") -> None:
        """Update event processing result."""
        conn = sqlite3.connect(str(self.db_path))
        try:
            conn.execute(
                "UPDATE webhook_events SET processed = 1, result = ?, detail = ? WHERE id = ?",
                (result, detail, event_id),
            )
            conn.commit()
        finally:
            conn.close()

    def get_recent_events(self, limit: int = 20) -> list[dict]:
        """Get recent webhook events."""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT * FROM webhook_events ORDER BY received_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def process(self, alert: TVAlert, dry_run: bool = False) -> dict:
        """Process a TV alert through the full pipeline.

        Returns a dict with keys: success, action, detail.
        """
        import yaml

        # Rate limit check (before saving)
        if self.is_rate_limited(alert):
            return {"success": False, "action": "rate_limited", "detail": "Alert received too recently"}

        # Save event after rate limit passes
        event = WebhookEvent(
            alert_type=alert.alert.value,
            symbol=alert.symbol,
            direction=alert.direction,
            price=alert.price,
            timeframe=alert.timeframe,
        )
        event_id = self.save_event(event)

        # Acquire file lock to prevent concurrent cron + webhook execution
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            lock_fd = open(self.lock_path, "w")
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            self.update_event(event_id, "locked", "Another trade is in progress")
            return {"success": False, "action": "locked", "detail": "Trade lock held by cron"}

        try:
            # TP/SL alerts → close position directly (no full pipeline)
            if alert.alert in (AlertType.TP_HIT, AlertType.SL_HIT):
                result = self._close_on_tp_sl(alert, event_id, dry_run)
            else:
                result = self._execute_pipeline(alert, event_id, dry_run)
            return result
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            lock_fd.close()

    def _execute_pipeline(self, alert: TVAlert, event_id: int, dry_run: bool) -> dict:
        """Run the futures signal pipeline with TV alert as supplementary vote."""
        import yaml

        from ct.signals.aggregator import FuturesSignalAggregator
        from ct.signals.direction_extractor import DirectionBias, DirectionExtractor
        from ct.signals.market_state import MarketStateProvider
        from ct.signals.rule_matcher import RuleMatcher

        def load_yaml(name: str) -> dict:
            with open(self.config_dir / name) as f:
                return yaml.safe_load(f) or {}

        llm_config = load_yaml("llm.yaml")
        market_config = load_yaml("markets.yaml")
        mkt_cfg = market_config.get("markets", {}).get("crypto", {})
        safety_cfg = mkt_cfg.get("safety", {})

        # Get market state
        state_provider = MarketStateProvider(
            "crypto", mkt_cfg, wiki_dir=self.wiki_dir, llm_config=llm_config
        )
        state = state_provider.snapshot()

        # Match rules
        matcher = RuleMatcher(wiki_dir=self.wiki_dir, llm_config=llm_config)
        matches = matcher.match(state, market="crypto")

        # Extract streamer bias
        streamer_bias = None
        bias_data = state.get("streamer_bias")
        if bias_data:
            streamer_bias = DirectionBias(
                direction=bias_data["direction"],
                confidence=bias_data["confidence"],
                key_levels=bias_data.get("key_levels", {}),
                entry_zone=bias_data.get("entry_zone", ""),
                stop_loss=bias_data.get("stop_loss", ""),
                take_profit=bias_data.get("take_profit", ""),
                reasoning=bias_data.get("reasoning", ""),
                source_date=bias_data.get("source_date", ""),
            )

        # Aggregate with TV alert
        futures_agg = FuturesSignalAggregator(safety_config=safety_cfg)
        futures_signal = futures_agg.aggregate(
            matches, streamer_bias, tv_alerts=[alert], tv_alert_weight=self.tv_alert_weight
        )

        if not futures_signal or futures_signal.direction == "flat":
            self.update_event(event_id, "flat", "Signal is FLAT — no trade")
            return {"success": True, "action": "flat", "detail": "Signal is FLAT"}

        # Safety check
        from ct.broker.safety import FuturesTradeSafety

        safety = FuturesTradeSafety(safety_cfg)

        # Execute
        symbol = mkt_cfg.get("symbols", ["BTC/USDT:USDT"])[0]

        if dry_run:
            detail = (
                f"DRY RUN: {futures_signal.direction} {futures_signal.leverage}x "
                f"TP={futures_signal.tp:,.0f} SL={futures_signal.sl:,.0f}"
            )
            self.update_event(event_id, "dry_run", detail)
            return {"success": True, "action": "dry_run", "detail": detail}

        from ct.broker.executor import FuturesTradeExecutor

        broker_type = mkt_cfg.get("broker", "paper")
        if broker_type == "paper" or safety_cfg.get("paper_mode", True):
            from ct.broker.paper import PaperBroker

            state_path = self.wiki_dir.parent / ".state" / "paper_crypto.json"
            broker = PaperBroker(state_path, initial_cash=10000)
        else:
            from ct.broker.ccxt_broker import CCXTFuturesBroker

            broker = CCXTFuturesBroker(mkt_cfg)

        executor = FuturesTradeExecutor(broker, safety)
        report = executor.execute(futures_signal, symbol=symbol, dry_run=False)

        # Notify
        try:
            from ct.notify.telegram import TelegramNotifier

            notifier = TelegramNotifier()
            if notifier.enabled:
                notifier.notify_trade(report.orders_submitted, dry_run=False)
        except Exception:
            pass

        order_summary = "; ".join(
            f"{o.side} {o.ticker} x{o.quantity} → {o.status}"
            for o in report.orders_submitted
        )
        self.update_event(event_id, "executed", order_summary)
        return {"success": True, "action": "executed", "detail": order_summary}

    def _close_on_tp_sl(self, alert: TVAlert, event_id: int, dry_run: bool) -> dict:
        """Close existing position when TP or SL is hit."""
        import yaml

        market_config: dict = {}
        with open(self.config_dir / "markets.yaml") as f:
            market_config = yaml.safe_load(f) or {}
        mkt_cfg = market_config.get("markets", {}).get("crypto", {})
        safety_cfg = mkt_cfg.get("safety", {})

        symbol = alert.symbol or mkt_cfg.get("symbols", ["BTC/USDT:USDT"])[0]
        reason = "TP" if alert.alert == AlertType.TP_HIT else "SL"

        if dry_run:
            detail = f"DRY RUN: {reason} hit at {alert.price:,.0f} — would close {symbol}"
            self.update_event(event_id, "dry_run", detail)
            return {"success": True, "action": "dry_run", "detail": detail}

        # Get broker
        if safety_cfg.get("paper_mode", True):
            from ct.broker.paper import PaperBroker

            state_path = self.wiki_dir.parent / ".state" / "paper_crypto.json"
            broker = PaperBroker(state_path, initial_cash=10000)
        else:
            from ct.broker.ccxt_broker import CCXTFuturesBroker

            broker = CCXTFuturesBroker(mkt_cfg)

        close_result = broker.close_position(symbol)

        if not close_result:
            self.update_event(event_id, "no_position", f"{reason} hit but no open position for {symbol}")
            return {"success": True, "action": "no_position", "detail": f"No position to close"}

        # Notify
        try:
            from ct.notify.telegram import TelegramNotifier

            notifier = TelegramNotifier()
            if notifier.enabled:
                notifier.notify_trade([close_result], dry_run=False)
        except Exception:
            pass

        detail = f"{reason} hit at {alert.price:,.0f} — {close_result.message}"
        self.update_event(event_id, "closed", detail)
        logger.info(f"Position closed on {reason}: {detail}")
        return {"success": True, "action": "closed", "detail": detail}
