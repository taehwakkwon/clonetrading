"""Tests for crypto futures pipeline: ingest, extraction, direction, aggregation, safety, verification."""

from __future__ import annotations

import sqlite3
import tempfile
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import frontmatter
import pytest

from ct.ingest.base import RawContent
from ct.signals.rule_matcher import RuleMatch
from ct.types import FuturesPosition, FuturesSignal


# ---------- helpers ----------

def _write_rule(rules_dir: Path, slug: str, **kwargs) -> Path:
    defaults = {
        "name": slug,
        "condition": "test",
        "action": "롱 BTC",
        "market": ["crypto"],
        "confidence": 0.7,
        "status": "active",
        "direction": "long",
    }
    defaults.update(kwargs)
    post = frontmatter.Post("rule body", **defaults)
    path = rules_dir / f"{slug}.md"
    path.write_text(frontmatter.dumps(post), encoding="utf-8")
    return path


def _make_match(
    name: str = "test-rule",
    action: str = "롱 진입 82000, TP 85000, SL 80000, 3배",
    confidence: float = 0.8,
    match_score: float = 0.9,
) -> RuleMatch:
    return RuleMatch(
        rule_name=name,
        rule_slug=name,
        condition="test",
        action=action,
        confidence=confidence,
        match_score=match_score,
        reasoning="test reasoning",
    )


# ---------- TestSqliteDbScraper ----------

class TestSqliteDbScraper:
    def test_fetch_from_db(self, tmp_path):
        """SqliteDbScraper reads rows from sqlite and converts to RawContent."""
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("""
            CREATE TABLE live_summaries (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_date TEXT NOT NULL,
                created_ts INTEGER NOT NULL,
                tags TEXT DEFAULT '',
                content TEXT NOT NULL,
                word_count INTEGER DEFAULT 0,
                scraped_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            INSERT INTO live_summaries VALUES
            ('id1', '테스트 제목', '2026-04-01', 0, '', '비트코인 분석 내용', 100, '2026-04-01')
        """)
        conn.execute("""
            INSERT INTO live_summaries VALUES
            ('id2', '제목2', '2026-04-02', 0, 'BTC', '두번째 내용', 200, '2026-04-02')
        """)
        conn.commit()
        conn.close()

        wiki_dir = tmp_path / "wiki"
        wiki_dir.mkdir()

        from ct.ingest.sqlite_db import SqliteDbScraper

        config = {
            "id": "test_source",
            "type": "sqlite_db",
            "db_path": str(db_path),
            "table": "live_summaries",
        }
        scraper = SqliteDbScraper(config, wiki_dir)
        items = scraper.fetch_new(since=datetime(2020, 1, 1))

        assert len(items) == 2
        assert items[0].source_id == "test_source"
        assert items[0].title == "테스트 제목"
        assert items[0].body == "비트코인 분석 내용"
        assert items[1].metadata["db_tags"] == "BTC"

    def test_fetch_since_filter(self, tmp_path):
        """Fetches only rows after since date."""
        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("""
            CREATE TABLE t (
                id TEXT PRIMARY KEY, title TEXT NOT NULL,
                created_date TEXT NOT NULL, created_ts INTEGER NOT NULL,
                tags TEXT DEFAULT '', content TEXT NOT NULL,
                word_count INTEGER DEFAULT 0, scraped_at TEXT NOT NULL
            )
        """)
        conn.execute("INSERT INTO t VALUES ('old', 'old', '2025-01-01', 0, '', 'old', 0, 'x')")
        conn.execute("INSERT INTO t VALUES ('new', 'new', '2026-04-01', 0, '', 'new', 0, 'x')")
        conn.commit()
        conn.close()

        wiki_dir = tmp_path / "wiki"
        wiki_dir.mkdir()

        from ct.ingest.sqlite_db import SqliteDbScraper

        config = {"id": "s", "type": "sqlite_db", "db_path": str(db_path), "table": "t"}
        scraper = SqliteDbScraper(config, wiki_dir)
        items = scraper.fetch_new(since=datetime(2026, 1, 1))

        assert len(items) == 1
        assert items[0].content_id == "new"


