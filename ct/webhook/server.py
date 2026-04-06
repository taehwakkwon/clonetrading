"""FastAPI webhook server for TradingView alerts."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from ct.webhook.models import TVAlert
from ct.webhook.processor import WebhookProcessor

logger = logging.getLogger(__name__)

app = FastAPI(title="CloneTrading Webhook", version="1.0.0")

# Lazy-initialized processor
_processor: WebhookProcessor | None = None


def _get_processor() -> WebhookProcessor:
    global _processor
    if _processor is None:
        import yaml

        project_root = Path(__file__).resolve().parent.parent.parent
        config_dir = project_root / "config"
        wiki_dir = project_root / "wiki"

        webhook_config: dict = {}
        webhook_yaml = config_dir / "webhook.yaml"
        if webhook_yaml.exists():
            with open(webhook_yaml) as f:
                webhook_config = (yaml.safe_load(f) or {}).get("webhook", {})

        db_path = project_root / webhook_config.get("db_path", "data/webhook_events.db")
        lock_path = project_root / "data" / ".trade_lock"

        _processor = WebhookProcessor(
            wiki_dir=wiki_dir,
            config_dir=config_dir,
            db_path=db_path,
            lock_path=lock_path,
            rate_limit_seconds=webhook_config.get("rate_limit_seconds", 300),
            tv_alert_weight=webhook_config.get("tv_alert_weight", 0.3),
        )
    return _processor


def _verify_signature(body: bytes, signature: str | None) -> bool:
    """Verify HMAC-SHA256 signature from TradingView."""
    secret = os.environ.get("TV_WEBHOOK_SECRET", "")
    if not secret:
        # No secret configured — skip verification (dev mode)
        return True
    if not signature:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


@app.post("/webhook/tv")
async def receive_tv_alert(
    request: Request,
    x_signature: str | None = Header(None, alias="X-Signature"),
) -> JSONResponse:
    """Receive and process a TradingView webhook alert."""
    body = await request.body()

    if not _verify_signature(body, x_signature):
        raise HTTPException(status_code=401, detail="Invalid signature")

    try:
        alert = TVAlert.model_validate_json(body)
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Invalid alert payload: {e}")

    processor = _get_processor()

    # Check dry_run from config or env
    dry_run = os.environ.get("CT_WEBHOOK_DRY_RUN", "false").lower() == "true"

    result = processor.process(alert, dry_run=dry_run)

    status_code = 200 if result["success"] else 429 if result["action"] == "rate_limited" else 503
    return JSONResponse(content=result, status_code=status_code)


@app.get("/webhook/status")
async def webhook_status() -> dict:
    """Return server status and recent event summary."""
    processor = _get_processor()
    recent = processor.get_recent_events(limit=5)

    return {
        "status": "running",
        "timestamp": datetime.now(UTC).isoformat(),
        "recent_events": len(recent),
        "last_event": recent[0] if recent else None,
    }


@app.get("/webhook/events")
async def webhook_events(limit: int = 20) -> list[dict]:
    """Return recent webhook events."""
    processor = _get_processor()
    return processor.get_recent_events(limit=min(limit, 100))
