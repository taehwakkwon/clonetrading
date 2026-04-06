"""Tests for regime detection module."""

import numpy as np
import pytest

from ct.signals.regime import RegimeDetector, RegimeState, Trend


def _bull_closes(n=300, start=100):
    """Steadily rising prices — should trigger bull regime."""
    return np.linspace(start, start * 2, n)


def _bear_closes(n=300, start=200):
    """Steadily falling prices — should trigger bear regime."""
    return np.linspace(start, start * 0.5, n)


class TestATH:
    def test_bull_near_ath(self):
        closes = _bull_closes()
        r = RegimeDetector(method="ath_20pct").detect(closes)
        assert r.trend == Trend.BULL
        assert r.indicator_name == "ath_20pct"
        assert r.confidence > 0.5

    def test_bear_far_from_ath(self):
        # ATH at 200, current at 140 → 30% away → bear
        closes = np.concatenate([_bull_closes(100, 100), _bear_closes(100, 200)])
        r = RegimeDetector(method="ath_20pct").detect(closes)
        assert r.trend == Trend.BEAR

    def test_config_override_threshold(self):
        # With a very tight threshold (5%), even small distance = bear
        closes = _bull_closes(200)
        closes[-1] = closes.max() * 0.92  # 8% from ATH
        r = RegimeDetector(method="ath_20pct", config={"ath_threshold": 0.05}).detect(closes)
        assert r.trend == Trend.BEAR


class TestReturn60:
    def test_bull_positive_return(self):
        closes = _bull_closes()
        r = RegimeDetector(method="return_60d").detect(closes)
        assert r.trend == Trend.BULL
        assert r.indicator_values.get("return_60d_pct", 0) > 0

    def test_bear_negative_return(self):
        closes = _bear_closes()
        r = RegimeDetector(method="return_60d").detect(closes)
        assert r.trend == Trend.BEAR

    def test_insufficient_data(self):
        closes = np.array([100.0] * 30)
        r = RegimeDetector(method="return_60d").detect(closes)
        assert r.trend == Trend.NEUTRAL
        assert r.confidence == 0.0


class TestMA200:
    def test_bull_above_ma(self):
        closes = _bull_closes()
        r = RegimeDetector(method="price_above_ma200").detect(closes)
        assert r.trend == Trend.BULL
        assert "ma200" in r.indicator_values

    def test_bear_below_ma(self):
        closes = _bear_closes()
        r = RegimeDetector(method="price_above_ma200").detect(closes)
        assert r.trend == Trend.BEAR

    def test_insufficient_data(self):
        closes = np.array([100.0] * 100)
        r = RegimeDetector(method="price_above_ma200").detect(closes)
        assert r.trend == Trend.NEUTRAL


class TestComposite:
    def test_majority_bull(self):
        # Strong bull: all 3 should vote bull
        closes = _bull_closes()
        r = RegimeDetector(method="composite").detect(closes)
        assert r.trend == Trend.BULL
        assert r.indicator_name == "composite"
        assert r.confidence > 0

    def test_majority_bear(self):
        closes = _bear_closes()
        r = RegimeDetector(method="composite").detect(closes)
        assert r.trend == Trend.BEAR

    def test_has_all_indicator_values(self):
        closes = _bull_closes()
        r = RegimeDetector(method="composite").detect(closes)
        # Composite merges all sub-indicator values
        assert "ath" in r.indicator_values
        assert "return_60d_pct" in r.indicator_values
        assert "ma200" in r.indicator_values


class TestEdgeCases:
    def test_unknown_method_raises(self):
        with pytest.raises(ValueError, match="Unknown regime method"):
            RegimeDetector(method="hmm")

    def test_highs_used_for_ath(self):
        closes = np.array([100.0] * 300)
        highs = np.array([120.0] * 300)
        r = RegimeDetector(method="ath_20pct").detect(closes, highs)
        # ATH from highs=120, close=100, distance=16.7% < 20% → bull
        assert r.trend == Trend.BULL
        assert r.indicator_values["ath"] == 120.0

    def test_regime_state_fields(self):
        closes = _bull_closes()
        r = RegimeDetector(method="composite").detect(closes)
        assert isinstance(r, RegimeState)
        assert isinstance(r.trend, Trend)
        assert 0 <= r.confidence <= 1
        assert isinstance(r.indicator_values, dict)