# ---------- TestCryptoFuturesExtraction ----------

class TestCryptoFuturesExtraction:
    def test_extract_with_crypto_market(self):
        """Extraction uses crypto futures prompt when market is crypto."""
        from ct.knowledge.rule_extractor import RuleExtractor

        mock_response = """[
            {
                "name": "쌍봉 숏",
                "condition": "비트코인 쌍봉 패턴",
                "action": "숏 진입, SL 고점+2%",
                "market": ["crypto"],
                "rationale": "기술적 분석",
                "direction": "short",
                "entry_zone": "83000-84000",
                "take_profit": "80000",
                "stop_loss": "85000",
                "max_leverage": 3
            }
        ]"""

        extractor = RuleExtractor({"backend": "claude_cli"})
        with patch("ct.llm.completion", return_value=mock_response):
            rules = extractor.extract(
                content="비트코인 차트 분석",
                title="테스트",
                source_id="test",
                source_ref="raw/test.md",
                existing_rules=[],
                market="crypto",
            )

        assert len(rules) == 1
        rule = rules[0]
        assert rule.direction == "short"
        assert rule.entry_zone == "83000-84000"
        assert rule.take_profit == "80000"
        assert rule.stop_loss == "85000"
        assert rule.max_leverage == 3

    def test_extract_us_market_no_futures_fields(self):
        """US market extraction doesn't require futures fields."""
        from ct.knowledge.rule_extractor import RuleExtractor

        mock_response = """[
            {"name": "VIX 급등", "condition": "VIX > 30", "action": "방어주 비중 확대", "market": ["us"], "rationale": "변동성"}
        ]"""

        extractor = RuleExtractor({})
        with patch("ct.llm.completion", return_value=mock_response):
            rules = extractor.extract("content", "title", "src", "ref", [], market="us")

        assert len(rules) == 1
        assert rules[0].direction == ""
        assert rules[0].max_leverage == 0


# ---------- TestDirectionExtractor ----------

class TestDirectionExtractor:
    def test_extract_direction(self, tmp_path):
        """DirectionExtractor reads recent raw files and returns DirectionBias."""
        raw_dir = tmp_path / "wiki" / "raw" / "bulljangdantawang"
        raw_dir.mkdir(parents=True)

        # Write 2 raw files
        for i, (d, body) in enumerate([
            ("2026-04-02", "비트코인 상승 전망, 롱 포지션 유지"),
            ("2026-04-01", "비트코인 조정 가능, 관망"),
        ]):
            post = frontmatter.Post(body, title=f"제목{i}", date=d, source_id="bulljangdantawang", compiled=False)
            (raw_dir / f"{d}-test{i}.md").write_text(frontmatter.dumps(post), encoding="utf-8")

        mock_response = """{
            "direction": "long",
            "confidence": 0.8,
            "key_levels": {"support": [80000], "resistance": [85000]},
            "entry_zone": "82000",
            "stop_loss": "79000",
            "take_profit": "86000",
            "reasoning": "상승 추세"
        }"""

        from ct.signals.direction_extractor import DirectionExtractor

        extractor = DirectionExtractor(tmp_path / "wiki", {}, source_id="bulljangdantawang")
        with patch("ct.llm.completion", return_value=mock_response):
            bias = extractor.extract(n_recent=2)

        assert bias is not None
        assert bias.direction == "long"
        assert bias.confidence == 0.8
        assert bias.key_levels["support"] == [80000]

    def test_extract_no_files(self, tmp_path):
        """Returns None if no raw files exist."""
        from ct.signals.direction_extractor import DirectionExtractor

        extractor = DirectionExtractor(tmp_path / "wiki", {})
        result = extractor.extract()
        assert result is None


# ---------- TestFuturesSignalAggregator ----------

