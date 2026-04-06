#!/usr/bin/env python3
"""Backtest Pine Script patterns on historical BTC/USDT 1h data.

Patterns tested:
  1. pullback_50  — 50선 눌림 (MA50 pullback entry)
  2. volume_spike — 거래량 급증 (2x 20-bar avg)
  3. pattern_nieun — 니은자(ㄴ) 패턴
  4. pattern_gun  — 권총 패턴 (V-shape reversal)
  5. trend_change — 골든/데드크로스

Each signal → simulated long/short entry at next bar open.
Exit: TP or SL hit first, or max hold period (48h).

Usage:
  python scripts/backtest_patterns.py
  python scripts/backtest_patterns.py --days 365
  python scripts/backtest_patterns.py --tp-pct 3.0 --sl-pct 1.5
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


def fetch_ohlcv(symbol: str = "BTC/USDT", timeframe: str = "1h", days: int = 365) -> pd.DataFrame:
    """Fetch OHLCV data from Binance via CCXT."""
    import ccxt

    exchange = ccxt.binance({"options": {"defaultType": "swap"}})
    since_ms = exchange.parse8601(
        (datetime.now(timezone.utc).replace(hour=0, minute=0, second=0) -
         pd.Timedelta(days=days)).isoformat()
    )

    all_data = []
    limit = 1000
    cursor = since_ms

    print(f"📡 {symbol} {timeframe} 데이터 수집 중 ({days}일)...", flush=True)
    while True:
        try:
            batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=limit)
        except Exception as e:
            print(f"  ⚠️ fetch error: {e}, retrying...")
            time.sleep(2)
            continue

        if not batch:
            break
        all_data.extend(batch)
        cursor = batch[-1][0] + 1
        if len(batch) < limit:
            break
        time.sleep(0.2)  # rate limit

    df = pd.DataFrame(all_data, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
    df = df.drop_duplicates(subset="timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f"  ✅ {len(df)} candles ({df['timestamp'].iloc[0].date()} ~ {df['timestamp'].iloc[-1].date()})")
    return df


# ─── Indicator Calculations ───


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Add MA, RSI, volume avg etc."""
    df = df.copy()
    df["ma50"] = df["close"].rolling(50).mean()
    df["ma200"] = df["close"].rolling(200).mean()
    df["vol_avg20"] = df["volume"].rolling(20).mean()

    # RSI(14)
    delta = df["close"].diff()
    gain = delta.where(delta > 0, 0.0).rolling(14).mean()
    loss = (-delta.where(delta < 0, 0.0)).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))

    return df


# ─── Pattern Detection ───


def detect_pullback_50(df: pd.DataFrame) -> pd.Series:
    """50선 눌림: price was above MA50, dipped to MA50, bounced back."""
    above_ma50_2ago = df["close"].shift(2) > df["ma50"].shift(2)
    touch_ma50 = (df["low"].shift(1) <= df["ma50"].shift(1) * 1.005) & \
                 (df["low"].shift(1) >= df["ma50"].shift(1) * 0.995)
    bounce_up = (df["close"] > df["open"]) & (df["close"] > df["ma50"])
    return above_ma50_2ago & touch_ma50 & bounce_up


def detect_volume_spike(df: pd.DataFrame, mult: float = 2.0) -> pd.Series:
    """거래량 급증: volume > mult * 20-bar avg."""
    return df["volume"] > df["vol_avg20"] * mult


def detect_nieun_pattern(
    df: pd.DataFrame,
    drop_pct: float = 5.0,
    flat_bars: int = 10,
    flat_range_pct: float = 2.0,
) -> pd.Series:
    """니은자(ㄴ) 패턴: drop → sideways → breakout."""
    lookback_drop = 20
    highest_20 = df["high"].rolling(lookback_drop).max()
    drop_from_high = (highest_20 - df["low"]) / highest_20 * 100
    had_drop = drop_from_high.shift(flat_bars) > drop_pct

    flat_high = df["high"].rolling(flat_bars).max()
    flat_low = df["low"].rolling(flat_bars).min()
    flat_range = (flat_high - flat_low) / flat_low * 100
    is_flat = flat_range.shift(1) < flat_range_pct

    breakout_up = (df["close"] > flat_high.shift(1)) & (df["close"] > df["open"])

    return had_drop & is_flat & breakout_up


def detect_gun_pattern(
    df: pd.DataFrame,
    drop_pct: float = 8.0,
    bounce_pct: float = 4.0,
) -> pd.Series:
    """권총 패턴: sharp 3-bar drop then strong bounce."""
    drop_3bar = (df["high"].shift(3) - df["low"].shift(1)) / df["high"].shift(3) * 100
    bounce_now = (df["close"] - df["low"].shift(1)) / df["low"].shift(1) * 100
    bullish = df["close"] > df["open"]
    return (drop_3bar > drop_pct) & (bounce_now > bounce_pct) & bullish


