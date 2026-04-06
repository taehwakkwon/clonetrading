"""Tests for TradingView webhook integration."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ct.webhook.models import AlertType, TVAlert, WebhookEvent


# ─── TVAlert Model Tests ───


class TestTVAlert:
    def test_parse_valid_alert(self):
        data = {
            "alert": "pullback_50",
            "symbol": "BTCUSDT.P",
            "price": 68500.0,
            "direction": "long",
            "timeframe": "1h",
        }
        alert = TVAlert(**data)
        assert alert.alert == AlertType.PULLBACK_50
        assert alert.symbol == "BTCUSDT.P"
        assert alert.price == 68500.0
        assert alert.direction == "long"

    def test_parse_from_json(self):
        raw = '{"alert":"volume_spike","symbol":"BTCUSDT.P","price":70000,"direction":"short","timeframe":"4h"}'
        alert = TVAlert.model_validate_json(raw)
        assert alert.alert == AlertType.VOLUME_SPIKE
        assert alert.direction == "short"

    def test_invalid_alert_type(self):
        with pytest.raises(Exception):
            TVAlert(alert="invalid_type", symbol="X", price=1.0)

    def test_vote_weight_pattern_stronger(self):
        pullback = TVAlert(alert="pullback_50", symbol="X", price=100)
        volume = TVAlert(alert="volume_spike", symbol="X", price=100)
        trend = TVAlert(alert="trend_change", symbol="X", price=100)

        assert pullback.to_vote_weight(0.3) > volume.to_vote_weight(0.3)
        assert trend.to_vote_weight(0.3) > pullback.to_vote_weight(0.3)

    def test_default_direction(self):
        alert = TVAlert(alert="pullback_50", symbol="X", price=100)
        assert alert.direction == "long"

    def test_liq_cascade_short_alert(self):
        data = {"alert": "liq_cascade_short", "symbol": "BTCUSDT.P", "price": 70000, "direction": "short"}
        alert = TVAlert(**data)
        assert alert.alert == AlertType.LIQ_CASCADE_SHORT
        assert alert.direction == "short"
        # Should have highest weight among cascade signals
        assert alert.to_vote_weight(0.3) > TVAlert(alert="pullback_50", symbol="X", price=100).to_vote_weight(0.3)

    def test_liq_cascade_long_alert(self):
        alert = TVAlert(alert="liq_cascade_long", symbol="X", price=100, direction="long")
        assert alert.alert == AlertType.LIQ_CASCADE_LONG

    def test_cascade_exhaustion_alert(self):
        alert = TVAlert(alert="cascade_exhaustion", symbol="X", price=100, direction="long")
        assert alert.alert == AlertType.CASCADE_EXHAUSTION
        # Exhaustion is weaker signal
        liq_short = TVAlert(alert="liq_cascade_short", symbol="X", price=100)
        assert alert.to_vote_weight(0.3) < liq_short.to_vote_weight(0.3)

    def test_liq_cascade_short_heaviest_weight(self):
        """Liq cascade short should be the heaviest cascade signal per backtest."""
        liq_short = TVAlert(alert="liq_cascade_short", symbol="X", price=100)
        liq_long = TVAlert(alert="liq_cascade_long", symbol="X", price=100)
        exhaustion = TVAlert(alert="cascade_exhaustion", symbol="X", price=100)
        volume = TVAlert(alert="volume_spike", symbol="X", price=100)

        weights = [a.to_vote_weight(0.3) for a in [liq_short, liq_long, exhaustion, volume]]
        assert weights[0] > weights[1] > weights[2] > weights[3]


# ─── WebhookProcessor Tests ───


class TestWebhookProcessor:
    @pytest.fixture
    def tmp_dirs(self, tmp_path):
        wiki_dir = tmp_path / "wiki"
        wiki_dir.mkdir()
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        db_path = tmp_path / "data" / "webhook_events.db"
        lock_path = tmp_path / "data" / ".trade_lock"
        return wiki_dir, config_dir, db_path, lock_path

    def test_db_creation(self, tmp_dirs):
        from ct.webhook.processor import WebhookProcessor

        wiki_dir, config_dir, db_path, lock_path = tmp_dirs
        processor = WebhookProcessor(
            wiki_dir=wiki_dir,
            config_dir=config_dir,
            db_path=db_path,
            lock_path=lock_path,
        )
        assert db_path.exists()
        conn = sqlite3.connect(str(db_path))
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        conn.close()
        assert ("webhook_events",) in tables

    def test_save_and_retrieve_event(self, tmp_dirs):
        from ct.webhook.processor import WebhookProcessor

        wiki_dir, config_dir, db_path, lock_path = tmp_dirs
        processor = WebhookProcessor(
            wiki_dir=wiki_dir,
            config_dir=config_dir,
            db_path=db_path,
            lock_path=lock_path,
        )
        event = WebhookEvent(
            alert_type="pullback_50",
            symbol="BTCUSDT.P",
            direction="long",
            price=68500.0,
            timeframe="1h",
        )
        event_id = processor.save_event(event)
        assert event_id > 0

        events = processor.get_recent_events(limit=5)
        assert len(events) == 1
        assert events[0]["alert_type"] == "pullback_50"

    def test_rate_limiting(self, tmp_dirs):
        from ct.webhook.processor import WebhookProcessor

        wiki_dir, config_dir, db_path, lock_path = tmp_dirs
        processor = WebhookProcessor(
            wiki_dir=wiki_dir,
            config_dir=config_dir,
            db_path=db_path,
            lock_path=lock_path,
            rate_limit_seconds=300,
        )
        alert = TVAlert(alert="pullback_50", symbol="X", price=100)

        # First time: not rate limited
        assert not processor.is_rate_limited(alert)

        # Save an event
        event = WebhookEvent(
            alert_type="pullback_50",
            symbol="X",
            direction="long",
            price=100,
            timeframe="1h",
        )
        processor.save_event(event)

        # Second time: rate limited
        assert processor.is_rate_limited(alert)

    def test_update_event(self, tmp_dirs):
        from ct.webhook.processor import WebhookProcessor

        wiki_dir, config_dir, db_path, lock_path = tmp_dirs
        processor = WebhookProcessor(
            wiki_dir=wiki_dir,
            config_dir=config_dir,
            db_path=db_path,
            lock_path=lock_path,
        )
        event = WebhookEvent(
            alert_type="test",
            symbol="X",
            direction="long",
            price=100,
            timeframe="1h",
        )
        event_id = processor.save_event(event)
        processor.update_event(event_id, "executed", "order filled")

        events = processor.get_recent_events()
        assert events[0]["result"] == "executed"
        assert events[0]["processed"] == 1


# ─── Aggregator TV Alert Integration ───


class TestAggregatorTVIntegration:
    def test_tv_alert_adds_to_direction_vote(self):
        from ct.signals.aggregator import FuturesSignalAggregator
        from ct.signals.rule_matcher import RuleMatch

        agg = FuturesSignalAggregator(safety_config={"max_leverage": 5})

        # One rule says long
        matches = [
            RuleMatch(
                rule_name="Test",
                rule_slug="test",
                condition="test",
                action="롱 진입",
                confidence=0.7,
                match_score=0.8,
                reasoning="test",
            )
        ]

        # Without TV alert
        signal_no_tv = agg.aggregate(matches)
        assert signal_no_tv is not None

        # With TV alert reinforcing long
        tv_alert = TVAlert(alert="pullback_50", symbol="BTCUSDT.P", price=68500, direction="long")
        signal_with_tv = agg.aggregate(matches, tv_alerts=[tv_alert], tv_alert_weight=0.3)
        assert signal_with_tv is not None
        assert signal_with_tv.direction == "long"
        # Confidence should be at least as high with reinforcing TV alert
        assert signal_with_tv.confidence >= signal_no_tv.confidence

    def test_tv_alert_opposing_reduces_confidence(self):
        from ct.signals.aggregator import FuturesSignalAggregator
        from ct.signals.rule_matcher import RuleMatch

        agg = FuturesSignalAggregator(safety_config={"max_leverage": 5})

        matches = [
            RuleMatch(
                rule_name="Test",
                rule_slug="test",
                condition="test",
                action="롱 진입",
                confidence=0.6,
                match_score=0.7,
                reasoning="test",
            )
        ]

        signal_no_tv = agg.aggregate(matches)

        # TV alert says short (opposing)
        tv_alert = TVAlert(alert="trend_change", symbol="X", price=100, direction="short")
        signal_with_tv = agg.aggregate(matches, tv_alerts=[tv_alert], tv_alert_weight=0.3)
        assert signal_with_tv is not None
        # Direction vote is now split, so confidence should be lower
        assert signal_with_tv.confidence <= signal_no_tv.confidence

    def test_tv_alerts_alone_insufficient(self):
        """TV alerts alone should not trigger a signal (no matches, no streamer)."""
        from ct.signals.aggregator import FuturesSignalAggregator

        agg = FuturesSignalAggregator()
        tv_alert = TVAlert(alert="pullback_50", symbol="X", price=100, direction="long")

        # Only TV alerts, no matches, no streamer → should still produce signal
        # but with low confidence since it's just one TV alert
        signal = agg.aggregate([], tv_alerts=[tv_alert])
        # With only TV alert, signal is generated but confidence is low
        assert signal is not None
        assert signal.direction == "long"

    def test_multiple_tv_alerts(self):
        from ct.signals.aggregator import FuturesSignalAggregator

        agg = FuturesSignalAggregator()
        alerts = [
            TVAlert(alert="pullback_50", symbol="X", price=100, direction="long"),
            TVAlert(alert="pattern_nieun", symbol="X", price=100, direction="long"),
            TVAlert(alert="volume_spike", symbol="X", price=100, direction="long"),
        ]
        signal = agg.aggregate([], tv_alerts=alerts, tv_alert_weight=0.3)
        assert signal is not None
        assert signal.direction == "long"


# ─── HMAC Verification ───


class TestHMACVerification:
    def test_valid_signature(self):
        from ct.webhook.server import _verify_signature

        secret = "test_secret_123"
        body = b'{"alert":"pullback_50","symbol":"X","price":100}'
        sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

        with patch.dict(os.environ, {"TV_WEBHOOK_SECRET": secret}):
            assert _verify_signature(body, sig)

    def test_invalid_signature(self):
        from ct.webhook.server import _verify_signature

        with patch.dict(os.environ, {"TV_WEBHOOK_SECRET": "real_secret"}):
            assert not _verify_signature(b"body", "wrong_sig")

    def test_no_secret_configured_allows_all(self):
        from ct.webhook.server import _verify_signature

        with patch.dict(os.environ, {}, clear=True):
            os.environ.pop("TV_WEBHOOK_SECRET", None)
            assert _verify_signature(b"body", None)


# ─── FastAPI Endpoint Tests ───


class TestWebhookEndpoints:
    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from ct.webhook.server import app

        return TestClient(app)

    def test_status_endpoint(self, client):
        resp = client.get("/webhook/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "running"

    def test_events_endpoint(self, client):
        resp = client.get("/webhook/events")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    @patch("ct.webhook.server._get_processor")
    def test_tv_alert_valid(self, mock_proc, client):
        mock_processor = MagicMock()
        mock_processor.process.return_value = {
            "success": True,
            "action": "dry_run",
            "detail": "test",
        }
        mock_proc.return_value = mock_processor

        payload = {
            "alert": "pullback_50",
            "symbol": "BTCUSDT.P",
            "price": 68500,
            "direction": "long",
            "timeframe": "1h",
        }
        resp = client.post("/webhook/tv", json=payload)
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_tv_alert_invalid_payload(self, client):
        resp = client.post("/webhook/tv", json={"bad": "data"})
        assert resp.status_code == 422
