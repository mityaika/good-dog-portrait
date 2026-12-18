from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.billing import BillingService
from app.services.final_render import FinalRenderDispatcher
from app.services.print_service import PrintService
from app.services.webhook_receipts import WebhookReceipts

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
logger = logging.getLogger(__name__)


def _process(db: Session, provider: str, event: dict, action: Callable[[], None]) -> dict[str, str]:
    receipts = WebhookReceipts()
    claim = None
    try:
        claim = receipts.claim(db, provider, event)
        if claim is None:
            return {"status": "duplicate"}
        action()
        receipts.complete(db, claim)
        return {"status": "processed"}
    except Exception as exc:
        db.rollback()
        if claim:
            try:
                receipts.fail(db, claim, exc)
            except Exception:
                db.rollback()  # An abandoned lease can be reclaimed after five minutes.
        logger.warning("webhook_processing_retry_required", extra={"provider": provider})
        raise HTTPException(
            status_code=503, detail="Webhook processing incomplete; retry delivery", headers={"Retry-After": "30"}
        ) from exc


@router.post("/stripe")
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="stripe-signature"),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    billing = BillingService()
    try:
        event = billing.parse_stripe_event(await request.body(), stripe_signature)
        if not isinstance(event.get("id"), str) or not event["id"]:
            raise ValueError("Event ID required")
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook") from exc

    def apply():
        outcome = billing.apply_stripe_event(db, event)
        if outcome is None:
            return
        entity_type, entity = outcome
        if entity_type == "order":
            FinalRenderDispatcher().start_for_paid_order(db, entity)
        elif entity_type == "print_order":
            FinalRenderDispatcher().start_for_paid_order(db, entity.order)
            PrintService().start_paid_fulfillment(db, entity)

    return _process(db, "stripe", event, apply)


@router.post("/printful")
async def printful_webhook(request: Request, token: str | None = None, db: Session = Depends(get_db)) -> dict[str, str]:
    if not PrintService.verify_webhook_token(token):
        raise HTTPException(status_code=403, detail="Invalid Printful webhook token")
    try:
        event = await request.json()
        if not isinstance(event, dict) or not event.get("type") or not isinstance(event.get("data"), dict):
            raise ValueError("Invalid event")
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid Printful webhook") from exc
    return _process(db, "printful", event, lambda: PrintService().sync_printful_event(db, event))