def detect_golden_cross(df: pd.DataFrame) -> pd.Series:
    """골든크로스: MA50 crosses above MA200."""
    prev_below = df["ma50"].shift(1) <= df["ma200"].shift(1)
    curr_above = df["ma50"] > df["ma200"]
    return prev_below & curr_above


def detect_death_cross(df: pd.DataFrame) -> pd.Series:
    """데드크로스: MA50 crosses below MA200."""
    prev_above = df["ma50"].shift(1) >= df["ma200"].shift(1)
    curr_below = df["ma50"] < df["ma200"]
    return prev_above & curr_below


# ─── Trade Simulation ───


@dataclass
class Trade:
    pattern: str
    direction: str  # "long" or "short"
    entry_time: datetime
    entry_price: float
    exit_time: datetime | None = None
    exit_price: float = 0.0
    exit_reason: str = ""  # "tp", "sl", "timeout"
    pnl_pct: float = 0.0
    bars_held: int = 0


@dataclass
class BacktestResult:
    pattern: str
    trades: list[Trade] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.trades)

    @property
    def wins(self) -> int:
        return sum(1 for t in self.trades if t.pnl_pct > 0)

    @property
    def losses(self) -> int:
        return sum(1 for t in self.trades if t.pnl_pct <= 0)

    @property
    def win_rate(self) -> float:
        return self.wins / self.total if self.total else 0

    @property
    def avg_pnl(self) -> float:
        return np.mean([t.pnl_pct for t in self.trades]) if self.trades else 0

    @property
    def total_pnl(self) -> float:
        return sum(t.pnl_pct for t in self.trades)

    @property
    def avg_win(self) -> float:
        wins = [t.pnl_pct for t in self.trades if t.pnl_pct > 0]
        return np.mean(wins) if wins else 0

    @property
    def avg_loss(self) -> float:
        losses = [t.pnl_pct for t in self.trades if t.pnl_pct <= 0]
        return np.mean(losses) if losses else 0

    @property
    def profit_factor(self) -> float:
        gross_profit = sum(t.pnl_pct for t in self.trades if t.pnl_pct > 0)
        gross_loss = abs(sum(t.pnl_pct for t in self.trades if t.pnl_pct <= 0))
        return gross_profit / gross_loss if gross_loss > 0 else float("inf")

    @property
    def max_drawdown(self) -> float:
        if not self.trades:
            return 0
        equity = np.cumsum([t.pnl_pct for t in self.trades])
        peak = np.maximum.accumulate(equity)
        dd = equity - peak
        return float(np.min(dd))

    @property
    def avg_bars_held(self) -> float:
        return np.mean([t.bars_held for t in self.trades]) if self.trades else 0

    @property
    def tp_exits(self) -> int:
        return sum(1 for t in self.trades if t.exit_reason == "tp")

    @property
    def sl_exits(self) -> int:
        return sum(1 for t in self.trades if t.exit_reason == "sl")

    @property
    def timeout_exits(self) -> int:
        return sum(1 for t in self.trades if t.exit_reason == "timeout")