class TestFuturesSignalAggregator:
    def test_direction_voting_long(self):
        """Long direction wins when most rules vote long."""
        from ct.signals.aggregator import FuturesSignalAggregator

        matches = [
            _make_match("r1", "롱 진입 82000, TP 85000, SL 80000, 3배", 0.9, 0.9),
            _make_match("r2", "롱 BTC, 목표 86000", 0.7, 0.8),
            _make_match("r3", "숏 진입, SL 84000", 0.5, 0.6),
        ]

        agg = FuturesSignalAggregator(safety_config={"max_leverage": 5})
        signal = agg.aggregate(matches)

        assert signal is not None
        assert signal.direction == "long"
        assert signal.leverage <= 5

    def test_direction_voting_short(self):
        """Short direction wins."""
        from ct.signals.aggregator import FuturesSignalAggregator

        matches = [
            _make_match("r1", "숏 진입, SL 84000", 0.9, 0.9),
            _make_match("r2", "short 3x, TP 78000", 0.8, 0.8),
        ]

        agg = FuturesSignalAggregator()
        signal = agg.aggregate(matches)

        assert signal is not None
        assert signal.direction == "short"

    def test_flat_when_no_matches(self):
        """Returns None with empty matches and no bias."""
        from ct.signals.aggregator import FuturesSignalAggregator

        agg = FuturesSignalAggregator()
        assert agg.aggregate([]) is None

    def test_streamer_bias_influence(self):
        """Streamer bias adds to direction voting."""
        from ct.signals.aggregator import FuturesSignalAggregator
        from ct.signals.direction_extractor import DirectionBias

        matches = [
            _make_match("r1", "관망", 0.5, 0.5),
        ]
        bias = DirectionBias(
            direction="long", confidence=0.9,
            entry_zone="82000", stop_loss="80000", take_profit="86000",
        )

        agg = FuturesSignalAggregator()
        signal = agg.aggregate(matches, streamer_bias=bias)

        assert signal is not None
        assert signal.direction == "long"
        # Streamer levels should be used
        assert signal.entry == 82000.0

    def test_leverage_cap(self):
        """Leverage is capped by safety config."""
        from ct.signals.aggregator import FuturesSignalAggregator

        matches = [
            _make_match("r1", "롱 10배", 0.9, 0.9),
        ]
        agg = FuturesSignalAggregator(safety_config={"max_leverage": 3})
        signal = agg.aggregate(matches)

        assert signal is not None
        assert signal.leverage <= 3


# ---------- TestFuturesTradeSafety ----------

class TestFuturesTradeSafety:
    def test_leverage_cap_reject(self):
        """Rejects signals with leverage above max."""
        from ct.broker.safety import FuturesTradeSafety

        safety = FuturesTradeSafety({"max_leverage": 5})
        signal = FuturesSignal(direction="long", size=0.1, entry=82000, tp=85000, sl=80000, leverage=10, confidence=0.8)

        passed, warnings, _ = safety.check(signal, 10000, 10000, 82000)
        assert not passed
        assert any("레버리지" in w for w in warnings)

    def test_within_limits(self):
        """Passes with conservative parameters."""
        from ct.broker.safety import FuturesTradeSafety

        safety = FuturesTradeSafety({"max_leverage": 5, "max_single_order": 10000})
        signal = FuturesSignal(direction="long", size=0.1, entry=82000, tp=85000, sl=80000, leverage=3, confidence=0.8)

        passed, warnings, exposure = safety.check(signal, 10000, 10000, 82000)
        assert passed
        assert exposure == 1.0

    def test_drawdown_reduces_exposure(self):
        """Drawdown guard reduces exposure multiplier."""
        from ct.broker.safety import FuturesTradeSafety

        safety = FuturesTradeSafety({"max_leverage": 5, "max_single_order": 10000, "drawdown_limit": -0.25})
        signal = FuturesSignal(direction="long", size=0.1, entry=82000, tp=85000, sl=80000, leverage=2, confidence=0.8)

        # 20% drawdown — should reduce exposure
        passed, warnings, exposure = safety.check(signal, 8000, 10000, 82000)
        assert passed
        assert exposure < 1.0


