from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AuditLog, Order, PreviewImage, PrintOrder, User
from app.observability import metric_event
from app.security import create_order_access_token
from app.services.email import EmailService
from app.services.final_assets import FinalAssetService
from app.services.print_catalog import PrintCatalogItem, get_print_option, visible_print_options
from app.services.print_prep import PrintPrepError, PrintPrepService
from app.services.printful_client import PrintfulClient, PrintfulError
from app.services.serialization import serialized_entity
from app.services.storage import StorageService, object_key
from app.services.stripe_catalog import configured_stripe_id
from app.services.styles import title_for_style

logger = logging.getLogger("dog_portrait.print")

ACTIVE_PRINT_STATUSES = {"checkout_pending", "preparing_asset", "draft", "submitted", "in_production", "on_hold"}


def print_checkout_enabled(config: Any | None = None) -> bool:
    config = config or settings
    if getattr(config, "print_provider", "disabled") == "disabled":
        return False
    checkout_mode = getattr(config, "checkout_mode", None)
    if checkout_mode is None:
        return True
    if checkout_mode == "free":
        return True
    if checkout_mode == "dev_stripe" and getattr(config, "app_env", "development") != "production":
        return True
    return bool(getattr(config, "stripe_secret_key", None))


class PrintService:
    def __init__(
        self,
        storage: StorageService | None = None,
        prepress: PrintPrepService | None = None,
    ) -> None:
        self.storage = storage or StorageService()
        self.prepress = prepress or PrintPrepService()

    def visible_options_for_order(self, order: Order) -> list[PrintCatalogItem]:
        if not print_checkout_enabled(settings):
            return []
        final_key = FinalAssetService(self.storage).available_final_key(order)
        if order.payment_status != "paid" or order.render_status != "rendered" or final_key is None:
            return []
        return visible_print_options()

    def create_checkout_record(
        self,
        db: Session,
        *,
        order_id: str,
        user_id: str,
        sku: str,
        recipient: dict[str, Any] | None = None,
        shipping_rate_id: str | None = None,
    ) -> tuple[Order, PrintOrder, PrintCatalogItem]:
        order = db.get(Order, order_id)
        if order is None or order.user_id != user_id:
            raise ValueError("Order not found.")
        if order.payment_status != "paid":
            raise ValueError("Print orders require a paid order.")
        if order.render_status != "rendered" or order.final_render is None:
            raise ValueError("The HD portrait must be ready before ordering a print.")
        if FinalAssetService(self.storage).available_final_key(order) is None:
            raise ValueError("The HD portrait file is not available for print yet.")
        if not print_checkout_enabled(settings):
            raise ValueError("Print checkout is not configured.")

        option = get_print_option(sku)
        existing = db.scalars(
            select(PrintOrder)
            .where(
                PrintOrder.order_id == order.id,
                PrintOrder.sku == option.sku,
                PrintOrder.payment_status == "pending",
            )
            .order_by(PrintOrder.created_at.desc())
        ).first()
        if existing is not None and existing.checkout_url:
            return order, existing, option

        print_order = PrintOrder(
            order_id=order.id,
            provider=settings.print_provider,
            provider_store_id=settings.printful_store_id,
            sku=option.sku,
            provider_variant_id=str(option.provider_variant_id),
            payment_status="pending",
            status="checkout_pending",
            retail_amount_cents=option.retail_amount_cents,
            hd_credit_amount_cents=option.hd_credit_amount_cents,
            charged_amount_cents=option.charged_amount_cents,
        )
        if recipient and shipping_rate_id:
            self.apply_shipping_selection(print_order, option, recipient=recipient, shipping_rate_id=shipping_rate_id)
        db.add(print_order)
        db.commit()
        metric_event(
            db,
            "print_checkout_started",
            entity_type="print_order",
            entity_id=print_order.id,
            payload={
                "amount_cents": print_order.charged_amount_cents,
                "currency": "usd",
                "order_id": order.id,
                "product_type": "print_poster",
                "sku": option.sku,
                "stripe_price_id": "",
            },
        )
        return order, print_order, option

    def create_package_checkout_record(
        self,
        db: Session,
        *,
        preview_image_id: str,
        sku: str,
        user_id: str | None = None,
        recipient: dict[str, Any] | None = None,
        shipping_rate_id: str | None = None,
    ) -> tuple[Order, PrintOrder, PrintCatalogItem]:
        preview = db.get(PreviewImage, preview_image_id)
        if preview is None:
            raise ValueError("Preview image not found.")
        if preview.render_status != "ready":
            raise ValueError("Preview image is not ready yet.")
        if not print_checkout_enabled(settings):
            raise ValueError("Print checkout is not configured.")
        user = db.get(User, user_id) if user_id else None
        if user_id and user is None:
            raise ValueError("User not found.")

        option = get_print_option(sku)
        order = Order(
            user_id=user.id if user else None,
            upload_id=preview.preview_set.upload_id,
            preview_image_id=preview.id,
            product_type="print_package",
            payment_status="pending",
            render_status="not_started",
            customer_email=user.email if user else None,
        )
        print_order = PrintOrder(
            order=order,
            provider=settings.print_provider,
            provider_store_id=settings.printful_store_id,
            sku=option.sku,
            provider_variant_id=str(option.provider_variant_id),
            payment_status="pending",
            status="checkout_pending",
            retail_amount_cents=option.retail_amount_cents,
            hd_credit_amount_cents=0,
            charged_amount_cents=option.retail_amount_cents,
        )
        if recipient and shipping_rate_id:
            self.apply_shipping_selection(print_order, option, recipient=recipient, shipping_rate_id=shipping_rate_id)
        db.add(order)
        db.add(print_order)
        db.commit()
        metric_event(
            db,
            "print_package_checkout_started",
            entity_type="print_order",
            entity_id=print_order.id,
            payload={
                "amount_cents": print_order.charged_amount_cents,
                "currency": "usd",
                "order_id": order.id,
                "preview_image_id": preview.id,
                "product_type": "print_package",
                "sku": option.sku,
                "stripe_price_id": configured_stripe_id(
                    getattr(settings, "stripe_print_price_ids", ""),
                    option.sku,
                    product_type="print_package",
                    setting_name="STRIPE_PRINT_PRICE_IDS",
                )
                or "",
            },
        )
        return order, print_order, option

    def shipping_rates_for_option(
        self,
        *,
        option: PrintCatalogItem,
        recipient: dict[str, Any],
    ) -> list[dict[str, Any]]:
        provider_recipient = self._provider_recipient(recipient)
        raw_rates = self._provider_client().shipping_rates(
            recipient=provider_recipient,
            variant_id=option.provider_variant_id,
            currency="USD",
        )
        rates = [self._normalize_shipping_rate(rate) for rate in raw_rates]
        if not rates:
            raise ValueError("No shipping methods are available for this address.")
        return rates

    def apply_shipping_selection(
        self,
        print_order: PrintOrder,
        option: PrintCatalogItem,
        *,
        recipient: dict[str, Any],
        shipping_rate_id: str,
    ) -> None:
        rates = self.shipping_rates_for_option(option=option, recipient=recipient)
        selected = next((rate for rate in rates if rate["id"] == shipping_rate_id), None)
        if selected is None:
            raise ValueError("Selected shipping method is no longer available. Please refresh shipping options.")

        product_amount = max(option.retail_amount_cents - print_order.hd_credit_amount_cents, 0)
        print_order.recipient_json = recipient
        print_order.shipping_address_json = recipient
        print_order.shipping_country = (recipient.get("address") or {}).get("country")
        print_order.shipping_method = selected["id"]
        print_order.shipping_method_name = selected["name"]
        print_order.shipping_rate_cents = selected["rate_cents"]
        print_order.shipping_rate_currency = selected["currency"]
        print_order.shipping_eta_json = {
            "min_delivery_date": selected.get("min_delivery_date"),
            "max_delivery_date": selected.get("max_delivery_date"),
            "min_delivery_days": selected.get("min_delivery_days"),
            "max_delivery_days": selected.get("max_delivery_days"),
            "delivery_label": selected["delivery_label"],
        }
        print_order.shipping_rate_json = selected
        print_order.charged_amount_cents = product_amount + selected["rate_cents"]

    def apply_default_shipping_rate_if_needed(self, print_order: PrintOrder, option: PrintCatalogItem) -> None:
        if print_order.shipping_method:
            return
        recipient = print_order.recipient_json or {}
        if not recipient:
            return
        rates = self.shipping_rates_for_option(option=option, recipient=recipient)
        selected = self._default_shipping_rate(rates)
        print_order.shipping_method = selected["id"]
        print_order.shipping_method_name = selected["name"]
        print_order.shipping_rate_cents = selected["rate_cents"]
        print_order.shipping_rate_currency = selected["currency"]
        print_order.shipping_eta_json = {
            "min_delivery_date": selected.get("min_delivery_date"),
            "max_delivery_date": selected.get("max_delivery_date"),
            "min_delivery_days": selected.get("min_delivery_days"),
            "max_delivery_days": selected.get("max_delivery_days"),
            "delivery_label": selected["delivery_label"],
        }
        print_order.shipping_rate_json = selected

    def submit_print_order(
        self,
        db: Session,
        *,
        order_id: str,
        user_id: str,
        sku: str,
        shipping_address: dict,
    ) -> PrintOrder:
        order = db.get(Order, order_id)
        if order is None or order.user_id != user_id:
            raise ValueError("Order not found.")
        if order.payment_status != "paid":
            raise ValueError("Print orders require a paid order.")

        print_order = PrintOrder(
            order_id=order.id,
            provider=settings.print_provider,
            provider_store_id=settings.printful_store_id,
            sku=sku,
            payment_status="paid",
            status="disabled" if settings.print_provider == "disabled" else "submitted",
            recipient_json=shipping_address,
            shipping_address_json=shipping_address,
        )
        db.add(print_order)
        db.commit()
        metric_event(db, "print_order_submitted", entity_type="print_order", entity_id=print_order.id)
        return print_order

    @serialized_entity("dispatch-print", PrintOrder)
    def start_paid_fulfillment(self, db: Session, print_order: PrintOrder) -> None:
        if print_order.payment_status != "paid":
            return
        if print_order.status in {"queued", "fulfilling", "draft", "submitted", "in_production", "shipped"}:
            return
        if not self._parent_final_ready(print_order):
            print_order.status = "preparing_asset"
            db.commit()
            return
        if settings.run_jobs_inline:
            self.fulfill_paid_print_order(db, print_order.id)
            return

        from app.tasks import submit_print_order_task

        print_order.status = "dispatching"
        db.commit()
        try:
            submit_print_order_task.delay(print_order.id)
        except Exception:
            db.execute(update(PrintOrder).where(PrintOrder.id == print_order.id, PrintOrder.status == "dispatching")
                       .values(status="preparing_asset"))
            db.commit()
            raise
        db.execute(update(PrintOrder).where(PrintOrder.id == print_order.id, PrintOrder.status == "dispatching")
                   .values(status="queued"))
        db.commit()

    def start_ready_paid_prints_for_order(self, db: Session, order: Order) -> None:
        for print_order in order.print_orders:
            if print_order.payment_status != "paid":
                continue
            if print_order.status in {"draft", "submitted", "in_production", "shipped"}:
                continue
            self.start_paid_fulfillment(db, print_order)

    def recover_duplicate_external_id_failures(self, db: Session, order: Order) -> None:
        if settings.print_provider != "printful":
            return
        for print_order in order.print_orders:
            if print_order.status == "archived":
                print_order.status = "draft"
                print_order.provider_error_message = None
                metric_event(
                    db,
                    "print_order_archived_status_normalized",
                    entity_type="print_order",
                    entity_id=print_order.id,
                )
                db.commit()
                self._send_print_status_email_if_needed(db, print_order)
                continue
            if print_order.status != "failed":
                continue
            if not self._is_duplicate_external_id_failure(print_order.provider_error_message):
                continue
            try:
                provider_result = self._provider_client().get_order_by_external_id(print_order.id)
            except Exception as exc:
                logger.warning(
                    "Could not recover duplicate Printful order for print_order=%s type=%s",
                    print_order.id,
                    type(exc).__name__,
                )
                continue
            if not provider_result.get("id"):
                continue
            print_order.provider_order_id = str(provider_result["id"])
            print_order.status = self._map_provider_status(str(provider_result.get("status") or "draft"))
            print_order.provider_error_message = None
            metric_event(
                db,
                "print_order_duplicate_external_id_recovered",
                entity_type="print_order",
                entity_id=print_order.id,
                payload={"provider_order_id": print_order.provider_order_id, "status": print_order.status},
            )
            db.commit()
            self._send_print_status_email_if_needed(db, print_order)

    @serialized_entity("worker-print", PrintOrder)
    def fulfill_paid_print_order(self, db: Session, print_order_id: str) -> PrintOrder | None:
        print_order = db.get(PrintOrder, print_order_id)
        if print_order is None:
            raise ValueError("Print order not found.")
        if print_order.payment_status != "paid":
            return print_order
        if print_order.status in {"draft", "submitted", "in_production", "shipped"}:
            return print_order

        order = print_order.order
        if order is None:
            raise ValueError("Print order is missing parent order.")
        if not self._parent_final_ready(print_order):
            print_order.status = "preparing_asset"
            db.commit()
            return print_order

        try:
            option = get_print_option(print_order.sku)
            source_key = self._print_source_key(order)
            if not print_order.recipient_json:
                raise ValueError("Recipient details are missing for this print order.")

            self.apply_default_shipping_rate_if_needed(print_order, option)
            db.commit()

            print_order.status = "fulfilling"
            print_order.provider_error_message = None
            db.commit()

            source_bytes = self._print_source_bytes(source_key)
            print_bytes = self.prepress.render(source_bytes, option)
            asset_key = object_key("prints", order.id, print_order.id, f"{option.sku}.jpg")
            self.storage.put_bytes(asset_key, print_bytes)
            print_order.print_asset_path = asset_key
            db.commit()

            recipient = self._provider_recipient(print_order.recipient_json)
            provider_result = self._provider_client().create_order(
                external_id=print_order.id,
                recipient=recipient,
                variant_id=option.provider_variant_id,
                shipping=print_order.shipping_method,
                file_data=print_bytes,
                filename=f"{print_order.id}-{option.sku}.jpg",
                confirm=settings.printful_confirm_orders,
            )
            print_order.provider_order_id = str(provider_result["id"])
            print_order.status = self._map_provider_status(
                str(provider_result.get("status") or ("submitted" if settings.printful_confirm_orders else "draft"))
            )
            print_order.provider_error_message = None
            metric_event(
                db,
                "print_order_submitted",
                entity_type="print_order",
                entity_id=print_order.id,
                payload={"provider_order_id": print_order.provider_order_id, "status": print_order.status},
            )
            db.commit()
            self._send_print_status_email_if_needed(db, print_order)
            return print_order
        except Exception as exc:
            print_order.status = "failed"
            print_order.provider_error_message = self._error_message(exc)
            metric_event(
                db,
                "print_order_failed",
                entity_type="print_order",
                entity_id=print_order.id,
                payload={"error_type": exc.__class__.__name__},
            )
            db.commit()
            logger.error("Print fulfillment failed for print_order=%s type=%s", print_order.id, type(exc).__name__)
            self._send_print_status_email_if_needed(db, print_order)
            return print_order

    def sync_printful_event(self, db: Session, event: dict[str, Any]) -> PrintOrder | None:
        provider_order_id = self._provider_order_id_from_event(event)
        if provider_order_id is None:
            return None
        print_order = db.scalars(
            select(PrintOrder).where(PrintOrder.provider_order_id == provider_order_id)
        ).first()
        if print_order is None:
            return None
        previous_status = print_order.status

        details = None
        if settings.print_provider == "printful" and settings.printful_api_key:
            details = self._provider_client().get_order(provider_order_id)

        payload = details or self._payload_from_event(event)
        status_name = str(payload.get("status") or self._status_from_event_type(str(event.get("type") or "")))
        if status_name:
            print_order.status = self._map_provider_status(status_name)

        tracking = self._tracking_from_payload(payload) or self._tracking_from_payload(self._payload_from_event(event))
        if tracking:
            print_order.tracking_json = tracking

        error_message = payload.get("reason") or payload.get("message")
        if isinstance(error_message, str) and error_message.strip():
            print_order.provider_error_message = error_message.strip()

        db.commit()
        if print_order.status != previous_status or print_order.status in {"shipped", "failed", "on_hold"}:
            self._send_print_status_email_if_needed(db, print_order)
        return print_order

    @staticmethod
    def verify_webhook_token(token: str | None) -> bool:
        if not settings.printful_webhook_secret:
            return settings.app_env != "production"
        return token == settings.printful_webhook_secret

    @staticmethod
    def format_amount_label(amount_cents: int) -> str:
        return f"${amount_cents / 100:.2f}"

    def shipping_amount_label(self, print_order: PrintOrder) -> str | None:
        if not print_order.shipping_rate_cents:
            return None
        return self.format_amount_label(print_order.shipping_rate_cents)

    @staticmethod
    def title_for_option(order: Order, option: PrintCatalogItem) -> str:
        return f"{option.title} · {title_for_style(order.preview_image.style_key)}"

    def _parent_final_ready(self, print_order: PrintOrder) -> bool:
        order = print_order.order
        if order is None or order.payment_status != "paid" or order.render_status != "rendered":
            return False
        return FinalAssetService(self.storage).available_final_key(order) is not None

    def _parent_print_source_ready(self, print_order: PrintOrder) -> bool:
        order = print_order.order
        if order is None or order.payment_status != "paid":
            return False
        try:
            self._print_source_key(order)
        except ValueError:
            return False
        return True

    def _print_source_key(self, order: Order) -> str:
        source_key = FinalAssetService(self.storage).available_final_key(order)
        if source_key is None:
            raise ValueError("The high-quality final image is not available for print yet.")
        return source_key

    def _print_source_bytes(self, source_key: str) -> bytes:
        try:
            return self.storage.read_bytes(source_key)
        except FileNotFoundError as exc:
            raise ValueError("High-quality final image file is missing for print.") from exc

    def _provider_client(self) -> PrintfulClient:
        return PrintfulClient()

    def _send_print_status_email_if_needed(self, db: Session, print_order: PrintOrder) -> None:
        email_kind = self._email_kind_for_status(print_order.status)
        if email_kind is None:
            return
        if self._email_already_sent(db, print_order.id, email_kind):
            return
        recipient_email = self._recipient_email(print_order)
        if not recipient_email:
            metric_event(
                db,
                "print_delivery_email_failed",
                entity_type="print_order",
                entity_id=print_order.id,
                payload={"reason": "missing_email", "email_kind": email_kind},
            )
            db.commit()
            return
        subject, heading, message = self._email_copy(print_order, email_kind)
        order_url = (
            f"{settings.web_base_url}/order-success/{print_order.order_id}"
            f"?access_token={create_order_access_token(print_order.order_id)}"
        )
        tracking_url = (print_order.tracking_json or {}).get("url")
        try:
            EmailService().send_print_status(
                email=recipient_email,
                subject=subject,
                heading=heading,
                message=message,
                order_url=order_url,
                tracking_url=tracking_url if email_kind == "shipped" else None,
            )
        except Exception as exc:
            logger.error("Print status email failed: %s", type(exc).__name__)
            metric_event(
                db,
                "print_delivery_email_failed",
                entity_type="print_order",
                entity_id=print_order.id,
                payload={"error_type": exc.__class__.__name__, "email_kind": email_kind},
            )
            db.commit()
            return
        metric_event(
            db,
            f"print_delivery_email_sent_{email_kind}",
            entity_type="print_order",
            entity_id=print_order.id,
        )
        db.commit()

    @staticmethod
    def _email_kind_for_status(status: str) -> str | None:
        if status == "draft":
            return "received"
        if status in {"submitted", "in_production"}:
            return "production"
        if status == "shipped":
            return "shipped"
        if status == "on_hold":
            return "on_hold"
        if status == "failed":
            return "failed"
        return None

    @staticmethod
    def _email_already_sent(db: Session, print_order_id: str, email_kind: str) -> bool:
        event_name = f"print_delivery_email_sent_{email_kind}"
        return db.scalars(
            select(AuditLog).where(
                AuditLog.event_name == event_name,
                AuditLog.entity_type == "print_order",
                AuditLog.entity_id == print_order_id,
            )
        ).first() is not None

    @staticmethod
    def _recipient_email(print_order: PrintOrder) -> str | None:
        recipient = print_order.recipient_json or {}
        if isinstance(recipient, dict) and isinstance(recipient.get("email"), str):
            return recipient["email"]
        if print_order.order and print_order.order.customer_email:
            return print_order.order.customer_email
        if print_order.order and print_order.order.user:
            return print_order.order.user.email
        return None

    @staticmethod
    def _email_copy(print_order: PrintOrder, email_kind: str) -> tuple[str, str, str]:
        size = get_print_option(print_order.sku).size_label
        if email_kind == "received":
            return (
                "Your dog portrait print order was received",
                "Your print order is in review",
                f"We received your {size} paper print order and are checking the print file before production.",
            )
        if email_kind == "production":
            return (
                "Your dog portrait print is in production",
                "Your print is in production",
                f"Your {size} dog portrait print has been sent to production.",
            )
        if email_kind == "shipped":
            return (
                "Your dog portrait print has shipped",
                "Your print has shipped",
                f"Your {size} dog portrait print is on the way.",
            )
        if email_kind == "on_hold":
            return (
                "Your dog portrait print needs review",
                "We are checking your print order",
                "Your print order is on hold while we review it. We will contact you if we need anything.",
            )
        return (
            "We need to fix your dog portrait print order",
            "We need to fix your print order",
            "Your print order could not be completed automatically. We will review it and contact you with next steps.",
        )

    @staticmethod
    def _provider_recipient(recipient: dict[str, Any]) -> dict[str, Any]:
        address = recipient.get("address") or {}
        return {
            "name": recipient.get("name") or "",
            "email": recipient.get("email") or "",
            "phone": recipient.get("phone") or "",
            "address1": address.get("line1") or "",
            "address2": address.get("line2") or "",
            "city": address.get("city") or "",
            "state_code": address.get("state") or "",
            "country_code": address.get("country") or "US",
            "zip": address.get("postal_code") or "",
        }

    @classmethod
    def _normalize_shipping_rate(cls, rate: dict[str, Any]) -> dict[str, Any]:
        method_id = str(
            rate.get("id")
            or rate.get("shipping")
            or rate.get("shipping_method")
            or rate.get("name")
            or rate.get("shipping_method_name")
            or ""
        ).strip()
        raw_name = str(rate.get("name") or rate.get("shipping_method_name") or method_id or "Shipping").strip()
        name, embedded_eta = cls._split_embedded_delivery(raw_name)
        rate_cents = PrintfulClient.amount_to_cents(rate.get("rate", 0))
        currency = str(rate.get("currency") or "USD").upper()
        min_delivery_date = rate.get("min_delivery_date") or rate.get("minDeliveryDate")
        max_delivery_date = rate.get("max_delivery_date") or rate.get("maxDeliveryDate")
        min_delivery_days = rate.get("min_delivery_days") or rate.get("minDeliveryDays")
        max_delivery_days = rate.get("max_delivery_days") or rate.get("maxDeliveryDays")
        delivery_label = cls._delivery_label(
            min_delivery_date=min_delivery_date,
            max_delivery_date=max_delivery_date,
            min_delivery_days=min_delivery_days,
            max_delivery_days=max_delivery_days,
            fallback_label=embedded_eta,
        )
        rate_label = cls.format_amount_label(rate_cents)
        display_label = f"{name} · {rate_label} · {delivery_label}"
        return {
            "id": method_id,
            "name": name,
            "rate_cents": rate_cents,
            "rate_label": rate_label,
            "currency": currency,
            "min_delivery_date": min_delivery_date,
            "max_delivery_date": max_delivery_date,
            "min_delivery_days": min_delivery_days,
            "max_delivery_days": max_delivery_days,
            "delivery_label": delivery_label,
            "display_label": display_label,
        }

    @classmethod
    def _delivery_label(
        cls,
        *,
        min_delivery_date: Any,
        max_delivery_date: Any,
        min_delivery_days: Any,
        max_delivery_days: Any,
        fallback_label: str | None,
    ) -> str:
        if isinstance(min_delivery_date, str) and isinstance(max_delivery_date, str):
            formatted = cls._format_delivery_dates(min_delivery_date, max_delivery_date)
            if formatted:
                return f"arrives {formatted}"
        if min_delivery_days and max_delivery_days:
            if min_delivery_days == max_delivery_days:
                return f"arrives in {min_delivery_days} business days"
            return f"arrives in {min_delivery_days}-{max_delivery_days} business days"
        if fallback_label:
            return fallback_label
        return "ETA from Printful"

    @staticmethod
    def _split_embedded_delivery(name: str) -> tuple[str, str | None]:
        match = re.search(r"\s*\((?:estimated delivery:\s*)?(.+?)\)\s*$", name, flags=re.IGNORECASE)
        if not match:
            return name, None
        delivery_text = match.group(1).replace("\u2060", "").replace("\u2013", "-").strip()
        cleaned_name = name[: match.start()].strip() or name
        return cleaned_name, f"arrives {delivery_text}" if delivery_text else None

    @staticmethod
    def _default_shipping_rate(rates: list[dict[str, Any]]) -> dict[str, Any]:
        flat = next((rate for rate in rates if "flat" in rate["name"].lower()), None)
        if flat:
            return flat
        return min(rates, key=lambda rate: rate["rate_cents"])

    @staticmethod
    def _format_delivery_dates(min_delivery_date: str, max_delivery_date: str) -> str | None:
        try:
            start = date.fromisoformat(min_delivery_date)
            end = date.fromisoformat(max_delivery_date)
        except ValueError:
            return None
        if start == end:
            return f"{start.strftime('%b')} {start.day}"
        if start.month == end.month and start.year == end.year:
            return f"{start.strftime('%b')} {start.day}-{end.day}"
        return f"{start.strftime('%b')} {start.day}-{end.strftime('%b')} {end.day}"

    @staticmethod
    def _provider_order_id_from_event(event: dict[str, Any]) -> str | None:
        data = event.get("data")
        if isinstance(data, dict):
            if data.get("id"):
                return str(data["id"])
            order = data.get("order")
            if isinstance(order, dict) and order.get("id"):
                return str(order["id"])
            result = data.get("result")
            if isinstance(result, dict) and result.get("id"):
                return str(result["id"])
        result = event.get("result")
        if isinstance(result, dict) and result.get("id"):
            return str(result["id"])
        return None

    @staticmethod
    def _payload_from_event(event: dict[str, Any]) -> dict[str, Any]:
        data = event.get("data")
        if isinstance(data, dict):
            order = data.get("order")
            if isinstance(order, dict):
                payload = dict(order)
                if isinstance(data.get("shipment"), dict):
                    payload["shipments"] = [data["shipment"]]
                return payload
            return data
        return {}

    @staticmethod
    def _tracking_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
        shipments = payload.get("shipments")
        if isinstance(shipments, list) and shipments:
            shipment = shipments[0]
            if isinstance(shipment, dict):
                return {
                    "url": shipment.get("tracking_url"),
                    "number": shipment.get("tracking_number"),
                }
        tracking = payload.get("tracking")
        if isinstance(tracking, dict):
            return {
                "url": tracking.get("url"),
                "number": tracking.get("number"),
            }
        return {}

    @staticmethod
    def _status_from_event_type(event_type: str) -> str:
        normalized = event_type.strip().lower()
        if "package_shipped" in normalized or "shipped" in normalized:
            return "shipped"
        if "hold" in normalized:
            return "on_hold"
        if "fail" in normalized:
            return "failed"
        return ""

    @staticmethod
    def _map_provider_status(status_name: str) -> str:
        normalized = status_name.strip().lower().replace(" ", "_")
        if normalized in {"draft"}:
            return "draft"
        if normalized in {"archived"}:
            return "draft"
        if normalized in {"submitted", "pending"}:
            return "submitted"
        if normalized in {"inprocess", "in_production", "processing"}:
            return "in_production"
        if normalized in {"fulfilled", "shipped", "completed"}:
            return "shipped"
        if normalized in {"onhold", "on_hold"}:
            return "on_hold"
        if normalized in {"failed", "canceled", "cancelled"}:
            return "failed"
        return normalized or "submitted"

    @staticmethod
    def _error_message(exc: Exception) -> str:
        if isinstance(exc, (PrintfulError, PrintPrepError, ValueError)):
            return str(exc)
        return "Print ordering failed. Please contact support."

    @staticmethod
    def _looks_like_watermarked_key(key: str) -> bool:
        normalized_parts = [part.lower() for part in key.replace("\\", "/").split("/")]
        return any("watermark" in part or "share" == part for part in normalized_parts)

    @staticmethod
    def _is_duplicate_external_id_failure(message: str | None) -> bool:
        if not message:
            return False
        normalized = message.lower()
        return "external id" in normalized and "already exists" in normalized
