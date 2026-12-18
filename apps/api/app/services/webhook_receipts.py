from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import WebhookEvent, utcnow


class WebhookBusy(RuntimeError):
    pass


def event_key(provider: str, event: dict) -> str:
    if provider == "stripe":
        key = event.get("id")
        if not isinstance(key, str) or not key:
            raise ValueError("Stripe event ID required")
        return key
    # Printful has no globally unique event ID. Delivery retries change only
    # envelope retry metadata; resource data (including shipment ID) is identity.
    canonical = {key: event.get(key) for key in ("type", "created", "store", "data")}
    canonical["store_id"] = event.get("store_id")
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    ).hexdigest()


class WebhookReceipts:
    def claim(self, db: Session, provider: str, event: dict) -> tuple[str, str] | None:
        key = event_key(provider, event)
        try:
            with db.begin_nested():
                db.add(WebhookEvent(provider=provider, event_id=key, payload=event))
                db.flush()
        except IntegrityError:
            pass
        now = utcnow()
        token = secrets.token_hex(24)
        row_id = db.execute(
            update(WebhookEvent)
            .where(
                WebhookEvent.provider == provider,
                WebhookEvent.event_id == key,
                WebhookEvent.state != "completed",
                or_(
                    WebhookEvent.state != "processing",
                    WebhookEvent.lease_until <= now,
                    WebhookEvent.lease_until.is_(None),
                ),
            )
            .values(
                state="processing",
                attempts=WebhookEvent.attempts + 1,
                claim_token=token,
                lease_until=now + timedelta(minutes=5),
                error_code=None,
                processed_at=None,
            )
            .returning(WebhookEvent.id)
        ).scalar_one_or_none()
        db.commit()
        if row_id:
            return row_id, token
        state = db.scalar(
            select(WebhookEvent.state).where(WebhookEvent.provider == provider, WebhookEvent.event_id == key)
        )
        if state == "completed":
            return None
        raise WebhookBusy("Webhook processing is active")

    def complete(self, db: Session, claim: tuple[str, str]):
        changed = db.execute(
            update(WebhookEvent)
            .where(WebhookEvent.id == claim[0], WebhookEvent.claim_token == claim[1])
            .values(state="completed", processed_at=utcnow(), lease_until=None, claim_token=None, error_code=None)
        ).rowcount
        db.commit()
        if not changed:
            raise WebhookBusy("Webhook processing claim changed")

    def fail(self, db: Session, claim: tuple[str, str], exc: Exception):
        db.rollback()
        # Never persist provider payloads, URLs, SQL parameters, or credentials in errors.
        code = "database_error" if type(exc).__module__.startswith("sqlalchemy") else "processing_error"
        db.execute(
            update(WebhookEvent)
            .where(WebhookEvent.id == claim[0], WebhookEvent.claim_token == claim[1])
            .values(state="failed", lease_until=None, claim_token=None, error_code=code, processed_at=None)
        )
        db.commit()
