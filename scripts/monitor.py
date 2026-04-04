#!/usr/bin/env python3
"""CloneTrading morning report — sends daily briefing via Telegram."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    from ct.notify.telegram import TelegramNotifier

    wiki_dir = PROJECT_ROOT / "wiki"
    notifier = TelegramNotifier()

    if not notifier.enabled:
        print("Telegram not configured (CT_TELEGRAM_BOT_TOKEN, CT_TELEGRAM_CHAT_ID)")
        return 1

    notifier.morning_report(wiki_dir)
    print("Morning report sent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
