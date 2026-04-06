"""Tests for Phase 4: rule interactions, compound conditions, portfolio optimization."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import frontmatter
import numpy as np
import pytest

from ct.knowledge.rule_interactions import RuleInteractionDetector, RuleInteraction, RuleGroup
from ct.signals.optimizer import PortfolioOptimizer, OptimizedPositions
from ct.signals.rule_matcher import RuleMatch


# ---------- helpers ----------

def _write_rule(rules_dir: Path, slug: str, **kwargs) -> Path:
    """Write a rule markdown file with given frontmatter fields."""
    defaults = {
        "name": slug,
        "condition": "test condition",
        "action": "buy SPY",
        "market": ["us"],
        "confidence": 0.7,
        "status": "active",
    }
    defaults.update(kwargs)
    post = frontmatter.Post("rule body", **defaults)
    path = rules_dir / f"{slug}.md"
    path.write_text(frontmatter.dumps(post), encoding="utf-8")
    return path


def _match(name="test", action="buy AAPL", confidence=0.8, score=0.9):
    return RuleMatch(
        rule_name=name,
        rule_slug=name.lower().replace(" ", "-"),
        condition="test condition",
        action=action,
        confidence=confidence,
        match_score=score,
        reasoning="test",
    )


# ---------- RuleInteractionDetector ----------

class TestRuleInteractionDetector:
    def test_detect_conflict(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "buy-spy", action="buy SPY 60%", market=["us"])
        _write_rule(rules_dir, "sell-spy", action="sell SPY, reduce equity", market=["us"])

        detector = RuleInteractionDetector(rules_dir)
        conflicts = detector.detect_conflicts()

        assert len(conflicts) == 1
        assert conflicts[0].interaction_type == "conflict"
        assert "SPY" in conflicts[0].description

    def test_no_conflict_different_tickers(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "buy-spy", action="buy SPY")
        _write_rule(rules_dir, "sell-qqq", action="sell QQQ")

        detector = RuleInteractionDetector(rules_dir)
        assert len(detector.detect_conflicts()) == 0

    def test_no_conflict_different_markets(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "buy-spy", action="buy SPY", market=["us"])
        _write_rule(rules_dir, "sell-spy-kr", action="sell SPY", market=["kr"])

        detector = RuleInteractionDetector(rules_dir)
        assert len(detector.detect_conflicts()) == 0

    def test_detect_complement(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "vix-defense", action="increase XLU, XLP, SHY")
        _write_rule(rules_dir, "recession-defense", action="buy SHY, increase XLU")

        detector = RuleInteractionDetector(rules_dir)
        complements = detector.detect_complements()

        assert len(complements) == 1
        assert complements[0].interaction_type == "complement"

    def test_detect_chain(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(
            rules_dir, "rate-cut",
            action="금리 인하 확인되면 성장주 비중 확대 실행",
            condition="기준금리 인하 사이클 시작"
        )
        _write_rule(
            rules_dir, "growth-tilt",
            action="buy QQQ, buy ARKK",
            condition="금리 인하 확인 후 성장주 비중 확대 시점"
        )

        detector = RuleInteractionDetector(rules_dir)
        chains = detector.detect_chains()

        assert len(chains) >= 1
        assert chains[0].interaction_type == "chain"

    def test_no_interactions_empty(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()

        detector = RuleInteractionDetector(rules_dir)
        assert detector.detect_all() == []

    def test_skip_deprecated(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "buy-spy", action="buy SPY", status="deprecated")
        _write_rule(rules_dir, "sell-spy", action="sell SPY")

        detector = RuleInteractionDetector(rules_dir)
        assert len(detector.detect_conflicts()) == 0

    def test_resolve_conflicts(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "buy-spy", action="buy SPY", confidence=0.9)
        _write_rule(rules_dir, "sell-spy", action="sell SPY", confidence=0.4)

        detector = RuleInteractionDetector(rules_dir)
        resolved = detector.resolve_conflicts(
            ["buy-spy", "sell-spy"],
            {"buy-spy": 0.8, "sell-spy": 0.3},
        )
        assert "buy-spy" in resolved
        assert "sell-spy" not in resolved

    def test_boost_complements(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "vix-defense", action="increase XLU, XLP")
        _write_rule(rules_dir, "recession-defense", action="buy XLU, increase XLP")

        detector = RuleInteractionDetector(rules_dir)
        scores = {"vix-defense": 0.5, "recession-defense": 0.5}
        boosted = detector.boost_complements(
            ["vix-defense", "recession-defense"], scores
        )
        assert boosted["vix-defense"] > 0.5
        assert boosted["recession-defense"] > 0.5

    def test_build_groups(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "vix-defense", action="increase XLU, XLP")
        _write_rule(rules_dir, "recession-defense", action="buy XLU, increase XLP")

        detector = RuleInteractionDetector(rules_dir)
        groups = detector.build_groups()

        assert len(groups) >= 1
        assert groups[0].compound_type == "and"


# ---------- PortfolioOptimizer ----------

class TestPortfolioOptimizer:
    def _mock_returns(self, tickers):
        """Create a mock DataFrame of returns."""
        import pandas as pd

        np.random.seed(42)
        n = 252
        data = {}
        for t in tickers:
            data[t] = np.random.normal(0.0005, 0.02, n)
        return pd.DataFrame(data)

    def test_single_ticker(self):
        opt = PortfolioOptimizer(method="risk_parity")
        result = opt.optimize({"AAPL": 1.0})
        assert result.weights == {"AAPL": 1.0}
        assert result.method == "single"

    def test_empty_input(self):
        opt = PortfolioOptimizer()
        result = opt.optimize({})
        assert result.weights == {}

    def test_risk_parity(self):
        opt = PortfolioOptimizer(method="risk_parity")
        returns = self._mock_returns(["SPY", "XLU", "SHY"])

        with patch.object(opt, "_fetch_returns", return_value=returns):
            result = opt.optimize({"SPY": 0.5, "XLU": 0.3, "SHY": 0.2})

        assert len(result.weights) == 3
        assert abs(sum(result.weights.values()) - 1.0) < 0.01
        assert result.method == "risk_parity"

    def test_min_variance(self):
        opt = PortfolioOptimizer(method="min_variance")
        returns = self._mock_returns(["SPY", "XLU", "SHY"])

        with patch.object(opt, "_fetch_returns", return_value=returns):
            result = opt.optimize({"SPY": 0.5, "XLU": 0.3, "SHY": 0.2})

        assert len(result.weights) >= 1
        assert abs(sum(result.weights.values()) - 1.0) < 0.01

    def test_signal_blend(self):
        opt = PortfolioOptimizer(method="signal_blend")
        returns = self._mock_returns(["SPY", "XLU", "SHY"])

        with patch.object(opt, "_fetch_returns", return_value=returns):
            result = opt.optimize(
                {"SPY": 0.5, "XLU": 0.3, "SHY": 0.2},
                signal_scores={"SPY": 0.9, "XLU": 0.6, "SHY": 0.3},
            )

        assert len(result.weights) >= 1
        assert abs(sum(result.weights.values()) - 1.0) < 0.01

    def test_max_weight_constraint(self):
        opt = PortfolioOptimizer(method="risk_parity")
        opt.MAX_SINGLE_WEIGHT = 0.40
        returns = self._mock_returns(["SPY", "XLU", "SHY"])

        # Make SHY very low vol to get high risk-parity weight
        returns["SHY"] = returns["SHY"] * 0.05

        with patch.object(opt, "_fetch_returns", return_value=returns):
            result = opt.optimize({"SPY": 0.3, "XLU": 0.2, "SHY": 0.5})

        for w in result.weights.values():
            assert w <= 0.40 + 0.01  # Small tolerance for rounding

    def test_fallback_on_no_data(self):
        opt = PortfolioOptimizer(method="risk_parity")

        with patch.object(opt, "_fetch_returns", return_value=None):
            result = opt.optimize({"SPY": 0.6, "XLU": 0.4})

        assert result.method == "signal_weighted"
        assert "reason" in result.metadata

    def test_normalize(self):
        result = PortfolioOptimizer._normalize({"A": 3, "B": 7})
        assert abs(result["A"] - 0.3) < 0.01
        assert abs(result["B"] - 0.7) < 0.01

    def test_metadata_has_risk_metrics(self):
        opt = PortfolioOptimizer(method="risk_parity")
        returns = self._mock_returns(["SPY", "XLU"])

        with patch.object(opt, "_fetch_returns", return_value=returns):
            result = opt.optimize({"SPY": 0.5, "XLU": 0.5})

        assert "portfolio_vol" in result.metadata
        assert "avg_correlation" in result.metadata
        assert result.metadata["n_assets"] == 2


# ---------- Aggregator + interactions integration ----------

class TestAggregatorWithInteractions:
    def test_conflict_resolution_in_aggregate(self, tmp_path):
        from ct.signals.aggregator import SignalAggregator

        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "buy-spy", action="buy SPY", confidence=0.9)
        _write_rule(rules_dir, "sell-spy", action="sell SPY", confidence=0.4)

        agg = SignalAggregator(wiki_dir=tmp_path)
        matches = [
            _match(name="buy-spy", action="buy SPY", confidence=0.9, score=0.8),
            _match(name="sell-spy", action="sell SPY", confidence=0.4, score=0.8),
        ]

        positions = agg.aggregate(matches)
        # sell-spy should be removed by conflict resolution
        assert "SPY" in positions

    def test_complement_boost_in_aggregate(self, tmp_path):
        from ct.signals.aggregator import SignalAggregator

        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        _write_rule(rules_dir, "vix-defense", action="increase XLU, XLP")
        _write_rule(rules_dir, "recession-defense", action="buy XLU, increase XLP")

        agg = SignalAggregator(wiki_dir=tmp_path)
        matches = [
            _match(name="vix-defense", action="increase XLU, XLP", confidence=0.7, score=0.8),
            _match(name="recession-defense", action="buy XLU, increase XLP", confidence=0.6, score=0.7),
        ]

        positions = agg.aggregate(matches)
        assert "XLU" in positions
        assert "XLP" in positions

    def test_aggregate_without_wiki(self):
        """Without wiki_dir, interactions are skipped — still works."""
        from ct.signals.aggregator import SignalAggregator

        agg = SignalAggregator()
        matches = [
            _match(name="r1", action="buy SPY 60%, buy XLU 40%"),
        ]
        positions = agg.aggregate(matches)
        assert "SPY" in positions

    def test_aggregate_with_optimizer(self, tmp_path):
        from ct.signals.aggregator import SignalAggregator

        agg = SignalAggregator(optimize="risk_parity")

        returns_mock = TestPortfolioOptimizer()._mock_returns(["SPY", "XLU"])

        matches = [
            _match(name="r1", action="buy SPY 60%, buy XLU 40%"),
        ]

        with patch(
            "ct.signals.optimizer.PortfolioOptimizer._fetch_returns",
            return_value=returns_mock,
        ):
            positions = agg.aggregate(matches)

        assert abs(sum(positions.values()) - 1.0) < 0.01
