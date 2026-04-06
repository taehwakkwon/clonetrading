#!/usr/bin/env python3
"""Run the CloneTrading webhook server.

Usage:
  python scripts/run_webhook.py                    # Start on port 8000
  python scripts/run_webhook.py --port 9000        # Custom port
  CT_WEBHOOK_DRY_RUN=true python scripts/run_webhook.py  # Dry run mode
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


def main() -> None:
    import yaml

    parser = argparse.ArgumentParser(description="CloneTrading Webhook Server")
    parser.add_argument("--port", "-p", type=int, default=None, help="Port (default: from config or 8000)")
    parser.add_argument("--host", default="0.0.0.0", help="Host (default: 0.0.0.0)")
    parser.add_argument("--reload", action="store_true", help="Auto-reload on code changes")
    args = parser.parse_args()

    # Load port from config if not specified
    port = args.port
    if port is None:
        config_path = PROJECT_ROOT / "config" / "webhook.yaml"
        if config_path.exists():
            with open(config_path) as f:
                cfg = yaml.safe_load(f) or {}
            port = cfg.get("webhook", {}).get("port", 8000)
        else:
            port = 8000

    import uvicorn

    uvicorn.run(
        "ct.webhook.server:app",
        host=args.host,
        port=port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
