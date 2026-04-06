#!/usr/bin/env python3
"""Comprehensive strategy research: 불장단타왕 methodology.

Tests 8 strategies derived from the 65-rule methodology DB.
Walk-forward validation: IS (first 6mo) → OOS (last 6mo).
All results include 8bps round-trip cost.

Success criteria:
  - PF > 1.3 (after costs)
  - MDD < 20% (no leverage)
  - Win rate > 40%
  - OOS PF > 1.0 (not overfit)
  - Signals 0.1-2/day
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

COST_BPS = 8.0  # round-trip: 4bps taker * 2


# ═══════════════════════════════════════════════
# DATA
# ═══════════════════════════════════════════════

def fetch_data(symbol: str, timeframe: str, days: int) -> pd.DataFrame:
    import ccxt
    exchange = ccxt.binance({"options": {"defaultType": "swap"}})
    since = exchange.parse8601(
        (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0) -
         pd.Timedelta(days=days)).isoformat()
    )
    data = []
    cursor = since
    print(f"📡 {symbol} {timeframe} ({days}d)...", end="", flush=True)
    while True:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=1000)
        except Exception:
            time.sleep(2)
            continue
        if not batch:
            break
        data.extend(batch)
        cursor = batch[-1][0] + 1
        if len(batch) < 1000:
            break
        time.sleep(0.15)
    df = pd.DataFrame(data, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f" {len(df)} candles")
    return df


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    for p in [25, 50, 200]:
        df[f"ma{p}"] = df["close"].rolling(p).mean()

    df["vol_avg20"] = df["volume"].rolling(20).mean()
    df["vol_ratio"] = df["volume"] / df["vol_avg20"]

    # ATR
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - df["close"].shift(1)).abs(),
        (df["low"] - df["close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    df["atr14"] = tr.rolling(14).mean()

    # RSI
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
    df["bb_width"] = (df["bb_upper"] - df["bb_lower"]) / df["bb_mid"]

    # Candle anatomy
    df["body"] = (df["close"] - df["open"]).abs()
    df["range"] = df["high"] - df["low"]
    df["upper_wick_r"] = (df["high"] - df[["open", "close"]].max(axis=1)) / df["range"].replace(0, np.nan)
    df["lower_wick_r"] = (df[["open", "close"]].min(axis=1) - df["low"]) / df["range"].replace(0, np.nan)

    # MA50 slope (trend direction)
    df["ma50_slope"] = (df["ma50"] - df["ma50"].shift(5)) / df["ma50"].shift(5) * 100

    # Range detection: MA50 flat + price oscillating
    df["ma50_flat"] = df["ma50_slope"].abs() < 0.3  # slope < 0.3% over 5 bars

    # Recent high/low for range trading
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
        avg_bars = np.mean([t.bars_held for t in self.trades])
        return float(np.mean(r) / s * np.sqrt(8766 / max(avg_bars, 1)))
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


def run_bt(df, mask, direction, name, tp, sl, hold, cooldown=6) -> Result:
    res = Result(name=name)
    last = -cooldown - 1
    for i in df.index[mask.fillna(False)]:
        if i - last < cooldown: continue
        t = sim_trade(df, i, direction, tp, sl, hold)
        if t:
            res.trades.append(t)
            last = i
    return res


# ═══════════════════════════════════════════════
# STRATEGY DEFINITIONS
# ═══════════════════════════════════════════════


def strat1_pullback50_trend(df):
    """50선 눌림 + MA200 트렌드 필터.
    불장단타왕 핵심: 50선 눌림은 추세 방향에서만 유효.
    - Long: close > MA200, MA50 pullback
    - Short: close < MA200, MA50 반등 숏
    """
    # Long: above MA200, pullback to MA50
    above200 = df["close"] > df["ma200"]
    touch50_long = (df["low"].shift(1) <= df["ma50"].shift(1) * 1.005) & \
                   (df["low"].shift(1) >= df["ma50"].shift(1) * 0.99)
    bounce = (df["close"] > df["open"]) & (df["close"] > df["ma50"])
    was_above = df["close"].shift(2) > df["ma50"].shift(2)
    long_sig = above200 & was_above & touch50_long & bounce

    # Short: below MA200, rally to MA50
    below200 = df["close"] < df["ma200"]
    touch50_short = (df["high"].shift(1) >= df["ma50"].shift(1) * 0.995) & \
                    (df["high"].shift(1) <= df["ma50"].shift(1) * 1.01)
    reject = (df["close"] < df["open"]) & (df["close"] < df["ma50"])
    was_below = df["close"].shift(2) < df["ma50"].shift(2)
    short_sig = below200 & was_below & touch50_short & reject

    return {"50눌림+트렌드(롱)": (long_sig, "long"), "오름숏(MA50반등)": (short_sig, "short")}


def strat2_range_trading(df):
    """박스권 상하단 매매.
    MA50 기울기가 평탄할 때 (횡보), 48시간 레인지의 상하단에서 매매.
    """
    is_range = df["ma50_flat"]
    rh = df["range_high"].shift(1)
    rl = df["range_low"].shift(1)
    range_size = (rh - rl) / rl * 100

    # Only trade when range is meaningful (2-8%)
    valid_range = (range_size > 2.0) & (range_size < 8.0)

    # Long at bottom of range
    near_low = df["low"] <= rl * 1.01
    bounce = df["close"] > df["open"]
    long_sig = is_range & valid_range & near_low & bounce

    # Short at top of range
    near_high = df["high"] >= rh * 0.99
    reject = df["close"] < df["open"]
    short_sig = is_range & valid_range & near_high & reject

    return {"박스권 하단 롱": (long_sig, "long"), "박스권 상단 숏": (short_sig, "short")}


def strat3_orumsyot(df):
    """오름숏: 하락추세에서 반등 시 숏.
    MA200 아래 + MA50 아래에서 반등이 MA25 또는 이전 저항에 닿으면 숏.
    """
    downtrend = (df["close"] < df["ma200"]) & (df["ma50"] < df["ma200"])
    # Rally: 3 bars of recovery
    rally = (df["close"] > df["close"].shift(3)) & (df["close"].shift(1) > df["close"].shift(2))
    # Hitting resistance: near MA25 or MA50
    at_resistance = (df["high"] >= df["ma25"] * 0.99) | (df["high"] >= df["ma50"] * 0.99)
    # Rejection candle
    bearish = df["close"] < df["open"]
    upper_wick = df["upper_wick_r"] > 0.3

    sig = downtrend & rally & at_resistance & (bearish | upper_wick)
    return {"오름숏(하락추세)": (sig, "short")}


def strat4_nieun_vol(df):
    """니은자 + 거래량 확인.
    백테스트 v2에서 PF 1.87 기록한 조합.
    """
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
    """청산캐스케이드 역추세 (숏).
    윗꼬리 60%+ / 거래량 2x+ / ATR 1.5x+ / 캔들 하반부 마감.
    """
    atr_ratio = df["range"] / df["atr14"]
    sig = (df["upper_wick_r"] >= 0.6) & \
          (df["vol_ratio"] >= 2.0) & \
          (df["close"] < (df["high"] + df["low"]) / 2) & \
          (atr_ratio >= 1.5)
    return {"청산캐스케이드 숏": (sig, "short")}


def strat6_scaled_entry(df):
    """분할진입 시뮬레이션: 50선 눌림에서 10% 진입, 1% 추가 하락 시 추가 진입.
    이건 별도 시뮬레이션 로직 필요 — 여기서는 '2차 진입 조건'만 테스트.
    첫 눌림 후 1% 추가 하락이 온 뒤 반등하는 경우.
    """
    # First touch: MA50 pullback
    touch1 = (df["low"].shift(2) <= df["ma50"].shift(2) * 1.005) & \
             (df["close"].shift(2) > df["ma50"].shift(2))
    # Additional 1% dip
    deeper_dip = df["low"].shift(1) < df["ma50"].shift(1) * 0.99
    # Recovery
    bounce = (df["close"] > df["open"]) & (df["close"] > df["ma50"])
    above200 = df["close"] > df["ma200"]

    sig = touch1 & deeper_dip & bounce & above200
    return {"분할진입(2차눌림)": (sig, "long")}


def strat7_bb_squeeze(df):
    """BB 수축 돌파 + 트렌드.
    볼린저밴드 좁아진 후 상단/하단 돌파 — 추세 시작 시점.
    """
    narrow = df["bb_width"] < df["bb_width"].rolling(50).quantile(0.2)
    was_narrow = narrow.shift(1) | narrow.shift(2) | narrow.shift(3)

    # Bullish breakout (above MA50)
    bull_break = was_narrow & (df["close"] > df["bb_upper"]) & (df["close"] > df["ma50"])
    # Bearish breakout (below MA50)
    bear_break = was_narrow & (df["close"] < df["bb_lower"]) & (df["close"] < df["ma50"])

    return {"BB돌파 롱": (bull_break, "long"), "BB돌파 숏": (bear_break, "short")}


def strat8_ensemble(df, all_signals: dict[str, tuple[pd.Series, str]]) -> dict:
    """종합 앙상블: 같은 방향 신호 2개+ 동시 발동 시 진입.
    개별 패턴보다 높은 확신도를 기대.
    """
    long_votes = pd.Series(0.0, index=df.index)
    short_votes = pd.Series(0.0, index=df.index)

    for name, (mask, direction) in all_signals.items():
        m = mask.fillna(False).astype(float)
        if direction == "long":
            long_votes += m
        elif direction == "short":
            short_votes += m

    ensemble_long = long_votes >= 2
    ensemble_short = short_votes >= 2

    return {"앙상블 롱(2+)": (ensemble_long, "long"), "앙상블 숏(2+)": (ensemble_short, "short")}


# ═══════════════════════════════════════════════
# WALK-FORWARD + REPORTING
# ═══════════════════════════════════════════════


def split_walkforward(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split into IS (first 60%) and OOS (last 40%)."""
    split_idx = int(len(df) * 0.6)
    return df.iloc[:split_idx].reset_index(drop=True), df.iloc[split_idx:].reset_index(drop=True)


