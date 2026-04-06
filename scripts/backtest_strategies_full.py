#!/usr/bin/env python3
"""Full strategy search: 13 strategies × 3 TP/SL × 6 coins × regime(price>ma200).

Expands beyond the per-coin "best 1" from prior research to find truly optimal
strategy+config combinations for regime-switched trading.

Strategies tested:
  Existing (8): 50눌림롱, 오름숏(MA50), 박스권 하단롱/상단숏, 오름숏(하락추세),
                니은자+거래량, 청산캐스케이드숏, 분할진입, BB돌파롱/숏
  New (5):      RSI과매도롱, RSI과매수숏, 거래량급증롱/숏, 장대양봉추세, MA크로스롱

TP/SL configs: TP2/SL1, TP3/SL1.5, TP5/SL2

Output: data/strategy_search_report.md, data/strategy_search_results.json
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
# DATA + INDICATORS (reused from backtest_regime.py)
# ═══════════════════════════════════════════════

def fetch_data(symbol: str, timeframe: str, days: int) -> pd.DataFrame | None:
    import ccxt
    exchange = ccxt.binance({"options": {"defaultType": "swap"}})
    since = exchange.parse8601(
        (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0)
         - pd.Timedelta(days=days)).isoformat()
    )
    data, cursor = [], since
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
# SIMULATION
# ═══════════════════════════════════════════════

@dataclass
class Trade:
    direction: str
    entry_price: float
    exit_price: float = 0.0
    exit_reason: str = ""
    pnl_pct: float = 0.0
    bars_held: int = 0

@dataclass
class Result:
    name: str
    trades: list[Trade] = field(default_factory=list)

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
                return Trade(direction, ep, sl_p, "sl", -sl - COST_BPS/10000*100, bars)
            if h >= tp_p:
                return Trade(direction, ep, tp_p, "tp", tp - COST_BPS/10000*100, bars)
        else:
            if h >= sl_p:
                return Trade(direction, ep, sl_p, "sl", -sl - COST_BPS/10000*100, bars)
            if l <= tp_p:
                return Trade(direction, ep, tp_p, "tp", tp - COST_BPS/10000*100, bars)
    li = min(ei + max_hold, len(df) - 1)
    xp = df.iloc[li]["close"]
    pnl = ((xp - ep) / ep if direction == "long" else (ep - xp) / ep) * 100 - COST_BPS / 100
    return Trade(direction, ep, xp, "timeout", round(pnl, 4), li - ei)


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


# ═══════════════════════════════════════════════
# ALL STRATEGIES (existing 8 + new 5 = 13 signals)
# ═══════════════════════════════════════════════

def get_all_strategies(df: pd.DataFrame) -> list[tuple[str, pd.Series, str]]:
    """Return list of (name, signal_mask, direction)."""
    signals = []

    # --- Existing strategies ---
    # 1. 50눌림+트렌드 (롱)
    above200 = df["close"] > df["ma200"]
    touch = (df["low"].shift(1) <= df["ma50"].shift(1) * 1.005) & (df["low"].shift(1) >= df["ma50"].shift(1) * 0.99)
    bounce = (df["close"] > df["open"]) & (df["close"] > df["ma50"])
    was_above = df["close"].shift(2) > df["ma50"].shift(2)
    signals.append(("50눌림+트렌드(롱)", above200 & was_above & touch & bounce, "long"))

    # 2. 오름숏(MA50반등)
    below200 = df["close"] < df["ma200"]
    touch_s = (df["high"].shift(1) >= df["ma50"].shift(1) * 0.995) & (df["high"].shift(1) <= df["ma50"].shift(1) * 1.01)
    reject = (df["close"] < df["open"]) & (df["close"] < df["ma50"])
    was_below = df["close"].shift(2) < df["ma50"].shift(2)
    signals.append(("오름숏(MA50반등)", below200 & was_below & touch_s & reject, "short"))

    # 3. 박스권 하단 롱
    is_range = df["ma50_flat"]
    rh = df["range_high"].shift(1)
    rl = df["range_low"].shift(1)
    range_size = (rh - rl) / rl * 100
    valid_range = (range_size > 2.0) & (range_size < 8.0)
    near_low = df["low"] <= rl * 1.01
    signals.append(("박스권 하단 롱", is_range & valid_range & near_low & (df["close"] > df["open"]), "long"))

    # 4. 박스권 상단 숏
    near_high = df["high"] >= rh * 0.99
    signals.append(("박스권 상단 숏", is_range & valid_range & near_high & (df["close"] < df["open"]), "short"))

    # 5. 오름숏(하락추세)
    downtrend = (df["close"] < df["ma200"]) & (df["ma50"] < df["ma200"])
    rally = (df["close"] > df["close"].shift(3)) & (df["close"].shift(1) > df["close"].shift(2))
    at_res = (df["high"] >= df["ma25"] * 0.99) | (df["high"] >= df["ma50"] * 0.99)
    bearish = df["close"] < df["open"]
    upper_wick = df["upper_wick_r"] > 0.3
    signals.append(("오름숏(하락추세)", downtrend & rally & at_res & (bearish | upper_wick), "short"))

    # 6. 니은자+거래량
    lookback, flat_bars = 15, 5
    highest = df["high"].rolling(lookback).max()
    drop = (highest - df["low"]) / highest * 100
    had_drop = drop.shift(flat_bars) > 3.0
    fh = df["high"].rolling(flat_bars).max()
    fl = df["low"].rolling(flat_bars).min()
    fr = (fh - fl) / fl * 100
    is_flat_n = fr.shift(1) < 3.0
    breakout = (df["close"] > fh.shift(1)) & (df["close"] > df["open"])
    vol_ok = df["vol_ratio"] >= 1.3
    signals.append(("니은자+거래량", had_drop & is_flat_n & breakout & vol_ok, "long"))

    # 7. 청산캐스케이드 숏
    atr_ratio = df["range"] / df["atr14"]
    signals.append(("청산캐스케이드 숏",
        (df["upper_wick_r"] >= 0.6) & (df["vol_ratio"] >= 2.0) &
        (df["close"] < (df["high"] + df["low"]) / 2) & (atr_ratio >= 1.5), "short"))

    # 8. BB돌파 롱
    narrow = df["bb_width"] < df["bb_width"].rolling(50).quantile(0.2)
    was_narrow = narrow.shift(1) | narrow.shift(2) | narrow.shift(3)
    signals.append(("BB돌파 롱", was_narrow & (df["close"] > df["bb_upper"]) & (df["close"] > df["ma50"]), "long"))

    # 9. BB돌파 숏
    signals.append(("BB돌파 숏", was_narrow & (df["close"] < df["bb_lower"]) & (df["close"] < df["ma50"]), "short"))

    # 10. 분할진입(2차눌림)
    touch1 = (df["low"].shift(2) <= df["ma50"].shift(2) * 1.005) & (df["close"].shift(2) > df["ma50"].shift(2))
    deeper_dip = df["low"].shift(1) < df["ma50"].shift(1) * 0.99
    signals.append(("분할진입(2차눌림)", touch1 & deeper_dip & bounce & above200, "long"))

    # --- New strategies ---
    # 11. RSI 과매도 반등 롱
    rsi_was_oversold = df["rsi"].shift(1) < 30
    rsi_recovering = df["rsi"] > 30
    signals.append(("RSI과매도 반등롱",
        rsi_was_oversold & rsi_recovering & (df["close"] > df["open"]) & (df["close"] > df["ma50"]), "long"))

    # 12. RSI 과매수 반전 숏
    rsi_was_overbought = df["rsi"].shift(1) > 70
    rsi_dropping = df["rsi"] < 70
    signals.append(("RSI과매수 반전숏",
        rsi_was_overbought & rsi_dropping & (df["close"] < df["open"]) & (df["close"] < df["ma50"]), "short"))

    # 13. 거래량 급증 추세추종 롱
    big_vol = df["vol_ratio"] >= 3.0
    bullish_candle = (df["close"] > df["open"]) & (df["body"] > df["range"] * 0.6)
    signals.append(("거래량급증 추세롱",
        big_vol & bullish_candle & (df["close"] > df["ma50"]) & above200, "long"))

    # 14. 거래량 급증 추세추종 숏
    bearish_candle = (df["close"] < df["open"]) & (df["body"] > df["range"] * 0.6)
    signals.append(("거래량급증 추세숏",
        big_vol & bearish_candle & (df["close"] < df["ma50"]) & below200, "short"))

    # 15. 장대양봉 추세진입
    big_body = df["body"] > df["atr14"] * 2
    signals.append(("장대양봉 추세진입",
        big_body & (df["close"] > df["open"]) & (df["close"] > df["ma50"]) & above200, "long"))

    # 16. MA25/50 골든크로스
    ma25_cross_up = (df["ma25"] > df["ma50"]) & (df["ma25"].shift(1) <= df["ma50"].shift(1))
    signals.append(("MA25/50 크로스롱", ma25_cross_up & above200, "long"))

    # 17. MA25/50 데드크로스
    ma25_cross_down = (df["ma25"] < df["ma50"]) & (df["ma25"].shift(1) >= df["ma50"].shift(1))
    signals.append(("MA25/50 크로스숏", ma25_cross_down & below200, "short"))

    # 18. 청산캐스케이드 롱 (아래꼬리 반전)
    signals.append(("청산캐스케이드 롱",
        (df["lower_wick_r"] >= 0.6) & (df["vol_ratio"] >= 2.0) &
        (df["close"] > (df["high"] + df["low"]) / 2) & (atr_ratio >= 1.5), "long"))

    return signals


# ═══════════════════════════════════════════════
# REGIME + SIMULATION
# ═══════════════════════════════════════════════

COINS = [
    ("BTC", "BTC/USDT:USDT"),
    ("ETH", "ETH/USDT:USDT"),
    ("SOL", "SOL/USDT:USDT"),
    ("XRP", "XRP/USDT:USDT"),
    ("DOGE", "DOGE/USDT:USDT"),
    ("PEPE", "1000PEPE/USDT:USDT"),
]

TP_SL_CONFIGS = [
    ("TP2/SL1/24h", 2.0, 1.0, 24),
    ("TP3/SL1.5/48h", 3.0, 1.5, 48),
    ("TP5/SL2/48h", 5.0, 2.0, 48),
]

def regime_ma200(df: pd.DataFrame) -> pd.Series:
    return df["close"] > df["ma200"]


def simulate_bh(df: pd.DataFrame) -> float:
    return (df["close"].iloc[-1] / df["open"].iloc[0] - 1) * 100


def simulate_regime_strat(df, is_bull, strat_mask, direction, tp, sl, hold) -> dict:
    """Run strategy only during bear regime, B&H during bull."""
    bar_ret = df["close"].pct_change().fillna(0)
    bull_mask = is_bull.fillna(False)
    bull_ret = (bar_ret * bull_mask.astype(float)).sum() * 100

    bear_mask = ~bull_mask
    bear_strat_mask = strat_mask & bear_mask
    res = run_bt(df, bear_strat_mask, direction, "strat", tp, sl, hold)

    return {
        "bull_ret": round(bull_ret, 2),
        "strat_ret": round(res.total, 2),
        "strat_n": res.n,
        "strat_wr": round(res.wr, 3),
        "strat_pf": round(res.pf, 2) if res.pf < 1000 else 999,
        "total": round(bull_ret + res.total, 2),
    }


# ═══════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════

def main():
    print("=" * 80)
    print("  전략 전수 탐색: 18전략 × 3 TP/SL × 6코인 × regime(price>ma200)")
    print("=" * 80)

    t0 = time.time()
    all_results = []

    for coin_name, symbol in COINS:
        print(f"\n{'═'*80}")
        print(f"  {coin_name}")
        print(f"{'═'*80}")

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

        bh_is = simulate_bh(df_is)
        bh_oos = simulate_bh(df_oos)

        is_bull_is = regime_ma200(df_is)
        is_bull_oos = regime_ma200(df_oos)

        strategies_is = get_all_strategies(df_is)
        strategies_oos = get_all_strategies(df_oos)

        print(f"  IS:  {df_is['timestamp'].iloc[0].strftime('%Y-%m-%d')} ~ "
              f"{df_is['timestamp'].iloc[-1].strftime('%Y-%m-%d')} ({len(df_is)} bars) B&H={bh_is:+.1f}%")
        print(f"  OOS: {df_oos['timestamp'].iloc[0].strftime('%Y-%m-%d')} ~ "
              f"{df_oos['timestamp'].iloc[-1].strftime('%Y-%m-%d')} ({len(df_oos)} bars) B&H={bh_oos:+.1f}%")
        print(f"  전략 {len(strategies_is)}개 × TP/SL {len(TP_SL_CONFIGS)}개 = {len(strategies_is)*len(TP_SL_CONFIGS)}개 조합")

        coin_results = []

        for (s_name, s_mask_is, s_dir), (_, s_mask_oos, _) in zip(strategies_is, strategies_oos):
            for cfg_label, tp, sl, hold in TP_SL_CONFIGS:
                # Pure strategy (no regime)
                pure_is = run_bt(df_is, s_mask_is, s_dir, s_name, tp, sl, hold)
                pure_oos = run_bt(df_oos, s_mask_oos, s_dir, s_name, tp, sl, hold)

                # Regime-switched
                rs_is = simulate_regime_strat(df_is, is_bull_is, s_mask_is, s_dir, tp, sl, hold)
                rs_oos = simulate_regime_strat(df_oos, is_bull_oos, s_mask_oos, s_dir, tp, sl, hold)

                alpha_vs_bh = rs_oos["total"] - bh_oos
                alpha_vs_pure = rs_oos["total"] - pure_oos.total
                beats_both = alpha_vs_bh > 0 and alpha_vs_pure > 0

                r = {
                    "coin": coin_name, "strategy": s_name, "direction": s_dir,
                    "config": cfg_label, "tp": tp, "sl": sl,
                    "pure_is": round(pure_is.total, 2), "pure_is_n": pure_is.n,
                    "pure_is_pf": round(pure_is.pf, 2) if pure_is.pf < 1000 else 999,
                    "pure_oos": round(pure_oos.total, 2), "pure_oos_n": pure_oos.n,
                    "pure_oos_pf": round(pure_oos.pf, 2) if pure_oos.pf < 1000 else 999,
                    "bh_oos": round(bh_oos, 2),
                    "rs_is": rs_is, "rs_oos": rs_oos,
                    "alpha_vs_bh": round(alpha_vs_bh, 2),
                    "alpha_vs_pure": round(alpha_vs_pure, 2),
                    "beats_both": beats_both,
                }
                coin_results.append(r)

        # Print top 10 for this coin
        ranked = sorted(coin_results, key=lambda x: -x["rs_oos"]["total"])
        print(f"\n  {'순위':>3s} {'전략':<20s} {'세팅':<14s} {'방향':>3s} │ {'순수OOS':>8s} {'레짐OOS':>8s} │ {'αvsB&H':>8s} {'αvs순수':>8s} │ {'판정':>4s}")
        print(f"  {'─'*3} {'─'*20} {'─'*14} {'─'*3} │ {'─'*8} {'─'*8} │ {'─'*8} {'─'*8} │ {'─'*4}")
        for rank, r in enumerate(ranked[:15], 1):
            tag = "✅" if r["beats_both"] else "❌"
            print(f"  {rank:>3d} {r['strategy']:<20s} {r['config']:<14s} {r['direction']:>4s} │ "
                  f"{r['pure_oos']:>+7.1f}% {r['rs_oos']['total']:>+7.1f}% │ "
                  f"{r['alpha_vs_bh']:>+7.1f}% {r['alpha_vs_pure']:>+7.1f}% │ {tag}")

        all_results.extend(coin_results)

    elapsed = time.time() - t0
    print(f"\n\n{'═'*80}")
    print(f"  실험 완료: {elapsed:.0f}초 | 총 {len(all_results)}개 조합")
    print(f"{'═'*80}")

    # ═══ GLOBAL RANKING ═══
    # Only combos that beat both B&H and pure strategy
    winners = [r for r in all_results if r["beats_both"] and r["rs_oos"]["strat_n"] >= 2]
    winners.sort(key=lambda x: -x["rs_oos"]["total"])

    print(f"\n{'═'*80}")
    print(f"  글로벌 Top 20: B&H + 순수전략 모두 초과한 조합")
    print(f"{'═'*80}")
    print(f"  {'코인':<5s} {'전략':<20s} {'세팅':<14s} {'방향':>3s} │ {'B&H':>7s} {'순수':>7s} {'레짐':>7s} │ {'α':>7s} {'N':>3s} {'WR':>4s} {'PF':>5s}")
    print(f"  {'─'*5} {'─'*20} {'─'*14} {'─'*3} │ {'─'*7} {'─'*7} {'─'*7} │ {'─'*7} {'─'*3} {'─'*4} {'─'*5}")

    for r in winners[:20]:
        rs = r["rs_oos"]
        pf = f"{rs['strat_pf']:.1f}" if rs['strat_pf'] < 100 else "∞"
        print(f"  {r['coin']:<5s} {r['strategy']:<20s} {r['config']:<14s} {r['direction']:>4s} │ "
              f"{r['bh_oos']:>+6.1f}% {r['pure_oos']:>+6.1f}% {rs['total']:>+6.1f}% │ "
              f"{r['alpha_vs_bh']:>+6.1f}% {rs['strat_n']:>3d} {rs['strat_wr']:>3.0%} {pf:>5s}")

    # ═══ BEST PER COIN ═══
    print(f"\n{'═'*80}")
    print(f"  코인별 최적 전략 (OOS 레짐전환 수익 기준)")
    print(f"{'═'*80}")

    best_per_coin = {}
    for coin_name, _ in COINS:
        coin_w = [r for r in winners if r["coin"] == coin_name]
        if coin_w:
            best = coin_w[0]  # already sorted by rs_oos total
            best_per_coin[coin_name] = best
            rs = best["rs_oos"]
            print(f"\n  {coin_name}:")
            print(f"    전략: {best['strategy']} ({best['config']}) [{best['direction']}]")
            print(f"    OOS: 레짐전환 {rs['total']:+.1f}% | B&H {best['bh_oos']:+.1f}% | 순수전략 {best['pure_oos']:+.1f}%")
            print(f"    α: vs B&H {best['alpha_vs_bh']:+.1f}%p | vs 순수 {best['alpha_vs_pure']:+.1f}%p")
            print(f"    구성: Bull B&H {rs['bull_ret']:+.1f}% + Bear 전략 {rs['strat_ret']:+.1f}% (N={rs['strat_n']}, WR={rs['strat_wr']:.0%})")

    # ═══ STRATEGY HEATMAP ═══
    print(f"\n{'═'*80}")
    print(f"  전략별 성공률 (6코인 중 beats both 비율)")
    print(f"{'═'*80}")

    strat_names = sorted(set(r["strategy"] for r in all_results))
    strat_stats = []
    for s in strat_names:
        for cfg_label, _, _, _ in TP_SL_CONFIGS:
            subset = [r for r in all_results if r["strategy"] == s and r["config"] == cfg_label]
            n_wins = sum(1 for r in subset if r["beats_both"] and r["rs_oos"]["strat_n"] >= 2)
            avg_alpha = np.mean([r["alpha_vs_bh"] for r in subset]) if subset else 0
            avg_oos = np.mean([r["rs_oos"]["total"] for r in subset]) if subset else 0
            strat_stats.append((s, cfg_label, n_wins, len(subset), avg_alpha, avg_oos))

    strat_stats.sort(key=lambda x: (-x[2], -x[4]))
    print(f"\n  {'전략':<20s} {'세팅':<14s} {'성공':>4s} {'평균α':>8s} {'평균OOS':>8s}")
    print(f"  {'─'*20} {'─'*14} {'─'*4} {'─'*8} {'─'*8}")
    for s, c, w, tot, avg_a, avg_o in strat_stats:
        if tot == 0:
            continue
        print(f"  {s:<20s} {c:<14s} {w}/{tot}  {avg_a:>+7.1f}% {avg_o:>+7.1f}%")

    # ═══ SAVE ═══
    out_dir = PROJECT_ROOT / "data"
    out_dir.mkdir(exist_ok=True)

    json_path = out_dir / "strategy_search_results.json"
    json_path.write_text(json.dumps(all_results, ensure_ascii=False, indent=2, default=str))
    print(f"\n  ✅ Results: {json_path}")

    report = generate_report(all_results, winners, best_per_coin, strat_stats)
    md_path = out_dir / "strategy_search_report.md"
    md_path.write_text(report, encoding="utf-8")
    print(f"  ✅ Report: {md_path}")

    return 0


def generate_report(all_results, winners, best_per_coin, strat_stats) -> str:
    lines = []
    w = lines.append

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    coins = sorted(set(r["coin"] for r in all_results))

    w("# 전략 전수 탐색 보고서")
    w("")
    w(f"> 생성일: {now}")
    w(f"> 코인: {', '.join(coins)}")
    w(f"> 전략: 18개 (기존 10 + 신규 8)")
    w(f"> TP/SL: 3세팅 | 타임프레임: 4h | 비용: {COST_BPS}bps RT")
    w(f"> 레짐: price>ma200 | Walk-Forward IS60/OOS40")
    w(f"> 총 조합: {len(all_results)}개")
    w("")

    # Best per coin
    w("## 코인별 최적 전략")
    w("")
    w("| 코인 | 전략 | 세팅 | 방향 | B&H | 순수전략 | 레짐전환 | α vs B&H |")
    w("|------|------|------|------|-----|---------|---------|----------|")
    for coin in coins:
        if coin in best_per_coin:
            b = best_per_coin[coin]
            rs = b["rs_oos"]
            w(f"| {coin} | {b['strategy']} | {b['config']} | {b['direction']} | "
              f"{b['bh_oos']:+.1f}% | {b['pure_oos']:+.1f}% | {rs['total']:+.1f}% | {b['alpha_vs_bh']:+.1f}%p |")
    w("")

    # Global top 20
    w("## 글로벌 Top 20")
    w("")
    w("| # | 코인 | 전략 | 세팅 | 방향 | 레짐OOS | α vs B&H | Bear N | Bear WR | Bear PF |")
    w("|---|------|------|------|------|---------|----------|--------|---------|---------|")
    for i, r in enumerate(winners[:20], 1):
        rs = r["rs_oos"]
        pf = f"{rs['strat_pf']:.1f}" if rs['strat_pf'] < 100 else "∞"
        w(f"| {i} | {r['coin']} | {r['strategy']} | {r['config']} | {r['direction']} | "
          f"{rs['total']:+.1f}% | {r['alpha_vs_bh']:+.1f}%p | {rs['strat_n']} | {rs['strat_wr']:.0%} | {pf} |")
    w("")

    # Strategy heatmap
    w("## 전략별 성공률 (6코인 중 beats both)")
    w("")
    w("| 전략 | 세팅 | 성공 | 평균 α | 평균 OOS |")
    w("|------|------|------|--------|---------|")
    for s, c, wins, tot, avg_a, avg_o in strat_stats:
        if tot == 0:
            continue
        w(f"| {s} | {c} | {wins}/{tot} | {avg_a:+.1f}%p | {avg_o:+.1f}% |")
    w("")

    w("---")
    w(f"*{now} | 4h | {COST_BPS}bps RT | price>ma200 regime | WF IS60/OOS40*")

    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
