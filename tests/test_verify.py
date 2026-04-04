"""Tests for verify module."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import frontmatter
import pytest

from ct.verify.tracker import VerificationTracker


class TestVerificationTracker:
    def _make_signal(self, signals_dir: Path, sig_date: date, market: str = "us"):
        signals_dir.mkdir(parents=True, exist_ok=True)
        post = frontmatter.Post(
            "body",
            date=sig_date.isoformat(),
            market=market,
            triggered_rules=["test-rule"],
            positions={"SPY": 0.6, "SHY": 0.4},
        )
        path = signals_dir / f"{sig_date.isoformat()}-{market}.md"
        path.write_text(frontmatter.dumps(post))
        return path

    def _make_rule(self, rules_dir: Path, slug: str = "test-rule"):
        rules_dir.mkdir(parents=True, exist_ok=True)
        post = frontmatter.Post(
            "## 설명\ntest\n\n## 출처\n\n## 검증 이력\n| 날짜 | 결과 | 성과 | 초과 |\n|------|------|------|------|\n",
            name="Test Rule",
            condition="test",
            confidence=0.5,
            hit_count=0,
            miss_count=0,
            status="active",
        )
        path = rules_dir / f"{slug}.md"
        path.write_text(frontmatter.dumps(post))
        return path

    def test_find_pending_old_enough(self, tmp_path):
        old_date = date.today() - timedelta(days=30)
        self._make_signal(tmp_path / "signals", old_date)

        tracker = VerificationTracker(tmp_path, {"markets": {}}, lookback_days=20)
        pending = tracker.find_pending()
        assert len(pending) == 1

    def test_find_pending_too_recent(self, tmp_path):
        recent_date = date.today() - timedelta(days=5)
        self._make_signal(tmp_path / "signals", recent_date)

        tracker = VerificationTracker(tmp_path, {"markets": {}}, lookback_days=20)
        pending = tracker.find_pending()
        assert len(pending) == 0

    def test_find_pending_already_verified(self, tmp_path):
        old_date = date.today() - timedelta(days=30)
        path = self._make_signal(tmp_path / "signals", old_date)
        post = frontmatter.load(path)
        post["verified"] = True
        path.write_text(frontmatter.dumps(post))

        tracker = VerificationTracker(tmp_path, {"markets": {}}, lookback_days=20)
        assert len(tracker.find_pending()) == 0

    def test_update_rule_confidence(self, tmp_path):
        rule_path = self._make_rule(tmp_path / "rules")

        tracker = VerificationTracker(tmp_path, {"markets": {"us": {"benchmark": "SPY"}}})
        tracker._update_rule(rule_path, date.today(), "HIT", 0.05, 0.02)

        post = frontmatter.load(rule_path)
        assert post["hit_count"] == 1
        assert post["miss_count"] == 0
        # Bayesian: (1+1)/(1+0+2) = 0.6667
        assert abs(post["confidence"] - 0.6667) < 0.01

    def test_deprecate_low_confidence(self, tmp_path):
        rule_path = self._make_rule(tmp_path / "rules")
        post = frontmatter.load(rule_path)
        post["hit_count"] = 1
        post["miss_count"] = 5
        rule_path.write_text(frontmatter.dumps(post))

        tracker = VerificationTracker(tmp_path, {"markets": {"us": {}}})
        tracker._update_rule(rule_path, date.today(), "MISS", -0.05, 0.02)

        post = frontmatter.load(rule_path)
        # (1+1)/(1+6+2) = 0.222
        assert post["confidence"] < 0.3
        assert post["status"] == "deprecated"