# ---------- TestCryptoVerification ----------

class TestCryptoVerification:
    def _make_tracker_with_mock_ccxt(self, mock_ohlcv):
        """Create tracker and mock ccxt inside _get_crypto_return."""
        from ct.verify.tracker import VerificationTracker

        tracker = VerificationTracker.__new__(VerificationTracker)
        tracker.market_config = {}

        mock_exchange = MagicMock()
        mock_exchange.parse8601.return_value = 0
        mock_exchange.fetch_ohlcv.return_value = mock_ohlcv

        mock_ccxt_module = MagicMock()
        mock_ccxt_module.binance.return_value = mock_exchange

        return tracker, mock_ccxt_module

    def test_long_tp_hit(self):
        """Long direction + price reached TP = HIT."""
        mock_ohlcv = [
            [0, 80000, 80500, 79500, 80000, 100],
            [1, 80000, 82000, 79800, 81500, 100],
            [2, 81500, 85500, 81000, 85000, 100],  # TP hit at high 85500
        ]

        tracker, mock_ccxt_mod = self._make_tracker_with_mock_ccxt(mock_ohlcv)

        with patch.dict("sys.modules", {"ccxt": mock_ccxt_mod}):
            result = tracker._get_crypto_return(
                "BTC/USDT:USDT", date(2026, 4, 1), "long", tp=85000, sl=78000,
            )
            assert result is True

    def test_short_sl_hit(self):
        """Short direction + price goes up to SL = MISS."""
        mock_ohlcv = [
            [0, 83000, 83500, 82500, 83000, 100],
            [1, 83000, 85500, 82800, 85000, 100],  # SL hit at high 85500
        ]

        tracker, mock_ccxt_mod = self._make_tracker_with_mock_ccxt(mock_ohlcv)

        with patch.dict("sys.modules", {"ccxt": mock_ccxt_mod}):
            result = tracker._get_crypto_return(
                "BTC/USDT:USDT", date(2026, 4, 1), "short", tp=80000, sl=85000,
            )
            assert result is False

    def test_neither_tp_sl_direction_check(self):
        """If neither TP nor SL hit, checks final price vs direction."""
        mock_ohlcv = [
            [0, 82000, 82500, 81500, 82000, 100],
            [1, 82000, 83000, 81800, 82500, 100],
            [2, 82500, 83500, 82000, 83000, 100],
        ]

        tracker, mock_ccxt_mod = self._make_tracker_with_mock_ccxt(mock_ohlcv)

        with patch.dict("sys.modules", {"ccxt": mock_ccxt_mod}):
            result = tracker._get_crypto_return(
                "BTC/USDT:USDT", date(2026, 4, 1), "long", tp=90000, sl=75000,
            )
            assert result is True


# ---------- TestRuleMergerFuturesFields ----------

class TestRuleMergerFuturesFields:
    def test_creates_rule_with_futures_frontmatter(self, tmp_path):
        """RuleMerger includes direction/entry_zone/tp/sl in frontmatter."""
        from ct.knowledge.rule_extractor import ExtractedRule
        from ct.knowledge.rule_merger import RuleMerger

        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        merger = RuleMerger(rules_dir)

        rule = ExtractedRule(
            name="쌍봉 숏",
            condition="비트코인 쌍봉",
            action="숏 진입",
            market=["crypto"],
            rationale="기술적",
            source_id="test",
            source_ref="raw/test.md",
            direction="short",
            entry_zone="84000-85000",
            take_profit="80000",
            stop_loss="86000",
            max_leverage=3,
        )

        result = merger.merge(rule)
        assert result.action == "new"

        # Read back and verify
        post = frontmatter.load(result.path)
        assert post["direction"] == "short"
        assert post["entry_zone"] == "84000-85000"
        assert post["take_profit"] == "80000"
        assert post["stop_loss"] == "86000"
        assert post["max_leverage"] == 3
