#!/usr/bin/env python3
"""Backtest v2 — realistic patterns only, with confirmation delay.

Changes from v1:
  - Removed volume_spike as standalone signal (unreliable: liquidation cascades)
  - Volume used only as confirmation filter (not trigger)
  - Added entry delay options: 0, 1, 2 bar confirmation
  - Added spread/slippage cost model
  - Relaxed nieun/gun pattern parameters
  - Added RSI filter options
  - Tests multiple parameter combinations

Usage:
  python scripts/backtest_patterns_v2.py
  python scripts/backtest_patterns_v2.py --days 730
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


# ─── Data ───


def fetch_ohlcv(symbol: str = "BTC/USDT:USDT", timeframe: str = "1h", days: int = 365) -> pd.DataFrame:
    import ccxt
    exchange = ccxt.binance({"options": {"defaultType": "swap"}})
    since_ms = exchange.parse8601(
        (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0) -
         pd.Timedelta(days=days)).isoformat()
    )
    all_data = []
    cursor = since_ms
    print(f"📡 {symbol} {timeframe} 데이터 수집 ({days}일)...", flush=True)
    while True:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=1000)
        except Exception as e:
            print(f"  ⚠️ {e}, retry...")
            time.sleep(2)
            continue
        if not batch:
            break
        all_data.extend(batch)
        cursor = batch[-1][0] + 1
        if len(batch) < 1000:
            break
        time.sleep(0.2)

    df = pd.DataFrame(all_data, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f"  ✅ {len(df)} candles ({df['timestamp'].iloc[0].date()} ~ {df['timestamp'].iloc[-1].date()})")
    return df


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ma25"] = df["close"].rolling(25).mean()
    df["ma50"] = df["close"].rolling(50).mean()
    df["ma200"] = df["close"].rolling(200).mean()
    df["vol_avg20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = df["volume"] / df["vol_avg20"]

    # ATR(14)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift(1)).abs(),
        (df["low"] - df["close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()

    # RSI(14)
    delta = df["close"].diff()
    gain = delta.where(delta > 0, 0.0).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    # Bollinger Bands
    df["bb_mid"] = df["close"].rolling(20).mean()
    bb_std = df["close"].rolling(20).std()
    df["bb_upper"] = df["bb_mid"] + 2 * bb_std
    df["bb_lower"] = df["bb_mid"] - 2 * bb_std

    return df


# ─── Pattern Detection (realistic) ───


def detect_pullback_50(df: pd.DataFrame, confirm_bars: int = 1) -> pd.Series:
    """50선 눌림 with confirmation: N consecutive bars closing above MA50 after touch."""
    above_ma50 = df["close"].shift(2 + confirm_bars) > df["ma50"].shift(2 + confirm_bars)
    touch_ma50 = (df["low"].shift(1 + confirm_bars) <= df["ma50"].shift(1 + confirm_bars) * 1.005) & \
                 (df["low"].shift(1 + confirm_bars) >= df["ma50"].shift(1 + confirm_bars) * 0.99)

    # Confirm: last N bars all closed above MA50 with bullish momentum
    confirmed = pd.Series(True, index=df.index)
    for i in range(confirm_bars):
        confirmed &= df["close"].shift(i) > df["ma50"].shift(i)

    # Current bar is bullish
    bullish = df["close"] > df["open"]

    return above_ma50 & touch_ma50 & confirmed & bullish


def detect_pullback_50_vol(df: pd.DataFrame, confirm_bars: int = 1) -> pd.Series:
    """50선 눌림 + 거래량 확인 (거래량 >= 평균의 1.3배)."""
    base = detect_pullback_50(df, confirm_bars)
    vol_confirm = df["vol_ratio"] >= 1.3
    return base & vol_confirm


def detect_nieun_relaxed(df: pd.DataFrame) -> pd.Series:
    """니은자(ㄴ) 패턴 — relaxed parameters for more signals.

    - 하락: 3% over 15 bars (not 5% over 20)
    - 횡보: 5 bars, range < 3% (not 10 bars, 2%)
    - 돌파: close above consolidation high
    """
    lookback = 15
    flat_bars = 5
    drop_pct = 3.0
    flat_range_pct = 3.0

    highest = df["high"].rolling(lookback).max()
    drop_from_high = (highest - df["low"]) / highest * 100
    had_drop = drop_from_high.shift(flat_bars) > drop_pct

    flat_high = df["high"].rolling(flat_bars).max()
    flat_low = df["low"].rolling(flat_bars).min()
    flat_range = (flat_high - flat_low) / flat_low * 100
    is_flat = flat_range.shift(1) < flat_range_pct

    breakout = (df["close"] > flat_high.shift(1)) & (df["close"] > df["open"])

    return had_drop & is_flat & breakout


def detect_gun_relaxed(df: pd.DataFrame) -> pd.Series:
    """권총 패턴 (V-shape) — relaxed: 5% drop over 3-5 bars, 2.5% bounce."""
    # Check drop over 3, 4, or 5 bars
    drop_3 = (df["high"].shift(3) - df["low"].shift(1)) / df["high"].shift(3) * 100
    drop_4 = (df["high"].shift(4) - df["low"].shift(1)) / df["high"].shift(4) * 100
    drop_5 = (df["high"].shift(5) - df["low"].shift(1)) / df["high"].shift(5) * 100
    had_drop = (drop_3 > 5.0) | (drop_4 > 5.0) | (drop_5 > 5.0)

    bounce = (df["close"] - df["low"].shift(1)) / df["low"].shift(1) * 100
    strong_bounce = bounce > 2.5

    bullish = df["close"] > df["open"]

    return had_drop & strong_bounce & bullish


def detect_golden_cross(df: pd.DataFrame) -> pd.Series:
    prev_below = df["ma50"].shift(1) <= df["ma200"].shift(1)
    curr_above = df["ma50"] > df["ma200"]
    return prev_below & curr_above


def detect_death_cross(df: pd.DataFrame) -> pd.Series:
    prev_above = df["ma50"].shift(1) >= df["ma200"].shift(1)
    curr_below = df["ma50"] < df["ma200"]
    return prev_above & curr_below


def detect_ma50_trend_long(df: pd.DataFrame) -> pd.Series:
    """MA50 위에서 눌림 + RSI 30-60 구간 (과매수 아닌 눌림)."""
    above_ma50 = df["close"] > df["ma50"]
    touch_zone = df["low"] <= df["ma50"] * 1.01  # 1% 이내 접근
    rsi_ok = (df["rsi"] >= 30) & (df["rsi"] <= 60)
    bullish = df["close"] > df["open"]
    return above_ma50 & touch_zone & rsi_ok & bullish


def detect_bb_squeeze_breakout(df: pd.DataFrame) -> pd.Series:
    """볼린저 밴드 수축 후 상단 돌파 — 횡보 후 추세 시작."""
    bb_width = (df["bb_upper"] - df["bb_lower"]) / df["bb_mid"]
    bb_narrow = bb_width < bb_width.rolling(50).quantile(0.2)  # 하위 20%
    breakout = df["close"] > df["bb_upper"]
    was_narrow = bb_narrow.shift(1) | bb_narrow.shift(2) | bb_narrow.shift(3)
    return was_narrow & breakout


# ─── Trade Simulation ───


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
    def total(self) -> int:
        return len(self.trades)
    @property
    def wins(self) -> int:
        return sum(1 for t in self.trades if t.pnl_pct > 0)
    @property
    def win_rate(self) -> float:
        return self.wins / self.total if self.total else 0
    @property
    def avg_pnl(self) -> float:
        return float(np.mean([t.pnl_pct for t in self.trades])) if self.trades else 0
    @property
    def total_pnl(self) -> float:
        return sum(t.pnl_pct for t in self.trades)
    @property
    def profit_factor(self) -> float:
        gp = sum(t.pnl_pct for t in self.trades if t.pnl_pct > 0)
        gl = abs(sum(t.pnl_pct for t in self.trades if t.pnl_pct <= 0))
        return gp / gl if gl > 0 else float("inf")
    @property
    def max_dd(self) -> float:
        if not self.trades:
            return 0
        eq = np.cumsum([t.pnl_pct for t in self.trades])
        return float(np.min(eq - np.maximum.accumulate(eq)))
    @property
    def avg_bars(self) -> float:
        return float(np.mean([t.bars_held for t in self.trades])) if self.trades else 0
    @property
    def sharpe(self) -> float:
        """Annualized Sharpe (assume 1h bars, 8766h/yr)."""
        if len(self.trades) < 2:
            return 0
        rets = [t.pnl_pct for t in self.trades]
        if np.std(rets) == 0:
            return 0
        return float(np.mean(rets) / np.std(rets) * np.sqrt(8766 / max(self.avg_bars, 1)))


def simulate_trade(
    df: pd.DataFrame, idx: int, direction: str,
    tp_pct: float, sl_pct: float, max_hold: int,
    cost_bps: float = 8.0,  # round-trip cost: 4bps taker * 2
) -> Trade | None:
    """Simulate trade with cost model."""
    if idx + 1 >= len(df):
        return None

    entry_idx = idx + 1
    entry_price = df.iloc[entry_idx]["open"]
    entry_time = df.iloc[entry_idx]["timestamp"]

    # Apply entry slippage (half of cost)
    slip = cost_bps / 2 / 10000
    if direction == "long":
        entry_price *= (1 + slip)
    else:
        entry_price *= (1 - slip)

    if direction == "long":
        tp_price = entry_price * (1 + tp_pct / 100)
        sl_price = entry_price * (1 - sl_pct / 100)
    else:
        tp_price = entry_price * (1 - tp_pct / 100)
        sl_price = entry_price * (1 + sl_pct / 100)

    for j in range(entry_idx + 1, min(entry_idx + max_hold + 1, len(df))):
        high = df.iloc[j]["high"]
        low = df.iloc[j]["low"]
        bars = j - entry_idx

        if direction == "long":
            # Check SL first (conservative: if both hit in same bar, assume SL)
            if low <= sl_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], sl_price, "sl",
                             -sl_pct - cost_bps / 10000 * 100, bars)
            if high >= tp_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], tp_price, "tp",
                             tp_pct - cost_bps / 10000 * 100, bars)
        else:
            if high >= sl_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], sl_price, "sl",
                             -sl_pct - cost_bps / 10000 * 100, bars)
            if low <= tp_price:
                return Trade("", direction, entry_time, entry_price,
                             df.iloc[j]["timestamp"], tp_price, "tp",
                             tp_pct - cost_bps / 10000 * 100, bars)

    # Timeout
    last_idx = min(entry_idx + max_hold, len(df) - 1)
    exit_price = df.iloc[last_idx]["close"]
    if direction == "long":
        pnl = (exit_price - entry_price) / entry_price * 100 - cost_bps / 100
    else:
        pnl = (entry_price - exit_price) / entry_price * 100 - cost_bps / 100
    return Trade("", direction, entry_time, entry_price,
                 df.iloc[last_idx]["timestamp"], exit_price, "timeout",
                 round(pnl, 4), last_idx - entry_idx)


def backtest_pattern(
    df: pd.DataFrame, mask: pd.Series, direction: str, name: str,
    tp_pct: float, sl_pct: float, max_hold: int,
    cooldown: int = 6, cost_bps: float = 8.0,
) -> Result:
    result = Result(pattern=name)
    last_entry = -cooldown - 1
    for idx in df.index[mask.fillna(False)]:
        if idx - last_entry < cooldown:
            continue
        trade = simulate_trade(df, idx, direction, tp_pct, sl_pct, max_hold, cost_bps)
        if trade:
            trade.pattern = name
            result.trades.append(trade)
            last_entry = idx
    return result


# ─── Main ───


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--symbol", default="BTC/USDT:USDT")
    args = parser.parse_args()

    df = fetch_ohlcv(args.symbol, "1h", args.days)
    df = add_indicators(df)
    valid_start = df["ma200"].first_valid_index() or 0
    df_bt = df.iloc[valid_start:].reset_index(drop=True)

    print(f"\n📐 구간: {df_bt['timestamp'].iloc[0].date()} ~ {df_bt['timestamp'].iloc[-1].date()}")
    print(f"   {len(df_bt)} candles | 수수료: 8bps (왕복)")

    # ─── Patterns ───
    patterns = {
        "50선 눌림 (확인0봉)": (detect_pullback_50(df_bt, 0), "long"),
        "50선 눌림 (확인1봉)": (detect_pullback_50(df_bt, 1), "long"),
        "50선 눌림 (확인2봉)": (detect_pullback_50(df_bt, 2), "long"),
        "50눌림+거래량 (확인1봉)": (detect_pullback_50_vol(df_bt, 1), "long"),
        "니은자 ㄴ (완화)": (detect_nieun_relaxed(df_bt), "long"),
        "권총 V반등 (완화)": (detect_gun_relaxed(df_bt), "long"),
        "골든크로스": (detect_golden_cross(df_bt), "long"),
        "데드크로스 (숏)": (detect_death_cross(df_bt), "short"),
        "MA50+RSI눌림": (detect_ma50_trend_long(df_bt), "long"),
        "BB수축 돌파": (detect_bb_squeeze_breakout(df_bt), "long"),
    }

    # Add combos
    nieun = detect_nieun_relaxed(df_bt)
    gun = detect_gun_relaxed(df_bt)
    pullback1 = detect_pullback_50(df_bt, 1)
    ma50_rsi = detect_ma50_trend_long(df_bt)
    vol_ok = df_bt["vol_ratio"] >= 1.3

    patterns["니은자+거래량"] = (nieun & vol_ok, "long")
    patterns["권총+거래량"] = (gun & vol_ok, "long")
    patterns["50눌림+RSI필터"] = (pullback1 & (df_bt["rsi"] >= 35) & (df_bt["rsi"] <= 55), "long")

    # ─── Parameter grid ───
    configs = [
        {"label": "단타 TP2/SL1", "tp": 2.0, "sl": 1.0, "hold": 48},
        {"label": "기본 TP3/SL1.5", "tp": 3.0, "sl": 1.5, "hold": 72},
        {"label": "스윙 TP5/SL2", "tp": 5.0, "sl": 2.0, "hold": 96},
    ]

    for cfg in configs:
        print(f"\n\n{'='*85}")
        print(f"  ⚙️  {cfg['label']}  (TP={cfg['tp']}% / SL={cfg['sl']}% / MaxHold={cfg['hold']}h)")
        print(f"{'='*85}")
        print(f"  {'패턴':<28s} {'N':>4s} {'승률':>7s} {'평균':>7s} {'총PnL':>8s} {'PF':>6s} {'MDD':>7s} {'Sharpe':>7s} {'보유':>5s}")
        print(f"  {'─'*28} {'─'*4} {'─'*7} {'─'*7} {'─'*8} {'─'*6} {'─'*7} {'─'*7} {'─'*5}")

        results = []
        for name, (mask, direction) in patterns.items():
            res = backtest_pattern(
                df_bt, mask, direction, name,
                cfg["tp"], cfg["sl"], cfg["hold"],
            )
            results.append(res)

        for res in sorted(results, key=lambda r: -r.total_pnl):
            if res.total == 0:
                sig_count = patterns[res.pattern][0].fillna(False).sum()
                print(f"  {res.pattern:<28s} {'—':>4s}  (raw signals: {sig_count})")
                continue
            pf_str = f"{res.profit_factor:.2f}" if res.profit_factor < 100 else "∞"
            print(
                f"  {res.pattern:<28s} {res.total:>4d} {res.win_rate:>6.1%} "
                f"{res.avg_pnl:>+6.2f}% {res.total_pnl:>+7.1f}% {pf_str:>6s} "
                f"{res.max_dd:>+6.1f}% {res.sharpe:>+6.2f} {res.avg_bars:>4.0f}h"
            )

    # ─── Best combos analysis ───
    print(f"\n\n{'='*85}")
    print(f"  🏆 종합 분석 — 수수료 포함, 실전 적용 가능한 패턴")
    print(f"{'='*85}")

    # Run best config (TP3/SL1.5)
    best_results = []
    for name, (mask, direction) in patterns.items():
        res = backtest_pattern(df_bt, mask, direction, name, 3.0, 1.5, 72)
        if res.total >= 5 and res.profit_factor > 1.0:
            best_results.append(res)

    if best_results:
        best_results.sort(key=lambda r: -r.profit_factor)
        for i, res in enumerate(best_results[:5], 1):
            pf_str = f"{res.profit_factor:.2f}" if res.profit_factor < 100 else "∞"
            print(f"  {i}. {res.pattern}")
            print(f"     거래 {res.total}회 | 승률 {res.win_rate:.1%} | PF {pf_str} | "
                  f"총 {res.total_pnl:+.1f}% | MDD {res.max_dd:+.1f}% | Sharpe {res.sharpe:+.2f}")

    # Signal counts
    print(f"\n  ── 패턴 발생 빈도 ──")
    for name, (mask, _) in sorted(patterns.items(), key=lambda x: -x[1][0].fillna(False).sum()):
        cnt = mask.fillna(False).sum()
        daily_avg = cnt / (len(df_bt) / 24)
        print(f"  {name:<28s}: {cnt:>5d}회 ({daily_avg:.1f}/일)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
