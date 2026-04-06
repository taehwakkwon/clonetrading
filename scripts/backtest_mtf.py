#!/usr/bin/env python3
"""Multi-timeframe backtest: same strategies across 15m/1h/4h.

Tests whether the optimal regime+strategy system (found on 4h) holds on other TFs.
Regime detection uses 4h candles (proven); strategy entries use test TF candles.
Hold/cooldown scaled to equivalent calendar time across TFs.

Output: data/mtf_report.md, data/mtf_results.json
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
# DATA
# ═══════════════════════════════════════════════

def fetch_data(symbol: str, timeframe: str, days: int) -> pd.DataFrame | None:
    import ccxt
    exchange = ccxt.binance({"options": {"defaultType": "swap"}})
    since = exchange.parse8601(
        (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0)
         - pd.Timedelta(days=days)).isoformat()
    )
    data, cursor = [], since
    print(f"    📡 {symbol} {timeframe} ({days}d)...", end="", flush=True)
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
    df["ma50_slope"] = (df["ma50"] - df["ma50"].shift(5)) / df["ma50"].shift(5) * 100
    return df


# ═══════════════════════════════════════════════
# SIMULATION
# ═══════════════════════════════════════════════

@dataclass
class Trade:
    direction: str
    entry_price: float
    pnl_pct: float = 0.0
    exit_reason: str = ""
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
        return gp / gl if gl > 0 else float("inf") if gp > 0 else 0
    @property
    def mdd(self):
        if not self.trades: return 0
        eq = np.cumsum([t.pnl_pct for t in self.trades])
        return float(np.min(eq - np.maximum.accumulate(eq)))
    @property
    def sharpe(self):
        if len(self.trades) < 5: return 0
        r = [t.pnl_pct for t in self.trades]
        s = np.std(r)
        if s == 0: return 0
        avg_bars = np.mean([t.bars_held for t in self.trades])
        avg_hours = avg_bars * self.hours_per_bar
        return float(np.mean(r) / s * np.sqrt(8766 / max(avg_hours, 1)))


def sim_trade(df, idx, direction, tp, sl, max_hold, delay=1) -> Trade | None:
    ei = idx + delay
    if ei >= len(df): return None
    ep = df.iloc[ei]["open"]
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
                return Trade(direction, ep, -sl - COST_BPS/10000*100, "sl", bars)
            if h >= tp_p:
                return Trade(direction, ep, tp - COST_BPS/10000*100, "tp", bars)
        else:
            if h >= sl_p:
                return Trade(direction, ep, -sl - COST_BPS/10000*100, "sl", bars)
            if l <= tp_p:
                return Trade(direction, ep, tp - COST_BPS/10000*100, "tp", bars)
    li = min(ei + max_hold, len(df) - 1)
    xp = df.iloc[li]["close"]
    pnl = ((xp - ep) / ep if direction == "long" else (ep - xp) / ep) * 100 - COST_BPS / 100
    return Trade(direction, ep, round(pnl, 4), "timeout", li - ei)


def run_bt(df, mask, direction, name, tp, sl, hold, cooldown, hours_per_bar=4.0) -> Result:
    res = Result(name=name, hours_per_bar=hours_per_bar)
    last = -cooldown - 1
    for i in df.index[mask.fillna(False)]:
        if i - last < cooldown: continue
        t = sim_trade(df, i, direction, tp, sl, hold)
        if t:
            res.trades.append(t)
            last = i
    return res


# ═══════════════════════════════════════════════
# STRATEGIES (top 5 shorts from full search)
# ═══════════════════════════════════════════════

def get_strategies(df: pd.DataFrame) -> list[tuple[str, pd.Series, str]]:
    signals = []

    # 1. 오름숏(하락추세) — #1 overall
    downtrend = (df["close"] < df["ma200"]) & (df["ma50"] < df["ma200"])
    rally = (df["close"] > df["close"].shift(3)) & (df["close"].shift(1) > df["close"].shift(2))
    at_res = (df["high"] >= df["ma25"] * 0.99) | (df["high"] >= df["ma50"] * 0.99)
    bearish = df["close"] < df["open"]
    upper_wick = df["upper_wick_r"] > 0.3
    signals.append(("오름숏(하락추세)", downtrend & rally & at_res & (bearish | upper_wick), "short"))

    # 2. BB돌파 숏
    narrow = df["bb_width"] < df["bb_width"].rolling(50).quantile(0.2)
    was_narrow = narrow.shift(1) | narrow.shift(2) | narrow.shift(3)
    signals.append(("BB돌파 숏", was_narrow & (df["close"] < df["bb_lower"]) & (df["close"] < df["ma50"]), "short"))

    # 3. 청산캐스케이드 숏
    atr_ratio = df["range"] / df["atr14"]
    signals.append(("청산캐스케이드 숏",
        (df["upper_wick_r"] >= 0.6) & (df["vol_ratio"] >= 2.0) &
        (df["close"] < (df["high"] + df["low"]) / 2) & (atr_ratio >= 1.5), "short"))

    # 4. MA25/50 크로스숏
    below200 = df["close"] < df["ma200"]
    ma25_cross_down = (df["ma25"] < df["ma50"]) & (df["ma25"].shift(1) >= df["ma50"].shift(1))
    signals.append(("MA25/50 크로스숏", ma25_cross_down & below200, "short"))

    # 5. 거래량급증 추세숏
    big_vol = df["vol_ratio"] >= 3.0
    bearish_candle = (df["close"] < df["open"]) & (df["body"] > df["range"] * 0.6)
    signals.append(("거래량급증 추세숏", big_vol & bearish_candle & (df["close"] < df["ma50"]) & below200, "short"))

    return signals


# ═══════════════════════════════════════════════
# REGIME (4h-based, aligned to test TF)
# ═══════════════════════════════════════════════

def compute_regime_4h(df_4h: pd.DataFrame) -> pd.Series:
    """Compute bull/bear regime on 4h data. Returns boolean Series (True=bull)."""
    ma200 = df_4h["close"].rolling(200).mean()
    return df_4h["close"] > ma200


def align_regime_to_tf(df_4h: pd.DataFrame, regime_4h: pd.Series, df_tf: pd.DataFrame) -> pd.Series:
    """Align 4h regime to lower TF bars using forward-fill."""
    regime_df = pd.DataFrame({
        "timestamp": df_4h["timestamp"],
        "is_bull": regime_4h.values,
    }).set_index("timestamp").sort_index()

    # Reindex to test TF timestamps with forward fill
    aligned = regime_df.reindex(df_tf["timestamp"], method="ffill")
    result = aligned["is_bull"].fillna(False)
    result.index = df_tf.index
    return result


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

# Timeframes with scaling factors (relative to 4h baseline)
# hold_bars and cooldown scale so calendar time stays constant
# 4h baseline: hold=48 bars (8 days), cooldown=3 bars (12 hours)
TF_CONFIGS = [
    # (tf_label, ccxt_tf, hours_per_bar, hold_bars, cooldown_bars, fetch_days)
    ("5m",  "5m",  0.083, 2304, 144, 180),
    ("15m", "15m", 0.25, 768, 48, 400),
    ("1h",  "1h",  1.0,  192, 12, 540),
    ("4h",  "4h",  4.0,  48,  3,  540),
    ("1d",  "1d",  24.0, 8,   1,  1460),
]

TP, SL = 5.0, 2.0


def simulate_bh(df: pd.DataFrame) -> float:
    return (df["close"].iloc[-1] / df["open"].iloc[0] - 1) * 100


def simulate_regime_strat(df, is_bull, strat_mask, direction, hold, cooldown, hours_per_bar) -> dict:
    bar_ret = df["close"].pct_change().fillna(0)
    bull_mask = is_bull.fillna(False)
    bull_ret = (bar_ret * bull_mask.astype(float)).sum() * 100

    bear_mask = ~bull_mask
    bear_strat_mask = strat_mask & bear_mask
    res = run_bt(df, bear_strat_mask, direction, "strat", TP, SL, hold, cooldown, hours_per_bar)

    return {
        "bull_ret": round(bull_ret, 2),
        "strat_ret": round(res.total, 2),
        "strat_n": res.n,
        "strat_wr": round(res.wr, 3),
        "strat_pf": round(res.pf, 2) if res.pf < 1000 else 999,
        "strat_mdd": round(res.mdd, 2),
        "strat_sharpe": round(res.sharpe, 2),
        "total": round(bull_ret + res.total, 2),
    }


# ═══════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════

def main():
    print("=" * 85)
    print("  다중 TF 백테스트: 5전략 × 3 TF(15m/1h/4h) × 6코인")
    print("  레짐: 4h price>ma200 (고정) | 전략: 테스트 TF | TP5/SL2")
    print("=" * 85)

    t0 = time.time()
    all_results = []

    for coin_name, symbol in COINS:
        print(f"\n{'═'*85}")
        print(f"  {coin_name}")
        print(f"{'═'*85}")

        # Fetch 4h data for regime (always needed)
        df_4h_raw = fetch_data(symbol, "4h", 540)
        if df_4h_raw is None or len(df_4h_raw) < 300:
            print(f"  ⚠️ Skipping {coin_name}")
            continue

        regime_4h = compute_regime_4h(df_4h_raw)

        for tf_label, ccxt_tf, hours_per_bar, hold, cooldown, fetch_days in TF_CONFIGS:
            # Fetch TF data (reuse 4h if same)
            if ccxt_tf == "4h":
                df_raw = df_4h_raw
            else:
                df_raw = fetch_data(symbol, ccxt_tf, fetch_days)
                if df_raw is None or len(df_raw) < 300:
                    print(f"    ⚠️ Skipping {tf_label}")
                    continue

            df_raw = add_indicators(df_raw)
            valid_start = max(df_raw["ma200"].first_valid_index() or 0, 50)
            df = df_raw.iloc[valid_start:].reset_index(drop=True)

            split = int(len(df) * 0.6)
            df_is = df.iloc[:split].reset_index(drop=True)
            df_oos = df.iloc[split:].reset_index(drop=True)

            if len(df_oos) < 100:
                print(f"    ⚠️ {tf_label}: OOS too short ({len(df_oos)} bars)")
                continue

            # Align 4h regime to this TF
            is_bull_is = align_regime_to_tf(df_4h_raw, regime_4h, df_is)
            is_bull_oos = align_regime_to_tf(df_4h_raw, regime_4h, df_oos)

            bh_oos = simulate_bh(df_oos)
            strategies = get_strategies(df_oos)
            strategies_is = get_strategies(df_is)

            oos_days = (df_oos["timestamp"].iloc[-1] - df_oos["timestamp"].iloc[0]).days

            for (s_name, s_mask_oos, s_dir), (_, s_mask_is, _) in zip(strategies, strategies_is):
                # Pure strategy (no regime)
                pure_oos = run_bt(df_oos, s_mask_oos, s_dir, s_name, TP, SL, hold, cooldown, hours_per_bar)

                # Regime-switched
                rs_oos = simulate_regime_strat(df_oos, is_bull_oos, s_mask_oos, s_dir, hold, cooldown, hours_per_bar)
                rs_is = simulate_regime_strat(df_is, is_bull_is, s_mask_is, s_dir, hold, cooldown, hours_per_bar)

                alpha_vs_bh = rs_oos["total"] - bh_oos
                freq = pure_oos.n / max(oos_days, 1)

                r = {
                    "coin": coin_name, "tf": tf_label, "strategy": s_name,
                    "direction": s_dir, "hours_per_bar": hours_per_bar,
                    "bh_oos": round(bh_oos, 2),
                    "pure_oos": round(pure_oos.total, 2), "pure_oos_n": pure_oos.n,
                    "rs_is": rs_is, "rs_oos": rs_oos,
                    "alpha_vs_bh": round(alpha_vs_bh, 2),
                    "freq_per_day": round(freq, 2),
                    "oos_days": oos_days,
                }
                all_results.append(r)

        # Print summary for this coin
        coin_r = [r for r in all_results if r["coin"] == coin_name]
        if not coin_r:
            continue

        print(f"\n  {'TF':<4s} {'전략':<18s} │ {'순수OOS':>8s} {'레짐OOS':>8s} {'αvsB&H':>8s} │ {'N':>4s} {'WR':>4s} {'PF':>5s} {'Sharpe':>7s} {'빈도':>6s}")
        print(f"  {'─'*4} {'─'*18} │ {'─'*8} {'─'*8} {'─'*8} │ {'─'*4} {'─'*4} {'─'*5} {'─'*7} {'─'*6}")

        for tf_label, _, _, _, _, _ in TF_CONFIGS:
            tf_r = sorted([r for r in coin_r if r["tf"] == tf_label],
                          key=lambda x: -x["rs_oos"]["total"])
            for r in tf_r[:3]:  # top 3 per TF
                rs = r["rs_oos"]
                pf = f"{rs['strat_pf']:.1f}" if rs['strat_pf'] < 100 else "∞"
                print(f"  {r['tf']:<4s} {r['strategy']:<18s} │ "
                      f"{r['pure_oos']:>+7.1f}% {rs['total']:>+7.1f}% {r['alpha_vs_bh']:>+7.1f}% │ "
                      f"{rs['strat_n']:>4d} {rs['strat_wr']:>3.0%} {pf:>5s} {rs['strat_sharpe']:>+6.2f} "
                      f"{r['freq_per_day']:>5.2f}/d")

    elapsed = time.time() - t0

    # ═══ GLOBAL ANALYSIS ═══
    print(f"\n\n{'═'*85}")
    print(f"  TF별 종합 비교 (전 코인 평균, 오름숏 하락추세 기준)")
    print(f"{'═'*85}")

    for tf_label, _, _, _, _, _ in TF_CONFIGS:
        tf_r = [r for r in all_results if r["tf"] == tf_label and r["strategy"] == "오름숏(하락추세)"]
        if not tf_r:
            continue
        avg_alpha = np.mean([r["alpha_vs_bh"] for r in tf_r])
        avg_total = np.mean([r["rs_oos"]["total"] for r in tf_r])
        avg_n = np.mean([r["rs_oos"]["strat_n"] for r in tf_r])
        avg_wr = np.mean([r["rs_oos"]["strat_wr"] for r in tf_r])
        avg_pf = np.mean([r["rs_oos"]["strat_pf"] for r in tf_r if r["rs_oos"]["strat_pf"] < 100])
        avg_sharpe = np.mean([r["rs_oos"]["strat_sharpe"] for r in tf_r])
        avg_mdd = np.mean([r["rs_oos"]["strat_mdd"] for r in tf_r])
        n_alpha = sum(1 for r in tf_r if r["alpha_vs_bh"] > 0)
        print(f"\n  {tf_label}:")
        print(f"    평균 레짐OOS: {avg_total:+.1f}% | α: {avg_alpha:+.1f}%p | 성공: {n_alpha}/6")
        print(f"    평균 N: {avg_n:.0f} | WR: {avg_wr:.0%} | PF: {avg_pf:.2f} | Sharpe: {avg_sharpe:+.2f} | MDD: {avg_mdd:+.1f}%")

    # ═══ BEST TF PER COIN ═══
    print(f"\n{'═'*85}")
    print(f"  코인별 최적 TF (오름숏 하락추세 기준)")
    print(f"{'═'*85}")
    print(f"\n  {'코인':<5s} {'최적TF':<6s} {'레짐OOS':>8s} {'αvsB&H':>8s} │ {'15m':>8s} {'1h':>8s} {'4h':>8s}")
    print(f"  {'─'*5} {'─'*6} {'─'*8} {'─'*8} │ {'─'*8} {'─'*8} {'─'*8}")

    for coin_name, _ in COINS:
        coin_orumsyot = [r for r in all_results
                         if r["coin"] == coin_name and r["strategy"] == "오름숏(하락추세)"]
        if not coin_orumsyot:
            continue
        best = max(coin_orumsyot, key=lambda x: x["rs_oos"]["total"])
        tf_vals = {}
        for r in coin_orumsyot:
            tf_vals[r["tf"]] = r["rs_oos"]["total"]
        v15 = tf_vals.get("15m", 0)
        v1h = tf_vals.get("1h", 0)
        v4h = tf_vals.get("4h", 0)
        print(f"  {coin_name:<5s} {best['tf']:<6s} {best['rs_oos']['total']:>+7.1f}% {best['alpha_vs_bh']:>+7.1f}% │ "
              f"{v15:>+7.1f}% {v1h:>+7.1f}% {v4h:>+7.1f}%")

    # ═══ STRATEGY × TF HEATMAP ═══
    print(f"\n{'═'*85}")
    print(f"  전략 × TF 히트맵 (6코인 평균 레짐OOS)")
    print(f"{'═'*85}")

    strat_names = sorted(set(r["strategy"] for r in all_results))
    print(f"\n  {'전략':<18s} │ {'15m':>8s} {'1h':>8s} {'4h':>8s} │ {'최적TF':<5s}")
    print(f"  {'─'*18} │ {'─'*8} {'─'*8} {'─'*8} │ {'─'*5}")

    for s in strat_names:
        vals = {}
        for tf_label, _, _, _, _, _ in TF_CONFIGS:
            subset = [r for r in all_results if r["strategy"] == s and r["tf"] == tf_label]
            vals[tf_label] = np.mean([r["rs_oos"]["total"] for r in subset]) if subset else 0
        best_tf = max(vals, key=vals.get)
        print(f"  {s:<18s} │ {vals.get('15m',0):>+7.1f}% {vals.get('1h',0):>+7.1f}% {vals.get('4h',0):>+7.1f}% │ {best_tf}")

    # ═══ SAVE ═══
    out_dir = PROJECT_ROOT / "data"
    out_dir.mkdir(exist_ok=True)

    json_path = out_dir / "mtf_results.json"
    json_path.write_text(json.dumps(all_results, ensure_ascii=False, indent=2, default=str))

    report = generate_report(all_results)
    md_path = out_dir / "mtf_report.md"
    md_path.write_text(report, encoding="utf-8")

    print(f"\n  ✅ Results: {json_path}")
    print(f"  ✅ Report: {md_path}")
    print(f"  실험 완료: {elapsed:.0f}초 | {len(all_results)}개 조합")

    return 0


def generate_report(all_results) -> str:
    lines = []
    w = lines.append
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    coins = sorted(set(r["coin"] for r in all_results))
    tfs = [tf for tf, *_ in TF_CONFIGS]

    w("# 다중 타임프레임(MTF) 백테스트 보고서")
    w("")
    w(f"> 생성일: {now}")
    w(f"> 코인: {', '.join(coins)}")
    w(f"> TF: {', '.join(tfs)} | 레짐: 4h price>ma200 (고정)")
    w(f"> 전략: 5개 숏 | TP5/SL2 | 비용: {COST_BPS}bps RT | WF IS60/OOS40")
    w("")

    # Strategy × TF heatmap
    w("## 전략 × TF 히트맵 (6코인 평균 레짐전환 OOS)")
    w("")
    header = "| 전략 | " + " | ".join(tfs) + " | 최적 TF |"
    sep = "|------|" + "|".join(["-----"] * len(tfs)) + "|---------|"
    w(header)
    w(sep)

    strat_names = sorted(set(r["strategy"] for r in all_results))
    for s in strat_names:
        vals = {}
        for tf in tfs:
            subset = [r for r in all_results if r["strategy"] == s and r["tf"] == tf]
            vals[tf] = np.mean([r["rs_oos"]["total"] for r in subset]) if subset else 0
        best_tf = max(vals, key=vals.get)
        cells = " | ".join(f"{vals[tf]:+.1f}%" for tf in tfs)
        w(f"| {s} | {cells} | **{best_tf}** |")
    w("")

    # Coin × TF (오름숏 only)
    w("## 코인별 TF 비교 (오름숏 하락추세)")
    w("")
    header = "| 코인 | " + " | ".join(tfs) + " | 최적 TF | α vs B&H |"
    sep = "|------|" + "|".join(["-----"] * len(tfs)) + "|---------|----------|"
    w(header)
    w(sep)

    for coin in coins:
        vals = {}
        for tf in tfs:
            subset = [r for r in all_results
                      if r["coin"] == coin and r["strategy"] == "오름숏(하락추세)" and r["tf"] == tf]
            vals[tf] = subset[0]["rs_oos"]["total"] if subset else 0
        best_tf = max(vals, key=vals.get)
        best_r = [r for r in all_results
                  if r["coin"] == coin and r["strategy"] == "오름숏(하락추세)" and r["tf"] == best_tf]
        alpha = best_r[0]["alpha_vs_bh"] if best_r else 0
        cells = " | ".join(f"{vals[tf]:+.1f}%" for tf in tfs)
        w(f"| {coin} | {cells} | **{best_tf}** | {alpha:+.1f}%p |")
    w("")

    # TF 품질 요약 (오름숏 기준) — 수익, PF, Sharpe, MDD, N
    w("## TF별 품질 요약 (오름숏 하락추세, 6코인 평균)")
    w("")
    w("| TF | 평균 α | 성공 | N | WR | PF | Sharpe | MDD |")
    w("|----|-------|-----|---|----|-----|--------|-----|")
    for tf in tfs:
        rows = [r for r in all_results if r["tf"] == tf and r["strategy"] == "오름숏(하락추세)"]
        if not rows:
            continue
        avg_alpha = np.mean([r["alpha_vs_bh"] for r in rows])
        n_alpha = sum(1 for r in rows if r["alpha_vs_bh"] > 0)
        avg_n = np.mean([r["rs_oos"]["strat_n"] for r in rows])
        avg_wr = np.mean([r["rs_oos"]["strat_wr"] for r in rows])
        pfs = [r["rs_oos"]["strat_pf"] for r in rows if r["rs_oos"]["strat_pf"] < 100]
        avg_pf = np.mean(pfs) if pfs else 0
        avg_sharpe = np.mean([r["rs_oos"]["strat_sharpe"] for r in rows])
        avg_mdd = np.mean([r["rs_oos"]["strat_mdd"] for r in rows])
        w(f"| {tf} | {avg_alpha:+.1f}%p | {n_alpha}/6 | {avg_n:.0f} | {avg_wr:.0%} | {avg_pf:.2f} | {avg_sharpe:+.2f} | {avg_mdd:+.1f}% |")
    w("")

    w("---")
    w(f"*{now} | regime=4h price>ma200 | {COST_BPS}bps RT | WF IS60/OOS40*")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
