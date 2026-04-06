#!/usr/bin/env python3
"""CloneTrading autotrade — cron-driven automated pipeline.

Usage:
  python scripts/autotrade.py --market us              # Full pipeline: ingest → compile → signal → trade
  python scripts/autotrade.py --market us --dry-run     # Full pipeline without real orders
  python scripts/autotrade.py --market us --signal-only  # Signal only, no trade
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def main() -> int:
    import yaml

    from ct.notify.telegram import TelegramNotifier

    parser = argparse.ArgumentParser(description="CloneTrading autotrade")
    parser.add_argument("--market", "-m", default="us", help="Market (us, kr, crypto)")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without real orders")
    parser.add_argument("--signal-only", action="store_true", help="Signal only, skip trade")
    parser.add_argument("--skip-ingest", action="store_true", help="Skip ingest + compile")
    args = parser.parse_args()

    config_dir = PROJECT_ROOT / "config"
    wiki_dir = PROJECT_ROOT / "wiki"
    notifier = TelegramNotifier()

    def load_yaml(name: str) -> dict:
        with open(config_dir / name) as f:
            return yaml.safe_load(f) or {}

    # Step 1: Ingest
    if not args.skip_ingest:
        log("=== Step 1: Ingest ===")
        from ct.ingest.registry import get_scraper
        sources_config = load_yaml("sources.yaml")
        sources = sources_config.get("sources") or []
        total_new = 0
        for src in sources:
            src_markets = src.get("market", [])
            if src_markets and args.market not in src_markets:
                continue
            try:
                scraper = get_scraper(src, wiki_dir=wiki_dir)
                saved = scraper.run()
                total_new += len(saved)
                if saved:
                    log(f"  {src['id']}: {len(saved)}개 새 콘텐츠")
            except Exception as e:
                log(f"  {src['id']}: 오류 — {e}")
        log(f"  총 {total_new}개 수집")

        # Step 2: Compile
        if total_new > 0:
            log("=== Step 2: Compile ===")
            from ct.knowledge.compiler import WikiCompiler
            llm_config = load_yaml("llm.yaml")
            compiler = WikiCompiler(wiki_dir=wiki_dir, llm_config=llm_config)
            uncompiled = compiler.find_uncompiled()
            new_rules, merged = 0, 0
            for path in uncompiled:
                result = compiler.compile_one(path)
                new_rules += result.new_count
                merged += result.merged_count
            compiler.rebuild_index()
            log(f"  새 규칙 {new_rules}개, 병합 {merged}개")

    # Step 3: Signal
    log("=== Step 3: Signal ===")
    from ct.signals.market_state import MarketStateProvider
    from ct.signals.rule_matcher import RuleMatcher

    llm_config = load_yaml("llm.yaml")
    market_config = load_yaml("markets.yaml")
    mkt_cfg = market_config.get("markets", {}).get(args.market, {})

    state_provider = MarketStateProvider(args.market, mkt_cfg, wiki_dir=wiki_dir, llm_config=llm_config)
    state = state_provider.snapshot()

    if args.market == "crypto":
        regime = state.get("regime")
        if regime:
            log(f"  Regime: {regime['trend']} (confidence={regime['confidence']:.2f}, {regime['indicator']})")
        log(f"  BTC: ${state.get('price', 'N/A'):,.0f}  RSI: {state.get('rsi_14', 'N/A')}")
    else:
        log(f"  시장 상태: VIX={state.get('VIX', 'N/A')}")

    matcher = RuleMatcher(wiki_dir=wiki_dir, llm_config=llm_config)
    matches = matcher.match(state, market=args.market)

    if not matches and args.market != "crypto":
        log("  발동된 규칙 없음. 종료.")
        return 0

    log(f"  {len(matches)}개 규칙 발동")

    from datetime import date

    # Crypto futures path
    if args.market == "crypto":
        from ct.signals.aggregator import FuturesSignalAggregator
        from ct.signals.direction_extractor import DirectionBias

        safety_cfg = mkt_cfg.get("safety", {})
        futures_agg = FuturesSignalAggregator(safety_config=safety_cfg)

        streamer_bias = None
        bias_data = state.get("streamer_bias")
        if bias_data:
            streamer_bias = DirectionBias(
                direction=bias_data["direction"],
                confidence=bias_data["confidence"],
                key_levels=bias_data.get("key_levels", {}),
                entry_zone=bias_data.get("entry_zone", ""),
                stop_loss=bias_data.get("stop_loss", ""),
                take_profit=bias_data.get("take_profit", ""),
                reasoning=bias_data.get("reasoning", ""),
                source_date=bias_data.get("source_date", ""),
            )

        futures_signal = futures_agg.aggregate(matches, streamer_bias, regime=regime)

        if not futures_signal or futures_signal.direction == "flat":
            log("  선물 신호: FLAT (관망). 종료.")
            return 0

        log(f"  선물 신호: {futures_signal.direction} {futures_signal.leverage}x "
            f"TP={futures_signal.tp:,.0f} SL={futures_signal.sl:,.0f}")

        # Save signal
        import frontmatter as fm
        signal_path = wiki_dir / "signals" / f"{date.today().isoformat()}-crypto.md"
        signal_path.parent.mkdir(parents=True, exist_ok=True)
        symbol = mkt_cfg.get("symbols", ["BTC/USDT:USDT"])[0]
        meta = {
            "date": date.today().isoformat(),
            "market": "crypto",
            "triggered_rules": [m.rule_slug for m in matches],
            "futures_signal": {
                "direction": futures_signal.direction,
                "size": futures_signal.size,
                "entry": futures_signal.entry,
                "tp": futures_signal.tp,
                "sl": futures_signal.sl,
                "leverage": futures_signal.leverage,
                "confidence": futures_signal.confidence,
                "symbol": symbol,
            },
        }
        body = f"## {futures_signal.direction.upper()} {futures_signal.leverage}x\n"
        post = fm.Post(body, **meta)
        signal_path.write_text(fm.dumps(post), encoding="utf-8")
        log(f"  신호 저장: {signal_path.name}")

        if notifier.enabled:
            notifier.notify_signal(signal_path)

        if args.signal_only:
            log("  --signal-only: 매매 건너뜀")
            return 0

        # Step 4: Trade (futures)
        log("=== Step 4: Futures Trade ===")
        from ct.broker.executor import FuturesTradeExecutor
        from ct.broker.safety import FuturesTradeSafety

        broker_type = mkt_cfg.get("broker", "paper")
        if broker_type == "paper" and safety_cfg.get("paper_mode", True):
            from ct.broker.paper import PaperBroker
            state_path = PROJECT_ROOT / ".state" / "paper_crypto.json"
            broker = PaperBroker(state_path, initial_cash=10000)
        elif broker_type in ("ccxt_futures", "paper"):
            from ct.broker.ccxt_broker import CCXTFuturesBroker
            broker = CCXTFuturesBroker(mkt_cfg)
        else:
            log(f"  Unknown broker: {broker_type}")
            return 1

        safety = FuturesTradeSafety(safety_cfg)
        executor = FuturesTradeExecutor(broker, safety)
        report = executor.execute(futures_signal, symbol=symbol, dry_run=args.dry_run)

        for w in report.safety_warnings:
            log(f"  ⚠️ {w}")
        for r in report.orders_submitted:
            icon = "✅" if r.status in ("filled", "submitted", "dry_run") else "❌"
            log(f"  {icon} {r.side} {r.ticker} x{r.quantity} — {r.status}")
            if r.message:
                log(f"      {r.message}")

        if notifier.enabled:
            notifier.notify_trade(report.orders_submitted, args.dry_run)

        log("=== 완료 ===")
        return 0

    # Spot markets path
    from ct.signals.aggregator import SignalAggregator

    aggregator = SignalAggregator()
    positions = aggregator.aggregate(matches)

    signal_path = wiki_dir / "signals" / f"{date.today().isoformat()}-{args.market}.md"
    aggregator.save_signal(signal_path, args.market, matches, positions)
    log(f"  신호 저장: {signal_path.name}")

    if notifier.enabled:
        notifier.notify_signal(signal_path)

    if args.signal_only:
        log("  --signal-only: 매매 건너뜀")
        return 0

    # Step 4: Trade (spot)
    log("=== Step 4: Trade ===")
    from ct.broker.executor import TradeExecutor
    from ct.broker.safety import TradeSafety

    broker_type = mkt_cfg.get("broker", "paper")
    if broker_type == "paper":
        from ct.broker.paper import PaperBroker
        state_path = PROJECT_ROOT / ".state" / f"paper_{args.market}.json"
        broker = PaperBroker(state_path)
    elif broker_type == "kis":
        from ct.broker.kis import KISBroker
        broker = KISBroker(mkt_cfg)
    elif broker_type == "ccxt":
        from ct.broker.ccxt_broker import CCXTBroker
        broker = CCXTBroker(mkt_cfg)
    else:
        log(f"  Unknown broker: {broker_type}")
        return 1

    safety = TradeSafety(mkt_cfg.get("safety", {}), market=args.market)
    executor = TradeExecutor(broker, safety)
    report = executor.execute(positions, dry_run=args.dry_run)

    for w in report.safety_warnings:
        log(f"  ⚠️ {w}")
    for r in report.orders_submitted:
        icon = "✅" if r.status in ("filled", "submitted", "dry_run") else "❌"
        log(f"  {icon} {r.side} {r.ticker} x{r.quantity} — {r.status}")

    if notifier.enabled:
        notifier.notify_trade(report.orders_submitted, args.dry_run)

    log("=== 완료 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
