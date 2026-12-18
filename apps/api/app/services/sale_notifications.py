from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AuditLog, Order, PrintOrder
from app.observability import metric_event
from app.services.email import EmailService as _EmailService

logger = logging.getLogger("dog_portrait.sale_notifications")
EmailService = _EmailService


class SaleNotificationService:
    sent_event_name = "sale_notification_sent"

    def send_order_sale(self, db: Session, order: Order, *, session: dict[str, Any]) -> bool:
        if self._already_sent(db, entity_type="order", entity_id=order.id):
            return False
        return self._send(
            db,
            entity_type="order",
            entity_id=order.id,
            payload=self._order_payload(order, session),
        )

    def send_print_sale(self, db: Session, print_order: PrintOrder, *, session: dict[str, Any]) -> bool:
        if self._already_sent(db, entity_type="print_order", entity_id=print_order.id):
            return False
        return self._send(
            db,
            entity_type="print_order",
            entity_id=print_order.id,
            payload=self._print_payload(print_order, session),
        )

    def _send(
        self,
        db: Session,
        *,
        entity_type: str,
        entity_id: str,
        payload: dict[str, object],
    ) -> bool:
        recipients = settings.ops_alert_recipient_list
        if not recipients:
            logger.warning("sale_notification_skipped_no_recipients %s", payload)
            metric_event(
                db,
                "sale_notification_skipped",
                entity_type=entity_type,
                entity_id=entity_id,
                payload={**payload, "reason": "no_recipients"},
            )
            db.commit()
            return False

        if self._real_email_transport_blocked_in_tests():
            logger.info("sale_notification_skipped_test_run %s", payload)
            metric_event(
                db,
                "sale_notification_skipped",
                entity_type=entity_type,
                entity_id=entity_id,
                payload={**payload, "reason": "test_run"},
            )
            db.commit()
            return False

        try:
            EmailService().send_sale_notification(
                recipients=recipients,
                subject=self._subject(payload),
                heading="New sale",
                message=(
                    "A checkout was successfully completed. This operator notice does not include "
                    "customer assets, private access links, secrets, or full shipping details."
                ),
                details=payload,
            )
        except Exception as exc:
            logger.exception("sale_notification_delivery_failed")
            metric_event(
                db,
                "sale_notification_failed",
                entity_type=entity_type,
                entity_id=entity_id,
                payload={**payload, "alert_error_type": exc.__class__.__name__},
            )
            db.commit()
            return False

        metric_event(
            db,
            self.sent_event_name,
            entity_type=entity_type,
            entity_id=entity_id,
            payload=payload,
        )
        db.commit()
        return True

    def _order_payload(self, order: Order, session: dict[str, Any]) -> dict[str, object]:
        amount_cents = self._amount_cents(session)
        currency = self._currency(session)
        preview_image = order.preview_image
        return {
            "amount_cents": amount_cents if amount_cents is not None else "unknown",
            "amount_label": self._amount_label(amount_cents, currency),
            "currency": currency.upper(),
            "customer_email": self._order_customer_email(order),
            "notification_source": str(session.get("notification_source") or "checkout_paid"),
            "order_id": order.id,
            "payment_status": str(session.get("payment_status") or order.payment_status),
            "product_label": "HD digital",
            "product_type": "digital_hd",
            "stripe_session_id": str(session.get("id") or order.stripe_session_id or ""),
            "style_key": preview_image.style_key if preview_image is not None else "",
            "notified_at": self._timestamp(),
        }

    def _print_payload(self, print_order: PrintOrder, session: dict[str, Any]) -> dict[str, object]:
        metadata = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
        product_type = str(metadata.get("product_type") or self._print_product_type(print_order))
        amount_cents = self._amount_cents(session)
        if amount_cents is None:
            amount_cents = print_order.charged_amount_cents
        currency = self._currency(session)
        order = print_order.order
        preview_image = order.preview_image if order is not None else None
        return {
            "amount_cents": amount_cents,
            "amount_label": self._amount_label(amount_cents, currency),
            "charged_amount_cents": print_order.charged_amount_cents,
            "currency": currency.upper(),
            "customer_email": self._print_customer_email(print_order),
            "hd_credit_amount_cents": print_order.hd_credit_amount_cents,
            "order_id": print_order.order_id,
            "payment_status": str(session.get("payment_status") or print_order.payment_status),
            "print_order_id": print_order.id,
            "product_label": self._product_label(product_type),
            "product_type": product_type,
            "provider": print_order.provider,
            "retail_amount_cents": print_order.retail_amount_cents,
            "sku": print_order.sku,
            "stripe_session_id": str(session.get("id") or print_order.stripe_session_id or ""),
            "style_key": preview_image.style_key if preview_image is not None else "",
            "notified_at": self._timestamp(),
        }

    def _already_sent(self, db: Session, *, entity_type: str, entity_id: str) -> bool:
        return (
            db.scalars(
                select(AuditLog).where(
                    AuditLog.event_name == self.sent_event_name,
                    AuditLog.entity_type == entity_type,
                    AuditLog.entity_id == entity_id,
                )
            ).first()
            is not None
        )

    @staticmethod
    def _real_email_transport_blocked_in_tests() -> bool:
        return "PYTEST_CURRENT_TEST" in os.environ and EmailService is _EmailService

    @staticmethod
    def _subject(payload: dict[str, object]) -> str:
        product_label = payload.get("product_label") or "checkout"
        amount_label = payload.get("amount_label") or "unknown"
        return f"[{settings.brand_name}] New sale: {product_label} - {amount_label}"

    @staticmethod
    def _amount_cents(session: dict[str, Any]) -> int | None:
        try:
            return int(session["amount_total"])
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _currency(session: dict[str, Any]) -> str:
        currency = session.get("currency")
        return str(currency or "usd").lower()

    @staticmethod
    def _amount_label(amount_cents: int | None, currency: str) -> str:
        if amount_cents is None:
            return "unknown"
        if currency.lower() == "usd":
            return f"${amount_cents / 100:.2f}"
        return f"{amount_cents / 100:.2f} {currency.upper()}"

    @staticmethod
    def _order_customer_email(order: Order) -> str:
        if order.customer_email:
            return order.customer_email
        if order.user is not None and order.user.email:
            return order.user.email
        return "unknown"

    @staticmethod
    def _print_customer_email(print_order: PrintOrder) -> str:
        recipient = print_order.recipient_json or {}
        if isinstance(recipient.get("email"), str) and recipient["email"]:
            return recipient["email"]
        order = print_order.order
        if order is not None and order.customer_email:
            return order.customer_email
        if order is not None and order.user is not None and order.user.email:
            return order.user.email
        return "unknown"

    @staticmethod
    def _print_product_type(print_order: PrintOrder) -> str:
        if print_order.order is not None and print_order.order.product_type == "print_package":
            return "print_package"
        return "print_poster"

    @staticmethod
    def _product_label(product_type: str) -> str:
        if product_type == "print_package":
            return "Print package"
        if product_type == "print_poster":
            return "Print upsell"
        return product_type.replace("_", " ").title()

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(UTC).isoformat(timespec="seconds")