def print_header(label: str):
    print(f"\n{'='*95}")
    print(f"  {label}")
    print(f"{'='*95}")
    print(f"  {'전략':<26s} {'N':>4s} {'승률':>6s} {'평균':>7s} {'총PnL':>8s} {'PF':>6s} {'MDD':>7s} {'Sharpe':>7s} {'보유':>5s} {'빈도':>7s}")
    print(f"  {'─'*26} {'─'*4} {'─'*6} {'─'*7} {'─'*8} {'─'*6} {'─'*7} {'─'*7} {'─'*5} {'─'*7}")


def print_row(res: Result, total_days: float):
    if res.n == 0:
        print(f"  {res.name:<26s}    — (no signals)")
        return
    pf = f"{res.pf:.2f}" if res.pf < 100 else "∞"
    freq = res.n / total_days if total_days > 0 else 0
    print(
        f"  {res.name:<26s} {res.n:>4d} {res.wr:>5.1%} "
        f"{res.avg:>+6.2f}% {res.total:>+7.1f}% {pf:>6s} "
        f"{res.mdd:>+6.1f}% {res.sharpe:>+6.2f} {res.avg_bars:>4.0f}h "
        f"{freq:>5.2f}/d"
    )


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--symbol", default="BTC/USDT:USDT")
    args = parser.parse_args()

    df_raw = fetch_data(args.symbol, "1h", args.days)
    df_raw = add_indicators(df_raw)
    valid = max(df_raw["ma200"].first_valid_index() or 0, 50)
    df = df_raw.iloc[valid:].reset_index(drop=True)

    df_is, df_oos = split_walkforward(df)

    print(f"\n📐 전체: {df['timestamp'].iloc[0].date()} ~ {df['timestamp'].iloc[-1].date()} ({len(df)} bars)")
    print(f"   IS:  {df_is['timestamp'].iloc[0].date()} ~ {df_is['timestamp'].iloc[-1].date()} ({len(df_is)} bars)")
    print(f"   OOS: {df_oos['timestamp'].iloc[0].date()} ~ {df_oos['timestamp'].iloc[-1].date()} ({len(df_oos)} bars)")

    # TP/SL configs
    configs = [
        ("TP2/SL1/24h", 2.0, 1.0, 24),
        ("TP3/SL1.5/48h", 3.0, 1.5, 48),
        ("TP5/SL2/72h", 5.0, 2.0, 72),
    ]

    # Collect all signals for ensemble
    all_signals = {}

    def collect_strat(fn, target_df):
        sigs = fn(target_df)
        return sigs

    # ═══ Run each config ═══
    best_results = []  # (name, config, is_result, oos_result)

    for cfg_label, tp, sl, hold in configs:
        is_results = []
        oos_results = []

        # Generate all signals for IS and OOS
        strat_fns = [strat1_pullback50_trend, strat2_range_trading, strat3_orumsyot,
                     strat4_nieun_vol, strat5_liq_cascade, strat6_scaled_entry, strat7_bb_squeeze]

        all_is_sigs = {}
        all_oos_sigs = {}

        for fn in strat_fns:
            for name, (mask, direction) in fn(df_is).items():
                all_is_sigs[name] = (mask, direction)
                is_results.append(run_bt(df_is, mask, direction, name, tp, sl, hold))
            for name, (mask, direction) in fn(df_oos).items():
                all_oos_sigs[name] = (mask, direction)
                oos_results.append(run_bt(df_oos, mask, direction, name, tp, sl, hold))

        # Ensemble
        for name, (mask, direction) in strat8_ensemble(df_is, all_is_sigs).items():
            is_results.append(run_bt(df_is, mask, direction, name, tp, sl, hold))
        for name, (mask, direction) in strat8_ensemble(df_oos, all_oos_sigs).items():
            oos_results.append(run_bt(df_oos, mask, direction, name, tp, sl, hold))

        # Print IS
        is_days = (df_is["timestamp"].iloc[-1] - df_is["timestamp"].iloc[0]).total_seconds() / 86400
        print_header(f"📊 IS (In-Sample) — {cfg_label}")
        for r in sorted(is_results, key=lambda x: -x.total):
            print_row(r, is_days)

        # Print OOS
        oos_days = (df_oos["timestamp"].iloc[-1] - df_oos["timestamp"].iloc[0]).total_seconds() / 86400
        print_header(f"🔬 OOS (Out-of-Sample) — {cfg_label}")
        for r in sorted(oos_results, key=lambda x: -x.total):
            print_row(r, oos_days)

        # Track for final analysis
        for is_r, oos_r in zip(
            sorted(is_results, key=lambda x: x.name),
            sorted(oos_results, key=lambda x: x.name),
        ):
            best_results.append((is_r.name, cfg_label, is_r, oos_r))

    # ═══ FINAL ANALYSIS ═══
    print(f"\n\n{'═'*95}")
    print(f"  🏆 종합 순위: IS에서 PF>1.0 & OOS에서도 PF>1.0인 전략만")
    print(f"{'═'*95}")
    print(f"  {'전략':<26s} {'세팅':<16s} │ {'IS':^30s} │ {'OOS':^30s} │ {'판정':>4s}")
    print(f"  {'─'*26} {'─'*16} │ {'N':>3s} {'WR':>5s} {'PF':>5s} {'PnL':>7s} {'MDD':>6s} │ {'N':>3s} {'WR':>5s} {'PF':>5s} {'PnL':>7s} {'MDD':>6s} │")

    # Filter: IS profitable + OOS profitable
    valid = [(n, c, i, o) for n, c, i, o in best_results
             if i.n >= 3 and o.n >= 2 and i.pf > 1.0 and o.pf > 1.0]
    valid.sort(key=lambda x: -(x[2].pf + x[3].pf))

    for name, cfg, is_r, oos_r in valid:
        is_pf = f"{is_r.pf:.2f}" if is_r.pf < 100 else "∞"
        oos_pf = f"{oos_r.pf:.2f}" if oos_r.pf < 100 else "∞"

        # Grade
        if is_r.pf >= 1.3 and oos_r.pf >= 1.2 and is_r.mdd > -20 and oos_r.mdd > -20:
            grade = "🟢 A"
        elif is_r.pf >= 1.1 and oos_r.pf >= 1.0:
            grade = "🟡 B"
        else:
            grade = "⚪ C"

        print(
            f"  {name:<26s} {cfg:<16s} │ {is_r.n:>3d} {is_r.wr:>4.0%} {is_pf:>5s} {is_r.total:>+6.1f}% {is_r.mdd:>+5.1f}% │"
            f" {oos_r.n:>3d} {oos_r.wr:>4.0%} {oos_pf:>5s} {oos_r.total:>+6.1f}% {oos_r.mdd:>+5.1f}% │ {grade}"
        )

    # Failed in OOS
    failed = [(n, c, i, o) for n, c, i, o in best_results
              if i.n >= 3 and i.pf > 1.0 and (o.n < 2 or o.pf <= 1.0)]
    if failed:
        print(f"\n  ── IS 수익 but OOS 실패 (과적합 의심) ──")
        for name, cfg, is_r, oos_r in failed[:5]:
            is_pf = f"{is_r.pf:.2f}" if is_r.pf < 100 else "∞"
            oos_pf = f"{oos_r.pf:.2f}" if oos_r.pf < 100 else "∞"
            print(f"  {name:<26s} {cfg:<16s} │ IS: PF {is_pf} +{is_r.total:+.1f}% │ OOS: PF {oos_pf} {oos_r.total:+.1f}%  ❌ 과적합")

    # AUTOMATION RECOMMENDATION
    print(f"\n\n{'═'*95}")
    print(f"  💡 자동화 추천 전략")
    print(f"{'═'*95}")

    auto_candidates = [(n, c, i, o) for n, c, i, o in valid
                       if i.pf >= 1.2 and o.pf >= 1.0 and o.n >= 3]
    auto_candidates.sort(key=lambda x: x[3].pf, reverse=True)  # sort by OOS PF

    if auto_candidates:
        for rank, (name, cfg, is_r, oos_r) in enumerate(auto_candidates[:5], 1):
            oos_pf = f"{oos_r.pf:.2f}" if oos_r.pf < 100 else "∞"
            is_pf = f"{is_r.pf:.2f}" if is_r.pf < 100 else "∞"
            total_trades = is_r.n + oos_r.n
            total_days = (df["timestamp"].iloc[-1] - df["timestamp"].iloc[0]).total_seconds() / 86400
            freq = total_trades / total_days
            print(f"  {rank}. {name} ({cfg})")
            print(f"     IS: PF {is_pf} | 승률 {is_r.wr:.0%} | {is_r.total:+.1f}% | MDD {is_r.mdd:+.1f}%")
            print(f"     OOS: PF {oos_pf} | 승률 {oos_r.wr:.0%} | {oos_r.total:+.1f}% | MDD {oos_r.mdd:+.1f}%")
            print(f"     빈도: {freq:.2f}/일 | 평균보유: {(is_r.avg_bars + oos_r.avg_bars)/2:.0f}h")
    else:
        print("  ⚠️ 모든 세팅에서 IS+OOS 동시 수익 전략 없음. 파라미터 조정 필요.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
