#!/usr/bin/env python3
"""Backtest liquidation cascade reversal patterns.

Liquidation cascades have distinct signatures:
  1. Long wicks (price overshoots then reverts)
  2. Volume explosion (forced liquidations)
  3. Open Interest drop (positions wiped out)
  4. Funding rate extremes (crowded positioning)

This script tests multiple detection methods and their combinations.

Usage:
  python scripts/backtest_liquidation.py
  python scripts/backtest_liquidation.py --days 365
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


# ─── Data Fetching ───


def fetch_ohlcv(exchange, symbol: str, timeframe: str, days: int) -> pd.DataFrame:
    since_ms = exchange.parse8601(
        (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0) -
         pd.Timedelta(days=days)).isoformat()
    )
    all_data = []
    cursor = since_ms
    while True:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=1000)
        except Exception as e:
            print(f"  ⚠️ OHLCV: {e}")
            time.sleep(2)
            continue
        if not batch:
            break
        all_data.extend(batch)
        cursor = batch[-1][0] + 1
        if len(batch) < 1000:
            break
        time.sleep(0.15)

    df = pd.DataFrame(all_data, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    return df


def fetch_funding_rates(exchange, symbol: str, days: int) -> pd.DataFrame:
    """Fetch historical funding rates."""
    since_ms = exchange.parse8601(
        (datetime.now(timezone.utc) - pd.Timedelta(days=days)).isoformat()
    )
    all_data = []
    cursor = since_ms
    print("  펀딩비 수집...", end="", flush=True)
    while True:
        try:
            batch = exchange.fetch_funding_rate_history(symbol, since=cursor, limit=1000)
        except Exception as e:
            print(f" ⚠️ {e}")
            break
        if not batch:
            break
        all_data.extend(batch)
        cursor = batch[-1]["timestamp"] + 1
        if len(batch) < 1000:
            break
        time.sleep(0.15)

    if not all_data:
        print(" 없음")
        return pd.DataFrame(columns=["timestamp", "funding_rate"])

    records = [{"timestamp": pd.Timestamp(r["timestamp"], unit="ms", tz="UTC"),
                "funding_rate": r["fundingRate"]} for r in all_data]
    df = pd.DataFrame(records).drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f" {len(df)}개")
    return df


def fetch_open_interest(exchange, symbol: str, timeframe: str, days: int) -> pd.DataFrame:
    """Fetch historical open interest from Binance."""
    since_ms = exchange.parse8601(
        (datetime.now(timezone.utc) - pd.Timedelta(days=days)).isoformat()
    )
    all_data = []
    cursor = since_ms
    print("  OI 수집...", end="", flush=True)

    # Binance-specific: use public endpoint for OI history
    try:
        while True:
            try:
                # Use Binance's openInterestHist endpoint via CCXT
                params = {
                    "period": timeframe,
                    "limit": 500,
                    "startTime": cursor,
                }
                response = exchange.fapiPublicGetOpenInterestHist({
                    "symbol": symbol.replace("/", "").replace(":USDT", ""),
                    **params,
                })
            except Exception as e:
                # Fallback: try fetch_open_interest for current only
                print(f" ⚠️ OI history unavailable: {e}")
                break

            if not response:
                break

            for r in response:
                ts = int(r["timestamp"])
                all_data.append({
                    "timestamp": pd.Timestamp(ts, unit="ms", tz="UTC"),
                    "oi": float(r["sumOpenInterestValue"]),
                })

            cursor = int(response[-1]["timestamp"]) + 1
            if len(response) < 500:
                break
            time.sleep(0.15)
    except Exception as e:
        print(f" ⚠️ {e}")

    if not all_data:
        print(" 없음")
        return pd.DataFrame(columns=["timestamp", "oi"])

    df = pd.DataFrame(all_data).drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f" {len(df)}개")
    return df


def collect_all_data(symbol: str, days: int) -> pd.DataFrame:
    """Fetch and merge OHLCV + funding + OI."""
    import ccxt
    exchange = ccxt.binance({"options": {"defaultType": "swap"}})

    print(f"📡 {symbol} 데이터 수집 ({days}일)...")

    # OHLCV
    df = fetch_ohlcv(exchange, symbol, "1h", days)
    print(f"  OHLCV: {len(df)} candles")

    # Funding rates (every 8h on Binance)
    fr = fetch_funding_rates(exchange, symbol, days)
    if not fr.empty:
        # Forward-fill funding rate to hourly
        fr = fr.set_index("timestamp").resample("1h").ffill().reset_index()
        df = df.merge(fr, on="timestamp", how="left")
        df["funding_rate"] = df["funding_rate"].ffill()
    else:
        df["funding_rate"] = 0.0

    # Open Interest
    oi = fetch_open_interest(exchange, symbol, "1h", days)
    if not oi.empty:
        df = df.merge(oi, on="timestamp", how="left")
        df["oi"] = df["oi"].ffill()
    else:
        df["oi"] = np.nan

    print(f"  ✅ 최종: {len(df)} rows ({df['timestamp'].iloc[0].date()} ~ {df['timestamp'].iloc[-1].date()})")
    return df


# ─── Indicators ───


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    # Basic
    df["ma50"] = df["close"].rolling(50).mean()
    df["vol_avg20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = df["volume"] / df["vol_avg20"]

    # Candle anatomy
    df["body"] = (df["close"] - df["open"]).abs()
    df["total_range"] = df["high"] - df["low"]
    df["upper_wick"] = df["high"] - df[["open", "close"]].max(axis=1)
    df["lower_wick"] = df[["open", "close"]].min(axis=1) - df["low"]

    # Wick ratios
    df["lower_wick_ratio"] = df["lower_wick"] / df["total_range"].replace(0, np.nan)
    df["upper_wick_ratio"] = df["upper_wick"] / df["total_range"].replace(0, np.nan)

    # Price change
    df["pct_change"] = df["close"].pct_change() * 100
    df["range_pct"] = df["total_range"] / df["close"] * 100

    # ATR
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift(1)).abs(),
        (df["low"] - df["close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()
    df["atr_ratio"] = df["total_range"] / df["atr14"]  # how extreme is this bar

    # OI change
    if "oi" in df.columns and df["oi"].notna().any():
        df["oi_pct_change"] = df["oi"].pct_change() * 100
        df["oi_change_3h"] = (df["oi"] - df["oi"].shift(3)) / df["oi"].shift(3) * 100
    else:
        df["oi_pct_change"] = 0.0
        df["oi_change_3h"] = 0.0

    # Funding rate extremes
    df["fr_zscore"] = (df["funding_rate"] - df["funding_rate"].rolling(168).mean()) / \
                       df["funding_rate"].rolling(168).std().replace(0, np.nan)

    # RSI
    delta = df["close"].diff()
    gain = delta.where(delta > 0, 0.0).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    return df


# ─── Liquidation Cascade Patterns ───


def pattern_wick_reversal_long(df: pd.DataFrame, wick_thresh: float = 0.6, vol_mult: float = 2.0) -> pd.Series:
    """긴 아래꼬리 + 거래량 폭증 → 롱 청산 후 되돌림 진입.

    Logic: Forced longs got liquidated, pushing price down sharply.
    The long lower wick shows price recovered within the same bar.
    High volume confirms it was liquidation, not organic selling.
    """
    long_lower_wick = df["lower_wick_ratio"] >= wick_thresh
    high_volume = df["vol_ratio"] >= vol_mult
    # Close should be in upper half of candle (recovery)
    close_recovered = df["close"] > (df["high"] + df["low"]) / 2
    # Range should be meaningful (> 1.5x ATR)
    significant_move = df["atr_ratio"] >= 1.5
    return long_lower_wick & high_volume & close_recovered & significant_move


def pattern_wick_reversal_short(df: pd.DataFrame, wick_thresh: float = 0.6, vol_mult: float = 2.0) -> pd.Series:
    """긴 윗꼬리 + 거래량 폭증 → 숏 청산 후 되돌림 진입 (숏)."""
    long_upper_wick = df["upper_wick_ratio"] >= wick_thresh
    high_volume = df["vol_ratio"] >= vol_mult
    close_low = df["close"] < (df["high"] + df["low"]) / 2
    significant = df["atr_ratio"] >= 1.5
    return long_upper_wick & high_volume & close_low & significant


def pattern_oi_flush_long(df: pd.DataFrame, oi_drop: float = -3.0, price_drop: float = -2.0) -> pd.Series:
    """OI 급감 + 가격 급락 → 롱 청산 캐스케이드 후 반등 진입.

    When OI drops sharply with price, it means longs are being liquidated.
    Enter long after the flush is complete (next bar recovery).
    """
    oi_flushed = df["oi_change_3h"] <= oi_drop
    price_dropped = df["close"].pct_change(3) * 100 <= price_drop
    # Current bar shows recovery (bullish)
    recovering = df["close"] > df["open"]
    return oi_flushed & price_dropped & recovering


def pattern_oi_flush_short(df: pd.DataFrame, oi_drop: float = -3.0, price_rise: float = 2.0) -> pd.Series:
    """OI 급감 + 가격 급등 → 숏 청산 캐스케이드 후 되돌림 (숏)."""
    oi_flushed = df["oi_change_3h"] <= oi_drop
    price_pumped = df["close"].pct_change(3) * 100 >= price_rise
    recovering = df["close"] < df["open"]  # bearish candle = shorts recovering
    return oi_flushed & price_pumped & recovering


def pattern_funding_extreme_long(df: pd.DataFrame, z_thresh: float = -2.0) -> pd.Series:
    """펀딩비 극단적 음수 → 숏 과밀집, 롱 진입.

    Very negative funding = market is paying to be short.
    This means overcrowded shorts → squeeze potential.
    """
    extreme_negative = df["fr_zscore"] <= z_thresh
    # Price should be near recent low (actual dip, not already recovered)
    near_low = df["close"] <= df["close"].rolling(24).min() * 1.02
    return extreme_negative & near_low


def pattern_funding_extreme_short(df: pd.DataFrame, z_thresh: float = 2.0) -> pd.Series:
    """펀딩비 극단적 양수 → 롱 과밀집, 숏 진입."""
    extreme_positive = df["fr_zscore"] >= z_thresh
    near_high = df["close"] >= df["close"].rolling(24).max() * 0.98
    return extreme_positive & near_high


def pattern_cascade_exhaustion_long(df: pd.DataFrame) -> pd.Series:
    """연속 하락 후 소진 → 반등 진입.

    3+ bars of dropping, each with increasing volume,
    then a hammer/doji showing exhaustion.
    """
    # 3 consecutive drops
    drop1 = df["close"].shift(3) > df["close"].shift(2)
    drop2 = df["close"].shift(2) > df["close"].shift(1)
    drop3 = df["close"].shift(1) > df["low"].shift(1) * 1.001  # was dropping

    consecutive_drops = drop1 & drop2 & drop3

    # Volume escalating (each bar higher vol than previous)
    vol_escalating = (df["volume"].shift(1) > df["volume"].shift(2)) & \
                     (df["volume"].shift(2) > df["volume"].shift(3))

    # Current bar is a reversal candle: hammer-like (long lower wick, small body)
    hammer = (df["lower_wick_ratio"] > 0.4) & (df["close"] > df["open"])

    # Total drop was significant
    total_drop = (df["close"].shift(3) - df["low"].shift(1)) / df["close"].shift(3) * 100
    significant = total_drop > 2.0

    return consecutive_drops & vol_escalating & hammer & significant


def pattern_cascade_exhaustion_short(df: pd.DataFrame) -> pd.Series:
    """연속 상승 후 소진 → 하락 진입 (숏)."""
    rise1 = df["close"].shift(3) < df["close"].shift(2)
    rise2 = df["close"].shift(2) < df["close"].shift(1)
    rise3 = df["close"].shift(1) < df["high"].shift(1) * 0.999

    consecutive_rises = rise1 & rise2 & rise3
    vol_escalating = (df["volume"].shift(1) > df["volume"].shift(2)) & \
                     (df["volume"].shift(2) > df["volume"].shift(3))
    shooting_star = (df["upper_wick_ratio"] > 0.4) & (df["close"] < df["open"])
    total_rise = (df["high"].shift(1) - df["close"].shift(3)) / df["close"].shift(3) * 100
    significant = total_rise > 2.0

    return consecutive_rises & vol_escalating & shooting_star & significant


def pattern_composite_long(df: pd.DataFrame) -> pd.Series:
    """종합: 꼬리 반전 + (OI 감소 or 펀딩비 극단) → 고확신 롱.

    Requires wick reversal PLUS at least one confirming on-chain signal.
    """
    wick = pattern_wick_reversal_long(df, wick_thresh=0.5, vol_mult=1.5)
    oi_signal = df["oi_change_3h"] <= -2.0
    fr_signal = df["fr_zscore"] <= -1.5
    return wick & (oi_signal | fr_signal)


def pattern_composite_short(df: pd.DataFrame) -> pd.Series:
    """종합 숏: 윗꼬리 + (OI 감소 or 펀딩비 극단 양수)."""
    wick = pattern_wick_reversal_short(df, wick_thresh=0.5, vol_mult=1.5)
    oi_signal = df["oi_change_3h"] <= -2.0
    fr_signal = df["fr_zscore"] >= 1.5
    return wick & (oi_signal | fr_signal)


# ─── Simulation ───


@dataclass
class Trade:
    pattern: str
    direction: str
    entry_time: datetime
    entry_price: float
    exit_time: datetime | None = None
    exit_price: float = 0.0
    exit_reason: str = ""
    pnl_pct: float = 0.0
    bars_held: int = 0


@dataclass
class Result:
    pattern: str
    trades: list[Trade] = field(default_factory=list)

    @property
    def total(self) -> int: return len(self.trades)
    @property
    def wins(self) -> int: return sum(1 for t in self.trades if t.pnl_pct > 0)
    @property
    def win_rate(self) -> float: return self.wins / self.total if self.total else 0
    @property
    def avg_pnl(self) -> float: return float(np.mean([t.pnl_pct for t in self.trades])) if self.trades else 0
    @property
    def total_pnl(self) -> float: return sum(t.pnl_pct for t in self.trades)
    @property
    def profit_factor(self) -> float:
        gp = sum(t.pnl_pct for t in self.trades if t.pnl_pct > 0)
        gl = abs(sum(t.pnl_pct for t in self.trades if t.pnl_pct <= 0))
        return gp / gl if gl > 0 else float("inf")
    @property
    def max_dd(self) -> float:
        if not self.trades: return 0
        eq = np.cumsum([t.pnl_pct for t in self.trades])
        return float(np.min(eq - np.maximum.accumulate(eq)))
    @property
    def avg_bars(self) -> float:
        return float(np.mean([t.bars_held for t in self.trades])) if self.trades else 0
    @property
    def expectancy(self) -> float:
        """Expected $ per $ risked."""
        if not self.trades: return 0
        return self.avg_pnl


def simulate_trade(
    df: pd.DataFrame, idx: int, direction: str,
    tp_pct: float, sl_pct: float, max_hold: int,
    cost_bps: float = 8.0,
    entry_delay: int = 1,  # enter at idx + entry_delay bar's open
) -> Trade | None:
    entry_idx = idx + entry_delay
    if entry_idx >= len(df):
        return None

    entry_price = df.iloc[entry_idx]["open"]
    entry_time = df.iloc[entry_idx]["timestamp"]

    # Slippage
    slip = cost_bps / 2 / 10000
    if direction == "long":
        entry_price *= (1 + slip)
        tp_price = entry_price * (1 + tp_pct / 100)
        sl_price = entry_price * (1 - sl_pct / 100)
    else:
        entry_price *= (1 - slip)
        tp_price = entry_price * (1 - tp_pct / 100)
        sl_price = entry_price * (1 + sl_pct / 100)

    for j in range(entry_idx + 1, min(entry_idx + max_hold + 1, len(df))):
        h, l = df.iloc[j]["high"], df.iloc[j]["low"]
        bars = j - entry_idx

        if direction == "long":
            if l <= sl_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], sl_price, "sl",
                             -sl_pct - cost_bps / 10000 * 100, bars)
            if h >= tp_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], tp_price, "tp",
                             tp_pct - cost_bps / 10000 * 100, bars)
        else:
            if h >= sl_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], sl_price, "sl",
                             -sl_pct - cost_bps / 10000 * 100, bars)
            if l <= tp_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], tp_price, "tp",
                             tp_pct - cost_bps / 10000 * 100, bars)

    last_idx = min(entry_idx + max_hold, len(df) - 1)
    exit_price = df.iloc[last_idx]["close"]
    if direction == "long":
        pnl = (exit_price - entry_price) / entry_price * 100 - cost_bps / 100
    else:
        pnl = (entry_price - exit_price) / entry_price * 100 - cost_bps / 100

    return Trade("", direction, entry_time, entry_price,
                 df.iloc[last_idx]["timestamp"], exit_price, "timeout",
                 round(pnl, 4), last_idx - entry_idx)


def run_backtest(df: pd.DataFrame, mask: pd.Series, direction: str, name: str,
                 tp: float, sl: float, max_hold: int, cooldown: int = 4) -> Result:
    result = Result(pattern=name)
    last_entry = -cooldown - 1
    for idx in df.index[mask.fillna(False)]:
        if idx - last_entry < cooldown:
            continue
        trade = simulate_trade(df, idx, direction, tp, sl, max_hold)
        if trade:
            trade.pattern = name
            result.trades.append(trade)
            last_entry = idx
    return result


# ─── Main ───


def print_table(results: list[Result], label: str) -> None:
    print(f"\n{'='*90}")
    print(f"  ⚙️  {label}")
    print(f"{'='*90}")
    print(f"  {'패턴':<32s} {'N':>4s} {'승률':>7s} {'평균':>7s} {'총PnL':>8s} {'PF':>6s} {'MDD':>7s} {'보유':>5s}")
    print(f"  {'─'*32} {'─'*4} {'─'*7} {'─'*7} {'─'*8} {'─'*6} {'─'*7} {'─'*5}")

    for res in sorted(results, key=lambda r: -r.total_pnl):
        if res.total == 0:
            print(f"  {res.pattern:<32s}    — (신호 없음)")
            continue
        pf = f"{res.profit_factor:.2f}" if res.profit_factor < 100 else "∞"
        print(
            f"  {res.pattern:<32s} {res.total:>4d} {res.win_rate:>6.1%} "
            f"{res.avg_pnl:>+6.2f}% {res.total_pnl:>+7.1f}% {pf:>6s} "
            f"{res.max_dd:>+6.1f}% {res.avg_bars:>4.0f}h"
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--symbol", default="BTC/USDT:USDT")
    args = parser.parse_args()

    df = collect_all_data(args.symbol, args.days)
    df = add_indicators(df)

    valid_start = max(df["ma50"].first_valid_index() or 0, 168)  # need 168h for fr_zscore
    df_bt = df.iloc[valid_start:].reset_index(drop=True)

    has_oi = df_bt["oi"].notna().any()
    has_fr = (df_bt["funding_rate"] != 0).any()

    print(f"\n📐 구간: {df_bt['timestamp'].iloc[0].date()} ~ {df_bt['timestamp'].iloc[-1].date()}")
    print(f"   {len(df_bt)} candles | OI: {'✅' if has_oi else '❌'} | 펀딩비: {'✅' if has_fr else '❌'}")

    # ─── Define patterns ───
    patterns = {}

    # 1. Wick reversal (price action only)
    patterns["꼬리반전 롱 (wick≥60%)"] = (pattern_wick_reversal_long(df_bt, 0.6, 2.0), "long")
    patterns["꼬리반전 롱 (wick≥50%)"] = (pattern_wick_reversal_long(df_bt, 0.5, 1.8), "long")
    patterns["꼬리반전 롱 (wick≥70%)"] = (pattern_wick_reversal_long(df_bt, 0.7, 2.0), "long")
    patterns["꼬리반전 숏 (wick≥60%)"] = (pattern_wick_reversal_short(df_bt, 0.6, 2.0), "short")

    # 2. OI flush
    if has_oi:
        patterns["OI급감+급락 롱 (3%/2%)"] = (pattern_oi_flush_long(df_bt, -3.0, -2.0), "long")
        patterns["OI급감+급락 롱 (2%/1.5%)"] = (pattern_oi_flush_long(df_bt, -2.0, -1.5), "long")
        patterns["OI급감+급등 숏 (3%/2%)"] = (pattern_oi_flush_short(df_bt, -3.0, 2.0), "short")

    # 3. Funding extremes
    if has_fr:
        patterns["펀딩비극단 롱 (z≤-2)"] = (pattern_funding_extreme_long(df_bt, -2.0), "long")
        patterns["펀딩비극단 롱 (z≤-1.5)"] = (pattern_funding_extreme_long(df_bt, -1.5), "long")
        patterns["펀딩비극단 숏 (z≥2)"] = (pattern_funding_extreme_short(df_bt, 2.0), "short")

    # 4. Cascade exhaustion
    patterns["연속하락소진 롱"] = (pattern_cascade_exhaustion_long(df_bt), "long")
    patterns["연속상승소진 숏"] = (pattern_cascade_exhaustion_short(df_bt), "short")

    # 5. Composites
    if has_oi or has_fr:
        patterns["종합 롱 (꼬리+OI/FR)"] = (pattern_composite_long(df_bt), "long")
        patterns["종합 숏 (꼬리+OI/FR)"] = (pattern_composite_short(df_bt), "short")

    # 6. Wick + 50선 눌림 combo (cascade near MA50 support)
    from scripts.backtest_patterns_v2 import detect_pullback_50
    wick_long = pattern_wick_reversal_long(df_bt, 0.5, 1.5)
    near_ma50 = (df_bt["low"] <= df_bt["ma50"] * 1.02) & (df_bt["close"] > df_bt["ma50"])
    patterns["꼬리반전+MA50 지지"] = (wick_long & near_ma50, "long")

    # RSI oversold + wick
    rsi_oversold = df_bt["rsi"] <= 35
    patterns["꼬리반전+RSI과매도"] = (wick_long & rsi_oversold, "long")

    # ─── Run backtests ───
    configs = [
        ("단타 TP2/SL1 (24h)", 2.0, 1.0, 24),
        ("기본 TP3/SL1.5 (48h)", 3.0, 1.5, 48),
        ("스윙 TP5/SL2 (72h)", 5.0, 2.0, 72),
        # Mean reversion specific: tight TP, tight SL, short hold
        ("MR TP1.5/SL0.8 (12h)", 1.5, 0.8, 12),
        ("MR TP2/SL1 (8h)", 2.0, 1.0, 8),
    ]

    all_results = {}
    for label, tp, sl, hold in configs:
        results = []
        for name, (mask, direction) in patterns.items():
            res = run_backtest(df_bt, mask, direction, name, tp, sl, hold)
            results.append(res)
        all_results[label] = results
        print_table(results, label)

    # ─── Best patterns summary ───
    print(f"\n\n{'='*90}")
    print(f"  🏆 최적 패턴 × TP/SL 조합 TOP 10")
    print(f"{'='*90}")

    combo_results = []
    for label, results in all_results.items():
        for res in results:
            if res.total >= 3:
                combo_results.append((label, res))

    combo_results.sort(key=lambda x: -x[1].profit_factor)

    print(f"  {'패턴':<32s} {'세팅':<22s} {'N':>4s} {'승률':>7s} {'PF':>6s} {'총PnL':>8s} {'MDD':>7s}")
    print(f"  {'─'*32} {'─'*22} {'─'*4} {'─'*7} {'─'*6} {'─'*8} {'─'*7}")

    shown = set()
    for label, res in combo_results[:15]:
        key = f"{res.pattern}|{label}"
        if key in shown:
            continue
        shown.add(key)
        pf = f"{res.profit_factor:.2f}" if res.profit_factor < 100 else "∞"
        print(
            f"  {res.pattern:<32s} {label:<22s} {res.total:>4d} {res.win_rate:>6.1%} "
            f"{pf:>6s} {res.total_pnl:>+7.1f}% {res.max_dd:>+6.1f}%"
        )

    # Signal frequency
    print(f"\n  ── 패턴 발생 빈도 ──")
    for name, (mask, _) in sorted(patterns.items(), key=lambda x: -x[1][0].fillna(False).sum()):
        cnt = mask.fillna(False).sum()
        if cnt > 0:
            daily = cnt / (len(df_bt) / 24)
            print(f"  {name:<32s}: {cnt:>5d}회 ({daily:.2f}/일)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
