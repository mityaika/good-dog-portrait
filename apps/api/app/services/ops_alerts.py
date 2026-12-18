from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AuditLog
from app.observability import metric_event
from app.services.email import EmailService
from app.services.openai_image import OpenAIImageError

logger = logging.getLogger("dog_portrait.ops_alerts")


class OpsAlertService:
    def send_image_generation_failure(
        self,
        db: Session,
        *,
        stage: Literal["preview", "final"],
        entity_type: str,
        entity_id: str,
        exc: Exception,
        context: dict[str, object] | None = None,
    ) -> bool:
        if not isinstance(exc, OpenAIImageError):
            return False

        payload = self._image_failure_payload(
            stage=stage,
            entity_type=entity_type,
            entity_id=entity_id,
            exc=exc,
            context=context or {},
        )
        fingerprint = str(payload["fingerprint"])
        if self._recent_alert_exists(db, fingerprint):
            metric_event(
                db,
                "ops_alert_suppressed",
                entity_type=entity_type,
                entity_id=entity_id,
                payload={**payload, "reason": "cooldown"},
            )
            db.commit()
            return False

        recipients = settings.ops_alert_recipient_list
        if not recipients:
            logger.warning("ops_alert_skipped_no_recipients %s", payload)
            metric_event(
                db,
                "ops_alert_skipped",
                entity_type=entity_type,
                entity_id=entity_id,
                payload={**payload, "reason": "no_recipients"},
            )
            db.commit()
            return False

        try:
            EmailService().send_ops_alert(
                recipients=recipients,
                subject=self._subject(payload),
                heading="Image generation failure",
                message=(
                    "OpenAI image generation failed for a customer-facing render. "
                    "Customers may be blocked until the provider/account issue is fixed."
                ),
                details=payload,
            )
        except Exception as alert_exc:
            logger.exception("ops_alert_delivery_failed")
            metric_event(
                db,
                "ops_alert_failed",
                entity_type=entity_type,
                entity_id=entity_id,
                payload={
                    **payload,
                    "alert_error_type": alert_exc.__class__.__name__,
                },
            )
            db.commit()
            return False

        metric_event(
            db,
            "ops_alert_sent",
            entity_type=entity_type,
            entity_id=entity_id,
            payload=payload,
        )
        db.commit()
        return True

    def _image_failure_payload(
        self,
        *,
        stage: Literal["preview", "final"],
        entity_type: str,
        entity_id: str,
        exc: OpenAIImageError,
        context: dict[str, object],
    ) -> dict[str, object]:
        provider_code = exc.provider_error_code or "unknown_code"
        provider_type = exc.provider_error_type or exc.__class__.__name__
        status = exc.status_code if exc.status_code is not None else "unknown_status"
        fingerprint = f"openai_image:{provider_code}:{provider_type}:{status}"
        payload: dict[str, object] = {
            "fingerprint": fingerprint,
            "stage": stage,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "model": settings.image_model_for(stage),
            "status_code": status,
            "provider_error_type": provider_type,
            "provider_error_code": provider_code,
            "provider_error_message": exc.provider_error_message or str(exc),
            "retryable": exc.retryable,
        }
        payload.update({key: value for key, value in context.items() if self._safe_value(value)})
        return payload

    def _recent_alert_exists(self, db: Session, fingerprint: str) -> bool:
        if settings.ops_alert_cooldown_seconds <= 0:
            return False
        cutoff = datetime.now(UTC) - timedelta(seconds=settings.ops_alert_cooldown_seconds)
        rows = db.scalars(
            select(AuditLog)
            .where(AuditLog.event_name == "ops_alert_sent")
            .order_by(AuditLog.created_at.desc())
            .limit(50)
        ).all()
        for row in rows:
            if row.payload.get("fingerprint") != fingerprint:
                continue
            created_at = row.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            if created_at >= cutoff:
                return True
        return False

    @staticmethod
    def _subject(payload: dict[str, object]) -> str:
        code = payload.get("provider_error_code") or payload.get("provider_error_type") or "provider_error"
        return f"[{settings.brand_name}] Image generation failed: {code}"

    @staticmethod
    def _safe_value(value: object) -> bool:
        return isinstance(value, str | int | float | bool) or value is None
