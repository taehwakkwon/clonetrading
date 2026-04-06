#!/usr/bin/env python3
"""Multi-coin multi-timeframe strategy research.

Tests 8 strategies from 불장단타왕's methodology across:
- 6 coins: BTC, ETH, SOL, XRP, DOGE, PEPE
- 5 timeframes: 5m, 15m, 30m, 1h, 4h
- 3 TP/SL configs with walk-forward validation (IS 60% / OOS 40%)

Output: data/research_report.md

Success criteria per strategy:
  - OOS PF > 1.0 (profitable out-of-sample)
  - OOS N >= 5 (statistically meaningful)
  - IS/OOS PF ratio < 2.5 (not overfit)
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

COST_BPS = 8.0  # round-trip: 4bps taker × 2

# ═══════════════════════════════════════════════
# CONFIG
# ═══════════════════════════════════════════════

COINS = [
    ("BTC", "BTC/USDT:USDT"),
    ("ETH", "ETH/USDT:USDT"),
    ("SOL", "SOL/USDT:USDT"),
    ("XRP", "XRP/USDT:USDT"),
    ("DOGE", "DOGE/USDT:USDT"),
    ("PEPE", "1000PEPE/USDT:USDT"),
]

TF_CONFIG = {
    "5m":  {"bph": 12,   "days": 60,  "hours_per_bar": 1/12},
    "15m": {"bph": 4,    "days": 120, "hours_per_bar": 0.25},
    "30m": {"bph": 2,    "days": 180, "hours_per_bar": 0.5},
    "1h":  {"bph": 1,    "days": 365, "hours_per_bar": 1.0},
    "4h":  {"bph": 0.25, "days": 540, "hours_per_bar": 4.0},
}

# TP/SL in %, hold in hours (converted to bars per timeframe)
TP_SL_CONFIGS = [
    ("TP2/SL1",   2.0, 1.0,  24),
    ("TP3/SL1.5", 3.0, 1.5,  48),
    ("TP5/SL2",   5.0, 2.0,  72),
]

COOLDOWN_H = 6  # hours between trades


# ═══════════════════════════════════════════════
# DATA
# ═══════════════════════════════════════════════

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


# ═══════════════════════════════════════════════
# TRADE SIMULATION
# ═══════════════════════════════════════════════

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
    hours_per_bar: float = 1.0

    @property
    def n(self) -> int: return len(self.trades)
    @property
    def wins(self) -> int: return sum(1 for t in self.trades if t.pnl_pct > 0)
    @property
    def wr(self) -> float: return self.wins / self.n if self.n else 0
    @property
    def avg(self) -> float: return float(np.mean([t.pnl_pct for t in self.trades])) if self.trades else 0
    @property
    def total(self) -> float: return sum(t.pnl_pct for t in self.trades)
    @property
    def pf(self) -> float:
        gp = sum(t.pnl_pct for t in self.trades if t.pnl_pct > 0)
        gl = abs(sum(t.pnl_pct for t in self.trades if t.pnl_pct <= 0))
        return gp / gl if gl > 0 else float("inf")
    @property
    def mdd(self) -> float:
        if not self.trades: return 0
        eq = np.cumsum([t.pnl_pct for t in self.trades])
        return float(np.min(eq - np.maximum.accumulate(eq)))
    @property
    def sharpe(self) -> float:
        if len(self.trades) < 5: return 0
        r = [t.pnl_pct for t in self.trades]
        s = np.std(r)
        if s == 0: return 0
        avg_hours = np.mean([t.bars_held for t in self.trades]) * self.hours_per_bar
        return float(np.mean(r) / s * np.sqrt(8766 / max(avg_hours, 1)))
    @property
    def avg_bars(self) -> float:
        return float(np.mean([t.bars_held for t in self.trades])) if self.trades else 0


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
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], sl_p, "sl", -sl - COST_BPS / 10000 * 100, bars)
            if h >= tp_p:
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], tp_p, "tp", tp - COST_BPS / 10000 * 100, bars)
        else:
            if h >= sl_p:
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], sl_p, "sl", -sl - COST_BPS / 10000 * 100, bars)
            if l <= tp_p:
                return Trade(direction, et, ep, df.iloc[j]["timestamp"], tp_p, "tp", tp - COST_BPS / 10000 * 100, bars)

    li = min(ei + max_hold, len(df) - 1)
    xp = df.iloc[li]["close"]
    pnl = ((xp - ep) / ep if direction == "long" else (ep - xp) / ep) * 100 - COST_BPS / 100
    return Trade(direction, et, ep, df.iloc[li]["timestamp"], xp, "timeout", round(pnl, 4), li - ei)


def run_bt(df, mask, direction, name, tp, sl, hold, cooldown=6, hours_per_bar=1.0) -> Result:
    res = Result(name=name, hours_per_bar=hours_per_bar)
    last = -cooldown - 1
    for i in df.index[mask.fillna(False)]:
        if i - last < cooldown:
            continue
        t = sim_trade(df, i, direction, tp, sl, hold)
        if t:
            res.trades.append(t)
            last = i
    return res


# ═══════════════════════════════════════════════
# STRATEGY DEFINITIONS (identical to research_strategies.py)
# ═══════════════════════════════════════════════

def strat1_pullback50_trend(df):
    above200 = df["close"] > df["ma200"]
    touch50_long = (df["low"].shift(1) <= df["ma50"].shift(1) * 1.005) & \
                   (df["low"].shift(1) >= df["ma50"].shift(1) * 0.99)
    bounce = (df["close"] > df["open"]) & (df["close"] > df["ma50"])
    was_above = df["close"].shift(2) > df["ma50"].shift(2)
    long_sig = above200 & was_above & touch50_long & bounce

    below200 = df["close"] < df["ma200"]
    touch50_short = (df["high"].shift(1) >= df["ma50"].shift(1) * 0.995) & \
                    (df["high"].shift(1) <= df["ma50"].shift(1) * 1.01)
    reject = (df["close"] < df["open"]) & (df["close"] < df["ma50"])
    was_below = df["close"].shift(2) < df["ma50"].shift(2)
    short_sig = below200 & was_below & touch50_short & reject

    return {"50눌림+트렌드(롱)": (long_sig, "long"), "오름숏(MA50반등)": (short_sig, "short")}


def strat2_range_trading(df):
    is_range = df["ma50_flat"]
    rh = df["range_high"].shift(1)
    rl = df["range_low"].shift(1)
    range_size = (rh - rl) / rl * 100
    valid_range = (range_size > 2.0) & (range_size < 8.0)

    near_low = df["low"] <= rl * 1.01
    bounce = df["close"] > df["open"]
    long_sig = is_range & valid_range & near_low & bounce

    near_high = df["high"] >= rh * 0.99
    reject = df["close"] < df["open"]
    short_sig = is_range & valid_range & near_high & reject

    return {"박스권 하단 롱": (long_sig, "long"), "박스권 상단 숏": (short_sig, "short")}


def strat3_orumsyot(df):
    downtrend = (df["close"] < df["ma200"]) & (df["ma50"] < df["ma200"])
    rally = (df["close"] > df["close"].shift(3)) & (df["close"].shift(1) > df["close"].shift(2))
    at_resistance = (df["high"] >= df["ma25"] * 0.99) | (df["high"] >= df["ma50"] * 0.99)
    bearish = df["close"] < df["open"]
    upper_wick = df["upper_wick_r"] > 0.3
    sig = downtrend & rally & at_resistance & (bearish | upper_wick)
    return {"오름숏(하락추세)": (sig, "short")}


def strat4_nieun_vol(df):
    lookback = 15
    flat_bars = 5
    highest = df["high"].rolling(lookback).max()
    drop = (highest - df["low"]) / highest * 100
    had_drop = drop.shift(flat_bars) > 3.0

    fh = df["high"].rolling(flat_bars).max()
    fl = df["low"].rolling(flat_bars).min()
    fr = (fh - fl) / fl * 100
    is_flat = fr.shift(1) < 3.0

    breakout = (df["close"] > fh.shift(1)) & (df["close"] > df["open"])
    vol_ok = df["vol_ratio"] >= 1.3

    sig = had_drop & is_flat & breakout & vol_ok
    return {"니은자+거래량": (sig, "long")}


def strat5_liq_cascade(df):
    atr_ratio = df["range"] / df["atr14"]
    sig = (df["upper_wick_r"] >= 0.6) & \
          (df["vol_ratio"] >= 2.0) & \
          (df["close"] < (df["high"] + df["low"]) / 2) & \
          (atr_ratio >= 1.5)
    return {"청산캐스케이드 숏": (sig, "short")}


def strat6_scaled_entry(df):
    touch1 = (df["low"].shift(2) <= df["ma50"].shift(2) * 1.005) & \
             (df["close"].shift(2) > df["ma50"].shift(2))
    deeper_dip = df["low"].shift(1) < df["ma50"].shift(1) * 0.99
    bounce = (df["close"] > df["open"]) & (df["close"] > df["ma50"])
    above200 = df["close"] > df["ma200"]
    sig = touch1 & deeper_dip & bounce & above200
    return {"분할진입(2차눌림)": (sig, "long")}


def strat7_bb_squeeze(df):
    narrow = df["bb_width"] < df["bb_width"].rolling(50).quantile(0.2)
    was_narrow = narrow.shift(1) | narrow.shift(2) | narrow.shift(3)
    bull_break = was_narrow & (df["close"] > df["bb_upper"]) & (df["close"] > df["ma50"])
    bear_break = was_narrow & (df["close"] < df["bb_lower"]) & (df["close"] < df["ma50"])
    return {"BB돌파 롱": (bull_break, "long"), "BB돌파 숏": (bear_break, "short")}


def strat8_ensemble(df, all_signals: dict) -> dict:
    long_votes = pd.Series(0.0, index=df.index)
    short_votes = pd.Series(0.0, index=df.index)
    for name, (mask, direction) in all_signals.items():
        m = mask.fillna(False).astype(float)
        if direction == "long":
            long_votes += m
        elif direction == "short":
            short_votes += m
    return {"앙상블 롱(2+)": (long_votes >= 2, "long"), "앙상블 숏(2+)": (short_votes >= 2, "short")}


STRAT_FNS = [strat1_pullback50_trend, strat2_range_trading, strat3_orumsyot,
             strat4_nieun_vol, strat5_liq_cascade, strat6_scaled_entry, strat7_bb_squeeze]


# ═══════════════════════════════════════════════
# EXPERIMENT RUNNER
# ═══════════════════════════════════════════════

@dataclass
class ExpResult:
    coin: str
    tf: str
    strategy: str
    config: str
    is_r: Result
    oos_r: Result
    is_days: float = 0
    oos_days: float = 0


def run_experiments() -> list[ExpResult]:
    results = []
    total = len(COINS) * len(TF_CONFIG)
    done = 0

    for coin_name, symbol in COINS:
        print(f"\n{'═'*60}")
        print(f"  {coin_name}")
        print(f"{'═'*60}")

        for tf, cfg in TF_CONFIG.items():
            done += 1
            bph = cfg["bph"]
            hpb = cfg["hours_per_bar"]
            days = cfg["days"]

            print(f"\n  [{done}/{total}] {coin_name} {tf}")
            df_raw = fetch_data(symbol, tf, days)
            if df_raw is None or len(df_raw) < 250:
                print(f"  ⚠️ Skipping {coin_name} {tf}: insufficient data")
                continue

            df_raw = add_indicators(df_raw)
            valid_start = df_raw["ma200"].first_valid_index()
            if valid_start is None:
                print(f"  ⚠️ Skipping: MA200 never valid")
                continue
            valid_start = max(valid_start, 50)
            df = df_raw.iloc[valid_start:].reset_index(drop=True)

            if len(df) < 100:
                print(f"  ⚠️ Skipping: only {len(df)} bars after warmup")
                continue

            split_idx = int(len(df) * 0.6)
            df_is = df.iloc[:split_idx].reset_index(drop=True)
            df_oos = df.iloc[split_idx:].reset_index(drop=True)

            is_days = (df_is["timestamp"].iloc[-1] - df_is["timestamp"].iloc[0]).total_seconds() / 86400
            oos_days = (df_oos["timestamp"].iloc[-1] - df_oos["timestamp"].iloc[0]).total_seconds() / 86400

            print(f"  IS: {len(df_is)} bars ({is_days:.0f}d) | OOS: {len(df_oos)} bars ({oos_days:.0f}d)")

            for cfg_label, tp, sl, hold_h in TP_SL_CONFIGS:
                hold_bars = max(int(hold_h * bph), 6)
                cooldown_bars = max(int(COOLDOWN_H * bph), 2)

                all_is_sigs = {}
                all_oos_sigs = {}

                for fn in STRAT_FNS:
                    is_sigs = fn(df_is)
                    oos_sigs = fn(df_oos)

                    for name in is_sigs:
                        is_mask, is_dir = is_sigs[name]
                        all_is_sigs[name] = is_sigs[name]
                        is_r = run_bt(df_is, is_mask, is_dir, name, tp, sl, hold_bars, cooldown_bars, hpb)

                        if name in oos_sigs:
                            oos_mask, oos_dir = oos_sigs[name]
                            all_oos_sigs[name] = oos_sigs[name]
                            oos_r = run_bt(df_oos, oos_mask, oos_dir, name, tp, sl, hold_bars, cooldown_bars, hpb)
                        else:
                            oos_r = Result(name=name, hours_per_bar=hpb)

                        results.append(ExpResult(
                            coin=coin_name, tf=tf, strategy=name, config=cfg_label,
                            is_r=is_r, oos_r=oos_r, is_days=is_days, oos_days=oos_days,
                        ))

                # Ensemble
                ens_is = strat8_ensemble(df_is, all_is_sigs)
                ens_oos = strat8_ensemble(df_oos, all_oos_sigs)
                for name in ens_is:
                    is_mask, is_dir = ens_is[name]
                    is_r = run_bt(df_is, is_mask, is_dir, name, tp, sl, hold_bars, cooldown_bars, hpb)
                    if name in ens_oos:
                        oos_mask, oos_dir = ens_oos[name]
                        oos_r = run_bt(df_oos, oos_mask, oos_dir, name, tp, sl, hold_bars, cooldown_bars, hpb)
                    else:
                        oos_r = Result(name=name, hours_per_bar=hpb)
                    results.append(ExpResult(
                        coin=coin_name, tf=tf, strategy=name, config=cfg_label,
                        is_r=is_r, oos_r=oos_r, is_days=is_days, oos_days=oos_days,
                    ))

    return results


# ═══════════════════════════════════════════════
# REPORT GENERATOR
# ═══════════════════════════════════════════════

def fmt_pf(pf: float) -> str:
    return f"{pf:.2f}" if pf < 100 else "∞"


def grade(is_r: Result, oos_r: Result) -> str:
    if oos_r.n < 3:
        return "—"
    if is_r.pf >= 1.3 and oos_r.pf >= 1.2 and oos_r.mdd > -20:
        return "A"
    if is_r.pf >= 1.1 and oos_r.pf >= 1.0:
        return "B"
    if oos_r.pf >= 1.0:
        return "C"
    return "F"


def generate_report(results: list[ExpResult]) -> str:
    lines = []
    w = lines.append

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    coins_tested = sorted(set(r.coin for r in results))
    tfs_tested = sorted(set(r.tf for r in results), key=lambda x: ["5m","15m","30m","1h","4h"].index(x) if x in ["5m","15m","30m","1h","4h"] else 99)

    w(f"# 불장단타왕 전략 멀티코인/멀티타임프레임 연구 보고서")
    w(f"")
    w(f"> **생성일**: {now}")
    w(f"> **코인**: {', '.join(coins_tested)}")
    w(f"> **타임프레임**: {', '.join(tfs_tested)}")
    w(f"> **전략**: 8개 (13 시그널) × 3 TP/SL 세팅")
    w(f"> **검증**: Walk-Forward (IS 60% / OOS 40%)")
    w(f"> **비용**: {COST_BPS}bps round-trip")
    w(f"")

    # ─── Filter meaningful results ───
    valid = [r for r in results if r.oos_r.n >= 3 and r.is_r.n >= 3]

    # ═══════════════════════════════════════════════
    # 1. TOP 20 OVERALL
    # ═══════════════════════════════════════════════
    w("## 1. 핵심 발견: Top 20 전략 (OOS 기준)")
    w("")
    w("IS/OOS 모두 N≥3, OOS PF 기준 내림차순. IS/OOS PF 비율 > 2.5이면 과적합 의심.")
    w("")
    w("| # | 코인 | TF | 전략 | 세팅 | OOS N | OOS WR | OOS PF | OOS PnL | OOS MDD | IS PF | IS/OOS | 등급 |")
    w("|---|------|-----|------|------|-------|--------|--------|---------|---------|-------|--------|------|")

    top = sorted(valid, key=lambda r: -r.oos_r.pf if r.oos_r.pf < 100 else -99)
    for i, r in enumerate(top[:20], 1):
        g = grade(r.is_r, r.oos_r)
        ratio = r.is_r.pf / r.oos_r.pf if r.oos_r.pf > 0 and r.oos_r.pf < 100 else 0
        overfit = " ⚠️" if ratio > 2.5 else ""
        w(f"| {i} | {r.coin} | {r.tf} | {r.strategy} | {r.config} | "
          f"{r.oos_r.n} | {r.oos_r.wr:.0%} | {fmt_pf(r.oos_r.pf)} | {r.oos_r.total:+.1f}% | "
          f"{r.oos_r.mdd:+.1f}% | {fmt_pf(r.is_r.pf)} | {ratio:.1f}{overfit} | {g} |")

    w("")

    # ═══════════════════════════════════════════════
    # 2. BEST PER COIN
    # ═══════════════════════════════════════════════
    w("## 2. 코인별 최적 전략")
    w("")
    w("각 코인에서 OOS PF가 가장 높은 전략 (N≥5 필터).")
    w("")
    w("| 코인 | 최적 전략 | TF | 세팅 | OOS N | OOS WR | OOS PF | OOS PnL | OOS MDD | 등급 |")
    w("|------|---------|-----|------|-------|--------|--------|---------|---------|------|")

    for coin in coins_tested:
        coin_results = [r for r in valid if r.coin == coin and r.oos_r.n >= 5 and r.oos_r.pf > 1.0]
        if not coin_results:
            w(f"| {coin} | — | — | — | — | — | — | — | — | — |")
            continue
        best = max(coin_results, key=lambda r: r.oos_r.pf if r.oos_r.pf < 100 else 99)
        g = grade(best.is_r, best.oos_r)
        w(f"| {coin} | {best.strategy} | {best.tf} | {best.config} | "
          f"{best.oos_r.n} | {best.oos_r.wr:.0%} | {fmt_pf(best.oos_r.pf)} | "
          f"{best.oos_r.total:+.1f}% | {best.oos_r.mdd:+.1f}% | {g} |")

    w("")

    # ═══════════════════════════════════════════════
    # 3. BEST PER TIMEFRAME
    # ═══════════════════════════════════════════════
    w("## 3. 타임프레임별 최적 전략")
    w("")
    w("| TF | 최적 전략 | 코인 | 세팅 | OOS N | OOS WR | OOS PF | OOS PnL | OOS MDD | 등급 |")
    w("|-----|---------|------|------|-------|--------|--------|---------|---------|------|")

    for tf in tfs_tested:
        tf_results = [r for r in valid if r.tf == tf and r.oos_r.n >= 5 and r.oos_r.pf > 1.0]
        if not tf_results:
            w(f"| {tf} | — | — | — | — | — | — | — | — | — |")
            continue
        best = max(tf_results, key=lambda r: r.oos_r.pf if r.oos_r.pf < 100 else 99)
        g = grade(best.is_r, best.oos_r)
        w(f"| {tf} | {best.strategy} | {best.coin} | {best.config} | "
          f"{best.oos_r.n} | {best.oos_r.wr:.0%} | {fmt_pf(best.oos_r.pf)} | "
          f"{best.oos_r.total:+.1f}% | {best.oos_r.mdd:+.1f}% | {g} |")

    w("")

    # ═══════════════════════════════════════════════
    # 4. STRATEGY × COIN HEATMAP (best TF+config per combo)
    # ═══════════════════════════════════════════════
    all_strats = sorted(set(r.strategy for r in results))
    w("## 4. 전략 × 코인 히트맵 (OOS PF, 최적 TF/세팅)")
    w("")
    w("셀 값: OOS PF (N≥3). 빈 칸 = 시그널 부족.")
    w("")

    header = "| 전략 | " + " | ".join(coins_tested) + " |"
    sep = "|------|" + "|".join(["------"] * len(coins_tested)) + "|"
    w(header)
    w(sep)

    for strat in all_strats:
        row = f"| {strat} |"
        for coin in coins_tested:
            combos = [r for r in valid if r.coin == coin and r.strategy == strat and r.oos_r.pf > 0]
            if not combos:
                row += " — |"
            else:
                best = max(combos, key=lambda r: r.oos_r.pf if r.oos_r.pf < 100 else 99)
                pf = fmt_pf(best.oos_r.pf)
                flag = "✅" if best.oos_r.pf >= 1.2 else ("⚠️" if best.oos_r.pf >= 1.0 else "❌")
                row += f" {flag} {pf} ({best.tf}) |"
        w(row)

    w("")

    # ═══════════════════════════════════════════════
    # 5. STRATEGY × TF HEATMAP (best coin per combo)
    # ═══════════════════════════════════════════════
    w("## 5. 전략 × 타임프레임 히트맵 (OOS PF, 최적 코인)")
    w("")
    w("셀 값: OOS PF (N≥3). 빈 칸 = 시그널 부족.")
    w("")

    header = "| 전략 | " + " | ".join(tfs_tested) + " |"
    sep = "|------|" + "|".join(["------"] * len(tfs_tested)) + "|"
    w(header)
    w(sep)

    for strat in all_strats:
        row = f"| {strat} |"
        for tf in tfs_tested:
            combos = [r for r in valid if r.tf == tf and r.strategy == strat and r.oos_r.pf > 0]
            if not combos:
                row += " — |"
            else:
                best = max(combos, key=lambda r: r.oos_r.pf if r.oos_r.pf < 100 else 99)
                pf = fmt_pf(best.oos_r.pf)
                flag = "✅" if best.oos_r.pf >= 1.2 else ("⚠️" if best.oos_r.pf >= 1.0 else "❌")
                row += f" {flag} {pf} ({best.coin}) |"
        w(row)

    w("")

    # ═══════════════════════════════════════════════
    # 6. DETAILED PER COIN-TF
    # ═══════════════════════════════════════════════
    w("## 6. 상세 결과 (코인별 × 타임프레임별)")
    w("")

    for coin in coins_tested:
        w(f"### {coin}")
        w("")
        for tf in tfs_tested:
            ct_results = [r for r in results if r.coin == coin and r.tf == tf]
            if not ct_results:
                w(f"#### {tf}: 데이터 없음")
                w("")
                continue

            # Pick the best config per strategy
            strat_best = {}
            for r in ct_results:
                key = r.strategy
                if key not in strat_best or (r.oos_r.n >= 3 and r.oos_r.pf > strat_best[key].oos_r.pf):
                    strat_best[key] = r

            w(f"#### {tf}")
            w("")
            w("| 전략 | 세팅 | IS N | IS WR | IS PF | IS PnL | OOS N | OOS WR | OOS PF | OOS PnL | OOS MDD | 등급 |")
            w("|------|------|------|-------|-------|--------|-------|--------|--------|---------|---------|------|")

            for name in all_strats:
                if name not in strat_best:
                    continue
                r = strat_best[name]
                g = grade(r.is_r, r.oos_r)
                w(f"| {name} | {r.config} | "
                  f"{r.is_r.n} | {r.is_r.wr:.0%} | {fmt_pf(r.is_r.pf)} | {r.is_r.total:+.1f}% | "
                  f"{r.oos_r.n} | {r.oos_r.wr:.0%} | {fmt_pf(r.oos_r.pf)} | {r.oos_r.total:+.1f}% | "
                  f"{r.oos_r.mdd:+.1f}% | {g} |")

            w("")

    # ═══════════════════════════════════════════════
    # 7. OVERFITTING WARNINGS
    # ═══════════════════════════════════════════════
    w("## 7. 과적합 경고")
    w("")
    w("IS PF > 1.5이지만 OOS PF < 0.8인 전략 (과적합 강하게 의심).")
    w("")

    overfit = [r for r in results
               if r.is_r.n >= 5 and r.is_r.pf > 1.5 and r.oos_r.n >= 3 and r.oos_r.pf < 0.8]
    overfit.sort(key=lambda r: r.is_r.pf - r.oos_r.pf, reverse=True)

    if overfit:
        w("| 코인 | TF | 전략 | 세팅 | IS PF | IS PnL | OOS PF | OOS PnL | Gap |")
        w("|------|-----|------|------|-------|--------|--------|---------|-----|")
        for r in overfit[:15]:
            gap = r.is_r.pf - r.oos_r.pf
            w(f"| {r.coin} | {r.tf} | {r.strategy} | {r.config} | "
              f"{fmt_pf(r.is_r.pf)} | {r.is_r.total:+.1f}% | "
              f"{fmt_pf(r.oos_r.pf)} | {r.oos_r.total:+.1f}% | {gap:+.2f} |")
    else:
        w("과적합이 강하게 의심되는 전략 없음.")

    w("")

    # ═══════════════════════════════════════════════
    # 8. AUTOMATION RECOMMENDATION
    # ═══════════════════════════════════════════════
    w("## 8. 자동화 추천")
    w("")

    # Grade A: OOS PF >= 1.2, N >= 5, MDD > -20%, IS/OOS ratio < 2.5
    auto = [r for r in valid
            if r.oos_r.n >= 5
            and r.oos_r.pf >= 1.2
            and r.oos_r.mdd > -20
            and (r.is_r.pf / r.oos_r.pf < 2.5 if r.oos_r.pf > 0 and r.oos_r.pf < 100 else True)]
    auto.sort(key=lambda r: -r.oos_r.pf if r.oos_r.pf < 100 else -99)

    if auto:
        w("### Grade A 전략 (실전 자동화 가능)")
        w("")
        w("OOS PF ≥ 1.2, N ≥ 5, MDD > -20%, 과적합 비율 < 2.5.")
        w("")
        w("| # | 코인 | TF | 전략 | 세팅 | OOS N | OOS WR | OOS PF | OOS PnL | OOS MDD | 빈도(/일) |")
        w("|---|------|-----|------|------|-------|--------|--------|---------|---------|----------|")
        for i, r in enumerate(auto[:10], 1):
            freq = r.oos_r.n / r.oos_days if r.oos_days > 0 else 0
            w(f"| {i} | {r.coin} | {r.tf} | {r.strategy} | {r.config} | "
              f"{r.oos_r.n} | {r.oos_r.wr:.0%} | {fmt_pf(r.oos_r.pf)} | "
              f"{r.oos_r.total:+.1f}% | {r.oos_r.mdd:+.1f}% | {freq:.2f} |")
        w("")

        # Summary by coin
        w("### 코인별 추천 조합")
        w("")
        for coin in coins_tested:
            coin_auto = [r for r in auto if r.coin == coin]
            if coin_auto:
                best = coin_auto[0]
                w(f"- **{coin}**: {best.strategy} @ {best.tf} ({best.config}) — "
                  f"OOS PF {fmt_pf(best.oos_r.pf)}, 승률 {best.oos_r.wr:.0%}, MDD {best.oos_r.mdd:+.1f}%")
            else:
                w(f"- **{coin}**: 자동화 적합 전략 없음")
        w("")

        # Summary by timeframe
        w("### 타임프레임별 추천 조합")
        w("")
        for tf in tfs_tested:
            tf_auto = [r for r in auto if r.tf == tf]
            if tf_auto:
                best = tf_auto[0]
                w(f"- **{tf}**: {best.strategy} @ {best.coin} ({best.config}) — "
                  f"OOS PF {fmt_pf(best.oos_r.pf)}, 승률 {best.oos_r.wr:.0%}")
            else:
                w(f"- **{tf}**: 자동화 적합 전략 없음")
    else:
        w("⚠️ Grade A 기준을 만족하는 전략이 없습니다. 파라미터 조정이 필요합니다.")

    w("")
    w("---")
    w("")
    w(f"*보고서 생성: {now} | 비용 모델: {COST_BPS}bps RT | Walk-Forward IS60/OOS40*")

    return "\n".join(lines)


# ═══════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════

def main():
    print("=" * 60)
    print("  불장단타왕 멀티코인/멀티TF 전략 연구")
    print(f"  {len(COINS)} 코인 × {len(TF_CONFIG)} TF × 8 전략 × {len(TP_SL_CONFIGS)} TP/SL")
    print("=" * 60)

    t0 = time.time()
    results = run_experiments()
    elapsed = time.time() - t0
    print(f"\n✅ 실험 완료: {len(results)} 결과, {elapsed:.0f}초 소요")

    print("\n📝 보고서 생성 중...")
    report = generate_report(results)

    out_dir = PROJECT_ROOT / "data"
    out_dir.mkdir(exist_ok=True)
    out_path = out_dir / "research_report.md"
    out_path.write_text(report, encoding="utf-8")
    print(f"✅ 보고서 저장: {out_path}")

    # Also save raw results as JSON for further analysis
    raw = []
    for r in results:
        raw.append({
            "coin": r.coin, "tf": r.tf, "strategy": r.strategy, "config": r.config,
            "is_n": r.is_r.n, "is_wr": round(r.is_r.wr, 3), "is_pf": round(r.is_r.pf, 3) if r.is_r.pf < 100 else 999,
            "is_total": round(r.is_r.total, 2), "is_mdd": round(r.is_r.mdd, 2), "is_sharpe": round(r.is_r.sharpe, 2),
            "oos_n": r.oos_r.n, "oos_wr": round(r.oos_r.wr, 3), "oos_pf": round(r.oos_r.pf, 3) if r.oos_r.pf < 100 else 999,
            "oos_total": round(r.oos_r.total, 2), "oos_mdd": round(r.oos_r.mdd, 2), "oos_sharpe": round(r.oos_r.sharpe, 2),
        })
    json_path = out_dir / "research_results.json"
    json_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"✅ Raw 데이터: {json_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
