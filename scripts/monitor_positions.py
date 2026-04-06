#!/usr/bin/env python3
"""Monitor paper futures positions and auto-close on TP/SL hit."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def main() -> int:
    from ct.broker.paper import PaperBroker

    state_path = PROJECT_ROOT / ".state" / "paper_crypto.json"
    if not state_path.exists():
        log("No paper state file found.")
        return 0

    broker = PaperBroker(state_path, initial_cash=10000)
    positions = broker.get_positions()

    if not positions:
        log("No open positions.")
        return 0

    for pos in positions:
        fps = broker._state.get("futures_positions", {}).get(pos.symbol, {})
        tp = fps.get("tp")
        sl = fps.get("sl")
        price = pos.current_price

        log(f"{pos.direction.upper()} {pos.symbol} entry={pos.entry_price:,.0f} "
            f"now={price:,.0f} TP={tp:,.0f} SL={sl:,.0f} PnL=${pos.unrealized_pnl:+,.2f}")

        hit = None
        if tp and pos.direction == "short" and price <= tp:
            hit = "TP"
        elif tp and pos.direction == "long" and price >= tp:
            hit = "TP"
        elif sl and pos.direction == "short" and price >= sl:
            hit = "SL"
        elif sl and pos.direction == "long" and price <= sl:
            hit = "SL"

        if hit:
            log(f"  {hit} HIT! Closing position...")
            result = broker.close_position(pos.symbol)
            if result:
                log(f"  Closed: {result.message}")

                # Telegram notification
                try:
                    from ct.notify.telegram import TelegramNotifier
                    notifier = TelegramNotifier()
                    if notifier.enabled:
                        notifier.notify_trade([result], dry_run=False)
                except Exception:
                    pass
            else:
                log(f"  Failed to close position")
        else:
            log(f"  Position open. Waiting for TP/SL...")

    return 0


if __name__ == "__main__":
    sys.exit(main())