def simulate_trade(
    df: pd.DataFrame,
    idx: int,
    direction: str,
    tp_pct: float,
    sl_pct: float,
    max_hold: int,
) -> Trade | None:
    """Simulate a single trade from bar idx+1 (next bar open entry)."""
    if idx + 1 >= len(df):
        return None

    entry_idx = idx + 1
    entry_price = df.iloc[entry_idx]["open"]
    entry_time = df.iloc[entry_idx]["timestamp"]

    if direction == "long":
        tp_price = entry_price * (1 + tp_pct / 100)
        sl_price = entry_price * (1 - sl_pct / 100)
    else:
        tp_price = entry_price * (1 - tp_pct / 100)
        sl_price = entry_price * (1 + sl_pct / 100)

    for j in range(entry_idx + 1, min(entry_idx + max_hold + 1, len(df))):
        high = df.iloc[j]["high"]
        low = df.iloc[j]["low"]
        bars_held = j - entry_idx

        if direction == "long":
            if high >= tp_price:
                return Trade(
                    pattern="", direction=direction,
                    entry_time=entry_time, entry_price=entry_price,
                    exit_time=df.iloc[j]["timestamp"], exit_price=tp_price,
                    exit_reason="tp", pnl_pct=tp_pct, bars_held=bars_held,
                )
            if low <= sl_price:
                return Trade(
                    pattern="", direction=direction,
                    entry_time=entry_time, entry_price=entry_price,
                    exit_time=df.iloc[j]["timestamp"], exit_price=sl_price,
                    exit_reason="sl", pnl_pct=-sl_pct, bars_held=bars_held,
                )
        else:
            if low <= tp_price:
                return Trade(
                    pattern="", direction=direction,
                    entry_time=entry_time, entry_price=entry_price,
                    exit_time=df.iloc[j]["timestamp"], exit_price=tp_price,
                    exit_reason="tp", pnl_pct=tp_pct, bars_held=bars_held,
                )
            if high >= sl_price:
                return Trade(
                    pattern="", direction=direction,
                    entry_time=entry_time, entry_price=entry_price,
                    exit_time=df.iloc[j]["timestamp"], exit_price=sl_price,
                    exit_reason="sl", pnl_pct=-sl_pct, bars_held=bars_held,
                )

    # Timeout: exit at last bar close
    last_idx = min(entry_idx + max_hold, len(df) - 1)
    exit_price = df.iloc[last_idx]["close"]
    if direction == "long":
        pnl = (exit_price - entry_price) / entry_price * 100
    else:
        pnl = (entry_price - exit_price) / entry_price * 100

    return Trade(
        pattern="", direction=direction,
        entry_time=entry_time, entry_price=entry_price,
        exit_time=df.iloc[last_idx]["timestamp"], exit_price=exit_price,
        exit_reason="timeout", pnl_pct=round(pnl, 4), bars_held=last_idx - entry_idx,
    )


# ─── Forward Return Analysis ───


def forward_returns(df: pd.DataFrame, signal_mask: pd.Series, direction: str = "long") -> dict:
    """Calculate forward returns at various horizons for signals."""
    horizons = {"1h": 1, "4h": 4, "12h": 12, "24h": 24, "48h": 48}
    results = {}

    signal_indices = df.index[signal_mask.fillna(False)]

    for label, bars in horizons.items():
        returns = []
        for idx in signal_indices:
            future_idx = idx + bars
            if future_idx >= len(df):
                continue
            entry = df.iloc[idx + 1]["open"] if idx + 1 < len(df) else df.iloc[idx]["close"]
            exit_ = df.iloc[future_idx]["close"]
            if direction == "long":
                ret = (exit_ - entry) / entry * 100
            else:
                ret = (entry - exit_) / entry * 100
            returns.append(ret)

        if returns:
            results[label] = {
                "mean": round(np.mean(returns), 3),
                "median": round(np.median(returns), 3),
                "win_rate": round(sum(1 for r in returns if r > 0) / len(returns) * 100, 1),
                "count": len(returns),
            }
    return results


# ─── Main ───


def print_result(res: BacktestResult, fwd: dict | None = None) -> None:
    """Print formatted backtest result."""
    print(f"\n{'='*60}")
    print(f"  📊 {res.pattern}")
    print(f"{'='*60}")

    if res.total == 0:
        print("  신호 없음")
        return

    print(f"  총 거래: {res.total}회")
    print(f"  승률: {res.win_rate:.1%} ({res.wins}W / {res.losses}L)")
    print(f"  평균 수익: {res.avg_pnl:+.2f}%")
    print(f"  총 수익: {res.total_pnl:+.2f}%")
    print(f"  평균 이익: {res.avg_win:+.2f}%  |  평균 손실: {res.avg_loss:+.2f}%")
    print(f"  Profit Factor: {res.profit_factor:.2f}")
    print(f"  Max Drawdown: {res.max_drawdown:+.2f}%")
    print(f"  평균 보유: {res.avg_bars_held:.1f}bars ({res.avg_bars_held:.1f}h)")
    print(f"  종료: TP={res.tp_exits} | SL={res.sl_exits} | Timeout={res.timeout_exits}")

    if fwd:
        print(f"\n  ── 포워드 수익률 분석 ──")
        for horizon, stats in fwd.items():
            print(f"  {horizon:>4s}: 평균 {stats['mean']:+.3f}%  "
                  f"중앙값 {stats['median']:+.3f}%  "
                  f"승률 {stats['win_rate']:.1f}%  "
                  f"(n={stats['count']})")


