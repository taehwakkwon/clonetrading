#!/usr/bin/env python3
"""Regime-based strategy switching backtest.

Tests whether combining B&H in bull markets with strategies in bear markets
produces alpha over both pure B&H and pure strategy.

Regime indicators tested:
  - ATH -20%: close >= cummax(close) * 0.8
  - 60-bar return > 0
  - Price > MA200
  - Composite: 2/3 majority vote

Modes simulated:
  1. Pure B&H
  2. Pure Strategy (per-coin best from research_report.md)
  3. Regime Switch: bull B&H + bear best strategy
  4. Regime Switch: bull B&H + bear short only

Success criterion: Regime Switch OOS > B&H AND > Pure Strategy for 4+ of 6 coins.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

COST_BPS = 8.0


# ═══════════════════════════════════════════════
# DATA + INDICATORS + SIMULATION (from research_multi.py)
# ═════════��═════════════════════════════════════

def fetch_data(symbol: str, timeframe: str, days: int) -> pd.DataFrame | None:
    import ccxt
    exchange = ccxt.binance({"options": {"defaultType": "swap"}})
    since = exchange.parse8601(
        (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0)
         - pd.Timedelta(days=days)).isoformat()
    )
    data = []
    cursor = since
    print(f"  📡 {symbol} {timeframe} ({days}d)...", end="", flush=True)
    try:
        while True:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=1000)
            if not batch:
                break
            data.extend(batch)
            cursor = batch[-1][0] + 1
            if len(batch) < 1000:
                break
            time.sleep(0.12)
    except Exception as e:
        print(f" ❌ {e}")
        return None
    if not data:
        print(" ❌ no data")
        return None
    df = pd.DataFrame(data, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f" ✓ {len(df)} bars")
    return df


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for p in [25, 50, 200]:
        df[f"ma{p}"] = df["close"].rolling(p).mean()
    df["vol_avg20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = df["volume"] / df["vol_avg20"]
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift(1)).abs(),
        (df["low"] - df["close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()
    delta = df["close"].diff()
    gain = delta.where(delta > 0, 0.0).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))
    df["bb_mid"] = df["close"].rolling(20).mean()
    bb_std = df["close"].rolling(20).std()
    df["bb_upper"] = df["bb_mid"] + 2 * bb_std
    df["bb_lower"] = df["bb_mid"] - 2 * bb_std
    df["bb_width"] = (df["bb_upper"] - df["bb_lower"]) / df["bb_mid"]
    df["body"] = (df["close"] - df["open"]).abs()
    df["range"] = df["high"] - df["low"]
    df["upper_wick_r"] = (df["high"] - df[["open", "close"]].max(axis=1)) / df["range"].replace(0, np.nan)
    df["lower_wick_r"] = (df[["open", "close"]].min(axis=1) - df["low"]) / df["range"].replace(0, np.nan)
    df["ma50_slope"] = (df["ma50"] - df["ma50"].shift(5)) / df["ma50"].shift(5) * 100
    df["ma50_flat"] = df["ma50_slope"].abs() < 0.3
    df["range_high"] = df["high"].rolling(48).max()
    df["range_low"] = df["low"].rolling(48).min()
    return df


@dataclass
class Trade:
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
    name: str
    trades: list[Trade] = field(default_factory=list)
    hours_per_bar: float = 4.0

    @property
    def n(self): return len(self.trades)
    @property
    def wins(self): return sum(1 for t in self.trades if t.pnl_pct > 0)
    @property
    def wr(self): return self.wins / self.n if self.n else 0
    @property
    def total(self): return sum(t.pnl_pct for t in self.trades)
    @property
    def pf(self):
        gp = sum(t.pnl_pct for t in self.trades if t.pnl_pct > 0)
        gl = abs(sum(t.pnl_pct for t in self.trades if t.pnl_pct <= 0))
        return gp / gl if gl > 0 else float("inf")
    @property
    def mdd(self):
        if not self.trades: return 0
        eq = np.cumsum([t.pnl_pct for t in self.trades])
        return float(np.min(eq - np.maximum.accumulate(eq)))


def sim_trade(df, idx, direction, tp, sl, max_hold, delay=1) -> Trade | None:
    ei = idx + delay
    if ei >= len(df): return None
    ep = df.iloc[ei]["open"]
    et = df.iloc[ei]["timestamp"]
    slip = COST_BPS / 2 / 10000
    ep *= (1 + slip) if direction == "long" else (1 - slip)
    if direction == "long":
        tp_p, sl_p = ep * (1 + tp / 100), ep * (1 - sl / 100)
    else:
        tp_p, sl_p = ep * (1 - tp / 100), ep * (1 + sl / 100)
    for j in range(ei + 1, min(ei + max_hold + 1, len(df))):
        h, l = df.iloc[j]["high"], df.iloc[j]["low"]
        bars = j - ei
        if direction == "long":
            if l <= sl_p:
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], sl_p, "sl", -sl - COST_BPS/10000*100, bars)
            if h >= tp_p:
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], tp_p, "tp", tp - COST_BPS/10000*100, bars)
        else:
            if h >= sl_p:
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], sl_p, "sl", -sl - COST_BPS/10000*100, bars)
            if l <= tp_p:
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], tp_p, "tp", tp - COST_BPS/10000*100, bars)
    li = min(ei + max_hold, len(df) - 1)
    xp = df.iloc[li]["close"]
    pnl = ((xp - ep) / ep if direction == "long" else (ep - xp) / ep) * 100 - COST_BPS / 100
    return Trade(direction, et, ep, df.iloc[li]["timestamp"], xp, "timeout", round(pnl, 4), li - ei)


def run_bt(df, mask, direction, name, tp, sl, hold, cooldown=3) -> Result:
    res = Result(name=name)
    last = -cooldown - 1
    for i in df.index[mask.fillna(False)]:
        if i - last < cooldown: continue
        t = sim_trade(df, i, direction, tp, sl, hold)
        if t:
            res.trades.append(t)
            last = i
    return res


# ═════���══════════════════���══════════════════════
# STRATEGIES (from research_multi.py)
# ═════��═════════════════════════════════════════

def strat_pullback50_trend(df):
    above200 = df["close"] > df["ma200"]
    touch = (df["low"].shift(1) <= df["ma50"].shift(1) * 1.005) & (df["low"].shift(1) >= df["ma50"].shift(1) * 0.99)
    bounce = (df["close"] > df["open"]) & (df["close"] > df["ma50"])
    was_above = df["close"].shift(2) > df["ma50"].shift(2)
    return above200 & was_above & touch & bounce

def strat_orumsyot_short(df):
    below200 = df["close"] < df["ma200"]
    touch = (df["high"].shift(1) >= df["ma50"].shift(1) * 0.995) & (df["high"].shift(1) <= df["ma50"].shift(1) * 1.01)
    reject = (df["close"] < df["open"]) & (df["close"] < df["ma50"])
    was_below = df["close"].shift(2) < df["ma50"].shift(2)
    return below200 & was_below & touch & reject

def strat_nieun_vol(df):
    lookback, flat_bars = 15, 5
    highest = df["high"].rolling(lookback).max()
    drop = (highest - df["low"]) / highest * 100
    had_drop = drop.shift(flat_bars) > 3.0
    fh = df["high"].rolling(flat_bars).max()
    fl = df["low"].rolling(flat_bars).min()
    fr = (fh - fl) / fl * 100
    is_flat = fr.shift(1) < 3.0
    breakout = (df["close"] > fh.shift(1)) & (df["close"] > df["open"])
    vol_ok = df["vol_ratio"] >= 1.3
    return had_drop & is_flat & breakout & vol_ok

def strat_liq_cascade_short(df):
    atr_ratio = df["range"] / df["atr14"]
    return (df["upper_wick_r"] >= 0.6) & (df["vol_ratio"] >= 2.0) & \
           (df["close"] < (df["high"] + df["low"]) / 2) & (atr_ratio >= 1.5)

def strat_bb_breakout_long(df):
    narrow = df["bb_width"] < df["bb_width"].rolling(50).quantile(0.2)
    was_narrow = narrow.shift(1) | narrow.shift(2) | narrow.shift(3)
    return was_narrow & (df["close"] > df["bb_upper"]) & (df["close"] > df["ma50"])

def strat_bb_breakout_short(df):
    narrow = df["bb_width"] < df["bb_width"].rolling(50).quantile(0.2)
    was_narrow = narrow.shift(1) | narrow.shift(2) | narrow.shift(3)
    return was_narrow & (df["close"] < df["bb_lower"]) & (df["close"] < df["ma50"])

def strat_orumsyot_downtrend(df):
    downtrend = (df["close"] < df["ma200"]) & (df["ma50"] < df["ma200"])
    rally = (df["close"] > df["close"].shift(3)) & (df["close"].shift(1) > df["close"].shift(2))
    at_resistance = (df["high"] >= df["ma25"] * 0.99) | (df["high"] >= df["ma50"] * 0.99)
    bearish = df["close"] < df["open"]
    upper_wick = df["upper_wick_r"] > 0.3
    return downtrend & rally & at_resistance & (bearish | upper_wick)


# ═══════════════════════════════════════════════
# REGIME INDICATORS
# ══════���════════════════════════════════════════

def regime_ath20(df: pd.DataFrame) -> pd.Series:
    """Bull if close within 20% of ATH."""
    ath = df["close"].cummax()
    return df["close"] >= ath * 0.80

def regime_return60(df: pd.DataFrame) -> pd.Series:
    """Bull if 60-bar return > 0."""
    return df["close"] > df["close"].shift(60)

def regime_ma200(df: pd.DataFrame) -> pd.Series:
    """Bull if close > MA200."""
    return df["close"] > df["ma200"]

def regime_composite(df: pd.DataFrame) -> pd.Series:
    """Bull if 2/3 of (ath20, return60, ma200) agree."""
    votes = regime_ath20(df).astype(int) + regime_return60(df).astype(int) + regime_ma200(df).astype(int)
    return votes >= 2

REGIME_FNS = {
    "ath_20pct": regime_ath20,
    "return_60d": regime_return60,
    "price>ma200": regime_ma200,
    "composite": regime_composite,
}


# ════��════════════════════════��═════════════════
# COIN CONFIG (from research_report.md)
# ═══════════════════════════════════════════════

COINS = [
    ("BTC", "BTC/USDT:USDT"),
    ("ETH", "ETH/USDT:USDT"),
    ("SOL", "SOL/USDT:USDT"),
    ("XRP", "XRP/USDT:USDT"),
    ("DOGE", "DOGE/USDT:USDT"),
    ("PEPE", "1000PEPE/USDT:USDT"),
]

# Per-coin best long strategy from research (all 4h except PEPE)
COIN_LONG_STRAT = {
    "BTC":  ("50눌림(롱)", strat_pullback50_trend, "long", 5.0, 2.0, 48),
    "ETH":  ("니은자+거래량", strat_nieun_vol, "long", 3.0, 1.5, 48),
    "SOL":  ("50눌림(롱)", strat_pullback50_trend, "long", 5.0, 2.0, 48),
    "XRP":  ("니은자+거래량", strat_nieun_vol, "long", 2.0, 1.0, 24),
    "DOGE": ("BB돌파 롱", strat_bb_breakout_long, "long", 3.0, 1.5, 48),
    "PEPE": ("청산캐스케이드 숏", strat_liq_cascade_short, "short", 2.0, 1.0, 24),
}

# Universal bear short strategies
BEAR_SHORTS = [
    ("오름숏(하락추세)", strat_orumsyot_downtrend, 5.0, 2.0, 48),
    ("BB돌파 숏", strat_bb_breakout_short, 3.0, 1.5, 48),
    ("청산캐스케이드 숏", strat_liq_cascade_short, 2.0, 1.0, 24),
    ("오름숏(MA50반등)", strat_orumsyot_short, 3.0, 1.5, 48),
]


# ═══��══════════════════════��════════════════════
# REGIME-SWITCHED SIMULATION
# ���═══════════════════���══════════════════════════

def simulate_bh(df: pd.DataFrame) -> float:
    """Pure buy & hold return (%)."""
    return (df["close"].iloc[-1] / df["open"].iloc[0] - 1) * 100

def simulate_bh_mdd(df: pd.DataFrame) -> float:
    """Buy & hold max drawdown (%)."""
    cum = df["close"] / df["open"].iloc[0]
    peak = cum.cummax()
    dd = (cum - peak) / peak * 100
    return float(dd.min())

def simulate_regime_switch(
    df: pd.DataFrame,
    is_bull: pd.Series,
    strat_fn,
    strat_dir: str,
    tp: float, sl: float, hold: int,
    bear_shorts: list | None = None,
) -> dict:
    """Simulate regime-switched equity.

    Bull bars: accumulate B&H bar returns.
    Bear bars: run strategy, accumulate trade PnL.
    """
    bar_ret = df["close"].pct_change().fillna(0)

    # Bull portion: B&H returns
    bull_mask = is_bull.fillna(False)
    bull_ret = (bar_ret * bull_mask.astype(float)).sum() * 100

    # Bear portion: strategy trades (only fire during bear)
    bear_mask = ~bull_mask
    strat_mask = strat_fn(df) & bear_mask
    strat_result = run_bt(df, strat_mask, strat_dir, "strat", tp, sl, hold)

    # Also run bear shorts if provided
    bear_short_pnl = 0.0
    bear_short_n = 0
    if bear_shorts:
        for _, short_fn, s_tp, s_sl, s_hold in bear_shorts:
            short_mask = short_fn(df) & bear_mask
            short_result = run_bt(df, short_mask, "short", "short", s_tp, s_sl, s_hold)
            bear_short_pnl += short_result.total
            bear_short_n += short_result.n

    total = bull_ret + strat_result.total
    total_with_shorts = bull_ret + strat_result.total + bear_short_pnl

    # Transitions
    transitions = int((bull_mask.astype(int).diff().abs() > 0).sum())
    bull_pct = bull_mask.sum() / len(df) * 100

    return {
        "bull_ret": round(bull_ret, 2),
        "strat_ret": round(strat_result.total, 2),
        "strat_n": strat_result.n,
        "strat_wr": round(strat_result.wr, 3),
        "total": round(total, 2),
        "total_with_shorts": round(total_with_shorts, 2),
        "bear_short_pnl": round(bear_short_pnl, 2),
        "bear_short_n": bear_short_n,
        "transitions": transitions,
        "bull_pct": round(bull_pct, 1),
    }


# ═══════════════════════════════════════════════
# MAIN
# ════════════════════════��══════════════════════

def main():
    print("=" * 70)
    print("  레짐 기반 전략 전환 백테스트")
    print("  6코인 × 4 레짐지표 × Walk-Forward IS60/OOS40")
    print("=" * 70)

    t0 = time.time()
    all_results = []

    for coin_name, symbol in COINS:
        print(f"\n{'═'*70}")
        print(f"  {coin_name}")
        print(f"{'═'*70}")

        df_raw = fetch_data(symbol, "4h", 540)
        if df_raw is None or len(df_raw) < 300:
            print(f"  ⚠️ Skipping {coin_name}")
            continue

        df_raw = add_indicators(df_raw)
        valid_start = max(df_raw["ma200"].first_valid_index() or 0, 50)
        df = df_raw.iloc[valid_start:].reset_index(drop=True)

        split = int(len(df) * 0.6)
        df_is = df.iloc[:split].reset_index(drop=True)
        df_oos = df.iloc[split:].reset_index(drop=True)

        is_days = (df_is["timestamp"].iloc[-1] - df_is["timestamp"].iloc[0]).days
        oos_days = (df_oos["timestamp"].iloc[-1] - df_oos["timestamp"].iloc[0]).days

        print(f"  IS: {df_is['timestamp'].iloc[0].strftime('%Y-%m-%d')} ~ "
              f"{df_is['timestamp'].iloc[-1].strftime('%Y-%m-%d')} ({is_days}d, {len(df_is)} bars)")
        print(f"  OOS: {df_oos['timestamp'].iloc[0].strftime('%Y-%m-%d')} ~ "
              f"{df_oos['timestamp'].iloc[-1].strftime('%Y-%m-%d')} ({oos_days}d, {len(df_oos)} bars)")

        # Pure B&H
        bh_is = simulate_bh(df_is)
        bh_oos = simulate_bh(df_oos)
        bh_is_mdd = simulate_bh_mdd(df_is)
        bh_oos_mdd = simulate_bh_mdd(df_oos)

        # Pure strategy
        strat_name, strat_fn, strat_dir, tp, sl, hold = COIN_LONG_STRAT[coin_name]
        pure_is = run_bt(df_is, strat_fn(df_is), strat_dir, strat_name, tp, sl, hold)
        pure_oos = run_bt(df_oos, strat_fn(df_oos), strat_dir, strat_name, tp, sl, hold)

        print(f"\n  Pure B&H:     IS {bh_is:+.1f}% (MDD {bh_is_mdd:+.1f}%) | OOS {bh_oos:+.1f}% (MDD {bh_oos_mdd:+.1f}%)")
        print(f"  Pure {strat_name}: IS {pure_is.total:+.1f}% (N={pure_is.n}) | OOS {pure_oos.total:+.1f}% (N={pure_oos.n})")

        # Regime-switched
        for regime_name, regime_fn in REGIME_FNS.items():
            is_bull_is = regime_fn(df_is)
            is_bull_oos = regime_fn(df_oos)

            rs_is = simulate_regime_switch(df_is, is_bull_is, strat_fn, strat_dir, tp, sl, hold, BEAR_SHORTS)
            rs_oos = simulate_regime_switch(df_oos, is_bull_oos, strat_fn, strat_dir, tp, sl, hold, BEAR_SHORTS)

            print(f"\n  [{regime_name}]")
            print(f"    IS:  Bull {rs_is['bull_pct']:.0f}% ({rs_is['transitions']}전환) | "
                  f"Bull B&H {rs_is['bull_ret']:+.1f}% + Strat {rs_is['strat_ret']:+.1f}% + Shorts {rs_is['bear_short_pnl']:+.1f}% = {rs_is['total_with_shorts']:+.1f}%")
            print(f"    OOS: Bull {rs_oos['bull_pct']:.0f}% ({rs_oos['transitions']}전환) | "
                  f"Bull B&H {rs_oos['bull_ret']:+.1f}% + Strat {rs_oos['strat_ret']:+.1f}% + Shorts {rs_oos['bear_short_pnl']:+.1f}% = {rs_oos['total_with_shorts']:+.1f}%")

            # Alpha check
            oos_alpha_vs_bh = rs_oos["total_with_shorts"] - bh_oos
            oos_alpha_vs_strat = rs_oos["total_with_shorts"] - pure_oos.total
            beats_both = oos_alpha_vs_bh > 0 and oos_alpha_vs_strat > 0

            tag = "✅ ALPHA" if beats_both else ("⚠️ partial" if oos_alpha_vs_bh > 0 or oos_alpha_vs_strat > 0 else "❌ no alpha")
            print(f"    OOS α: vs B&H {oos_alpha_vs_bh:+.1f}%p | vs Strat {oos_alpha_vs_strat:+.1f}%p | {tag}")

            all_results.append({
                "coin": coin_name, "regime": regime_name,
                "bh_is": round(bh_is, 2), "bh_oos": round(bh_oos, 2),
                "bh_is_mdd": round(bh_is_mdd, 2), "bh_oos_mdd": round(bh_oos_mdd, 2),
                "strat_name": strat_name,
                "pure_strat_is": round(pure_is.total, 2), "pure_strat_oos": round(pure_oos.total, 2),
                "rs_is": rs_is, "rs_oos": rs_oos,
                "oos_alpha_vs_bh": round(oos_alpha_vs_bh, 2),
                "oos_alpha_vs_strat": round(oos_alpha_vs_strat, 2),
                "beats_both": beats_both,
            })

    elapsed = time.time() - t0
    print(f"\n\n{'═'*70}")
    print(f"  실험 완료: {elapsed:.0f}초")
    print(f"{'═'*70}")

    # ═══ SUMMARY ═══
    print(f"\n{'═'*70}")
    print(f"  종합 결과: OOS 기준")
    print(f"{'═'*70}")
    print(f"\n  {'코인':<6s} {'레짐':<14s} │ {'B&H':>7s} {'순수전략':>8s} {'레짐전환':>8s} │ {'αvsB&H':>7s} {'αvs전략':>7s} │ {'판정':>8s}")
    print(f"  {'─'*6} {'─'*14} │ {'─'*7} {'─'*8} {'─'*8} │ {'─'*7} {'─'*7} │ {'─'*8}")

    for r in all_results:
        tag = "✅" if r["beats_both"] else "❌"
        print(f"  {r['coin']:<6s} {r['regime']:<14s} │ {r['bh_oos']:>+6.1f}% {r['pure_strat_oos']:>+7.1f}% "
              f"{r['rs_oos']['total_with_shorts']:>+7.1f}% │ {r['oos_alpha_vs_bh']:>+6.1f}% "
              f"{r['oos_alpha_vs_strat']:>+6.1f}% │ {tag}")

    # Count wins per regime
    print(f"\n  레짐별 성공률 (6코인 중 OOS alpha > 0 비율):")
    for regime_name in REGIME_FNS:
        regime_results = [r for r in all_results if r["regime"] == regime_name]
        wins = sum(1 for r in regime_results if r["beats_both"])
        print(f"    {regime_name:<14s}: {wins}/6 ({wins/6*100:.0f}%)")

    # Save results
    out_dir = PROJECT_ROOT / "data"
    out_dir.mkdir(exist_ok=True)

    json_path = out_dir / "regime_backtest_results.json"
    json_path.write_text(json.dumps(all_results, ensure_ascii=False, indent=2, default=str))
    print(f"\n  ✅ Results: {json_path}")

    # Generate markdown report
    report = generate_report(all_results)
    md_path = out_dir / "regime_backtest_report.md"
    md_path.write_text(report, encoding="utf-8")
    print(f"  ✅ Report: {md_path}")

    return 0


def generate_report(results: list[dict]) -> str:
    lines = []
    w = lines.append

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    coins = sorted(set(r["coin"] for r in results))
    regimes = list(REGIME_FNS.keys())

    w("# 레짐 ��반 전략 전환 백테스트 보고서")
    w("")
    w(f"> 생���일: {now}")
    w(f"> 코인: {', '.join(coins)}")
    w(f"> 레짐 지표: {', '.join(regimes)}")
    w(f"> 타임프레임: 4h | 비용: {COST_BPS}bps RT | Walk-Forward IS60/OOS40")
    w("")

    # Summary table
    w("## 핵심 결과: OOS 성과 비교")
    w("")
    w("| 코인 | 레짐 | B&H | 순수전략 | 레짐전환 | α vs B&H | α vs 전략 | 판정 |")
    w("|------|------|-----|---------|---------|----------|----------|------|")

    for r in results:
        tag = "✅" if r["beats_both"] else "❌"
        w(f"| {r['coin']} | {r['regime']} | {r['bh_oos']:+.1f}% | {r['pure_strat_oos']:+.1f}% | "
          f"{r['rs_oos']['total_with_shorts']:+.1f}% | {r['oos_alpha_vs_bh']:+.1f}%p | "
          f"{r['oos_alpha_vs_strat']:+.1f}%p | {tag} |")

    w("")

    # Best regime per coin
    w("## 코인별 최적 레짐")
    w("")
    w("| 코인 | 최적 레짐 | B&H | 레짐전환 | α | 구성: Bull B&H + 전략 + 숏 |")
    w("|------|---------|-----|---------|---|---------------------------|")

    for coin in coins:
        coin_r = [r for r in results if r["coin"] == coin]
        best = max(coin_r, key=lambda r: r["rs_oos"]["total_with_shorts"])
        rs = best["rs_oos"]
        w(f"| {coin} | {best['regime']} | {best['bh_oos']:+.1f}% | {rs['total_with_shorts']:+.1f}% | "
          f"{best['oos_alpha_vs_bh']:+.1f}%p | {rs['bull_ret']:+.1f}% + {rs['strat_ret']:+.1f}% + {rs['bear_short_pnl']:+.1f}% |")

    w("")

    # Regime win rates
    w("## 레짐별 성공률")
    w("")
    w("| 레짐 | Beats Both | Beats B&H | Beats Strategy |")
    w("|------|-----------|-----------|---------------|")

    for regime in regimes:
        rr = [r for r in results if r["regime"] == regime]
        bb = sum(1 for r in rr if r["beats_both"])
        b_bh = sum(1 for r in rr if r["oos_alpha_vs_bh"] > 0)
        b_st = sum(1 for r in rr if r["oos_alpha_vs_strat"] > 0)
        w(f"| {regime} | {bb}/6 | {b_bh}/6 | {b_st}/6 |")

    w("")
    w("---")
    w(f"*{now} | 4h | {COST_BPS}bps RT | WF IS60/OOS40*")

    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
