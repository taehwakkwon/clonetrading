"""Tests for the signals module."""

from __future__ import annotations

from pathlib import Path

import frontmatter
import pytest

from ct.signals.aggregator import SignalAggregator
from ct.signals.rule_matcher import RuleMatch, RuleMatcher


class TestSignalAggregator:
    def _match(self, name="test", action="buy AAPL", confidence=0.8, score=0.9):
        return RuleMatch(
            rule_name=name,
            rule_slug=name.lower().replace(" ", "-"),
            condition="test condition",
            action=action,
            confidence=confidence,
            match_score=score,
            reasoning="test",
        )

    def test_aggregate_single_rule(self):
        agg = SignalAggregator()
        matches = [self._match(action="buy AAPL 60%, buy MSFT 40%")]
        positions = agg.aggregate(matches)
        assert "AAPL" in positions
        assert "MSFT" in positions
        assert abs(sum(positions.values()) - 1.0) < 0.01

    def test_aggregate_multiple_rules(self):
        agg = SignalAggregator()
        matches = [
            self._match(name="r1", action="buy XLU,XLP,SHY", confidence=0.8, score=0.9),
            self._match(name="r2", action="buy AAPL", confidence=0.6, score=0.7),
        ]
        positions = agg.aggregate(matches)
        assert len(positions) >= 2

    def test_aggregate_empty(self):
        agg = SignalAggregator()
        positions = agg.aggregate([])
        assert positions == {}

    def test_parse_action_percentages(self):
        agg = SignalAggregator()
        positions = agg._parse_action("buy AAPL 30%, buy MSFT 70%")
        assert abs(positions["AAPL"] - 0.30) < 0.01
        assert abs(positions["MSFT"] - 0.70) < 0.01

    def test_parse_action_equal_weight(self):
        agg = SignalAggregator()
        positions = agg._parse_action("increase XLU, XLP, SHY")
        assert len(positions) == 3
        for v in positions.values():
            assert abs(v - 1 / 3) < 0.01

    def test_parse_action_no_tickers(self):
        agg = SignalAggregator()
        positions = agg._parse_action("reduce equity exposure")
        assert positions == {}

    def test_save_signal(self, tmp_path):
        agg = SignalAggregator()
        match = self._match()
        positions = {"AAPL": 0.6, "MSFT": 0.4}

        path = tmp_path / "signals" / "2026-04-04-us.md"
        agg.save_signal(path, "us", [match], positions)

        assert path.exists()
        post = frontmatter.load(path)
        assert post["market"] == "us"
        assert "AAPL" in post.content


class TestRuleMatcher:
    def test_load_active_rules(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()

        # Active rule for US
        post1 = frontmatter.Post("body", name="R1", condition="x", market=["us"], status="active")
        (rules_dir / "r1.md").write_text(frontmatter.dumps(post1))

        # Deprecated rule
        post2 = frontmatter.Post("body", name="R2", condition="y", market=["us"], status="deprecated")
        (rules_dir / "r2.md").write_text(frontmatter.dumps(post2))

        # KR-only rule
        post3 = frontmatter.Post("body", name="R3", condition="z", market=["kr"], status="active")
        (rules_dir / "r3.md").write_text(frontmatter.dumps(post3))

        matcher = RuleMatcher(tmp_path, {"matching_model": "test"})
        rules = matcher._load_active_rules("us")

        assert "r1" in rules
        assert "r2" not in rules  # deprecated
        assert "r3" not in rules  # wrong market

    def test_parse_scores_valid(self):
        matcher = RuleMatcher(Path("/tmp"), {"matching_model": "test"})
        raw = '[{"slug": "r1", "match_score": 0.85, "reasoning": "matches"}]'
        scores = matcher._parse_scores(raw)
        assert len(scores) == 1
        assert scores[0]["match_score"] == 0.85

    def test_parse_scores_invalid(self):
        matcher = RuleMatcher(Path("/tmp"), {"matching_model": "test"})
        scores = matcher._parse_scores("not json")
        assert scores == []