def main() -> int:
    parser = argparse.ArgumentParser(description="Pattern Backtest")
    parser.add_argument("--days", type=int, default=365, help="데이터 기간 (일)")
    parser.add_argument("--tp-pct", type=float, default=2.0, help="TP %% (기본 2.0)")
    parser.add_argument("--sl-pct", type=float, default=1.0, help="SL %% (기본 1.0)")
    parser.add_argument("--max-hold", type=int, default=48, help="최대 보유 bars (기본 48)")
    parser.add_argument("--symbol", default="BTC/USDT:USDT", help="심볼")
    args = parser.parse_args()

    # Fetch data
    df = fetch_ohlcv(args.symbol, "1h", args.days)
    df = add_indicators(df)

    # Drop NaN rows from indicators
    valid_start = df["ma200"].first_valid_index() or 0
    df_bt = df.iloc[valid_start:].reset_index(drop=True)
    print(f"\n📐 백테스트 구간: {df_bt['timestamp'].iloc[0].date()} ~ {df_bt['timestamp'].iloc[-1].date()}")
    print(f"   총 {len(df_bt)} candles  |  TP={args.tp_pct}%  SL={args.sl_pct}%  MaxHold={args.max_hold}h")

    # Detect patterns
    patterns = {
        "pullback_50 (50선 눌림)": {
            "mask": detect_pullback_50(df_bt),
            "direction": "long",
        },
        "volume_spike (거래량 급증)": {
            "mask": detect_volume_spike(df_bt),
            "direction": "long",  # direction from candle color
        },
        "pattern_nieun (니은자 ㄴ)": {
            "mask": detect_nieun_pattern(df_bt),
            "direction": "long",
        },
        "pattern_gun (권총)": {
            "mask": detect_gun_pattern(df_bt),
            "direction": "long",
        },
        "golden_cross (골든크로스)": {
            "mask": detect_golden_cross(df_bt),
            "direction": "long",
        },
        "death_cross (데드크로스)": {
            "mask": detect_death_cross(df_bt),
            "direction": "short",
        },
    }

    # Volume spike: use candle direction
    vol_mask = patterns["volume_spike (거래량 급증)"]["mask"]
    bullish = df_bt["close"] > df_bt["open"]
    patterns["volume_spike_long (거래량+양봉)"] = {
        "mask": vol_mask & bullish,
        "direction": "long",
    }
    patterns["volume_spike_short (거래량+음봉)"] = {
        "mask": vol_mask & ~bullish,
        "direction": "short",
    }

    # Also test combined signals
    pullback = detect_pullback_50(df_bt)
    vol = detect_volume_spike(df_bt)
    patterns["combo: 50눌림 + 거래량"] = {
        "mask": pullback & vol,
        "direction": "long",
    }

    all_results: list[tuple[BacktestResult, dict]] = []

    for name, cfg in patterns.items():
        mask = cfg["mask"].fillna(False)
        direction = cfg["direction"]
        signal_count = mask.sum()

        result = BacktestResult(pattern=name)

        # Minimum cooldown: don't re-enter within 6 bars of last entry
        cooldown = 6
        last_entry = -cooldown - 1

        for idx in df_bt.index[mask]:
            if idx - last_entry < cooldown:
                continue
            trade = simulate_trade(df_bt, idx, direction, args.tp_pct, args.sl_pct, args.max_hold)
            if trade:
                trade.pattern = name
                result.trades.append(trade)
                last_entry = idx

        fwd = forward_returns(df_bt, mask, direction)
        all_results.append((result, fwd))
        print_result(result, fwd)

    # Summary table
    print(f"\n\n{'='*80}")
    print(f"  📋 패턴별 요약 (TP={args.tp_pct}% / SL={args.sl_pct}% / MaxHold={args.max_hold}h)")
    print(f"{'='*80}")
    print(f"  {'패턴':<30s} {'거래':>5s} {'승률':>7s} {'평균PnL':>8s} {'총PnL':>8s} {'PF':>6s} {'MDD':>7s}")
    print(f"  {'-'*30} {'-'*5} {'-'*7} {'-'*8} {'-'*8} {'-'*6} {'-'*7}")

    for res, _ in sorted(all_results, key=lambda x: -x[0].total_pnl):
        if res.total == 0:
            continue
        pf = f"{res.profit_factor:.2f}" if res.profit_factor < 100 else "∞"
        print(
            f"  {res.pattern:<30s} {res.total:>5d} {res.win_rate:>6.1%} "
            f"{res.avg_pnl:>+7.2f}% {res.total_pnl:>+7.1f}% {pf:>6s} {res.max_drawdown:>+6.1f}%"
        )

    # Best patterns
    profitable = [(r, f) for r, f in all_results if r.total >= 5 and r.profit_factor > 1.0]
    if profitable:
        best = max(profitable, key=lambda x: x[0].profit_factor)
        print(f"\n  🏆 최고 Profit Factor: {best[0].pattern} (PF={best[0].profit_factor:.2f}, 승률={best[0].win_rate:.1%})")

    return 0


if __name__ == "__main__":
    sys.exit(main())
