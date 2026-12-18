from __future__ import annotations

import logging
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Order, PreviewImage, PrintOrder, User
from app.observability import metric_event
from app.security import constant_time_equal, create_order_access_token, sign_value
from app.services.auth import AuthService
from app.services.preview import PreviewService
from app.services.print_catalog import HD_PRICE_AMOUNT_CENTS, get_print_option
from app.services.print_service import PrintService
from app.services.sale_notifications import SaleNotificationService
from app.services.serialization import serialized
from app.services.stripe_catalog import configured_stripe_id, parse_stripe_id_map

logger = logging.getLogger(__name__)


class BillingService:
    def create_hd_checkout(
        self,
        db: Session,
        *,
        preview_image_id: str,
        user_id: str | None = None,
    ) -> Order:
        preview = db.get(PreviewImage, preview_image_id)
        if preview is None:
            raise ValueError("Preview image not found.")
        if preview.render_status != "ready":
            raise ValueError("Preview image is not ready yet.")
        user = db.get(User, user_id) if user_id else None
        if user_id and user is None:
            raise ValueError("User not found.")
        upload_id = preview.preview_set.upload_id
        order = Order(
            user_id=user.id if user else None,
            upload_id=upload_id,
            preview_image_id=preview.id,
            product_type="digital",
            payment_status="pending",
            render_status="not_started",
            customer_email=user.email if user else None,
        )
        db.add(order)
        db.flush()
        if settings.checkout_mode == "free":
            if order.user_id is None:
                user = AuthService.get_or_create_user(db, f"{order.id}@guest.dog-portrait.local")
                order.user_id = user.id
                order.customer_email = user.email
                if preview.preview_set.upload.user_id is None:
                    preview.preview_set.upload.user_id = user.id
            order.payment_status = "paid"
            order.checkout_url = (
                f"{settings.web_base_url}/order-success/{order.id}?access_token={create_order_access_token(order.id)}"
            )
        elif settings.checkout_mode == "dev_stripe" and settings.app_env != "production":
            return_token = secrets.token_urlsafe(32)
            order.checkout_return_token_hash = self._checkout_return_token_hash(return_token)
            order.stripe_session_id = f"cs_dev_{order.id}"
            order.checkout_url = f"{settings.api_base_url}/api/checkout/dev/{order.id}?token={return_token}"
        elif settings.stripe_secret_key and settings.stripe_hd_price_id:
            import stripe

            stripe.api_key = settings.stripe_secret_key
            return_token = secrets.token_urlsafe(32)
            order.checkout_return_token_hash = self._checkout_return_token_hash(return_token)
            metadata = {
                "order_id": order.id,
                "upload_id": upload_id,
                "preview_image_id": preview.id,
                "product_type": "digital_hd",
            }
            session = stripe.checkout.Session.create(
                mode="payment",
                line_items=[{"price": settings.stripe_hd_price_id, "quantity": 1}],
                allow_promotion_codes=True,
                success_url=(
                    f"{settings.web_base_url}/api/checkout/return"
                    f"?order_id={order.id}&session_id={{CHECKOUT_SESSION_ID}}&token={return_token}"
                ),
                cancel_url=f"{settings.web_base_url}/?checkout=cancelled&order_id={order.id}",
                metadata=metadata,
                payment_intent_data={"metadata": metadata},
                client_reference_id=order.id,
                idempotency_key=order.id,
            )
            order.stripe_session_id = session.id
            order.checkout_url = session.url
        else:
            if settings.app_env == "production":
                raise RuntimeError("Stripe checkout is not configured for production.")
            if order.user_id is None:
                user = AuthService.get_or_create_user(db, f"{order.id}@guest.dog-portrait.local")
                order.user_id = user.id
                order.customer_email = user.email
                if preview.preview_set.upload.user_id is None:
                    preview.preview_set.upload.user_id = user.id
            order.payment_status = "paid"
            order.checkout_url = (
                f"{settings.web_base_url}/order-success/{order.id}?access_token={create_order_access_token(order.id)}"
            )
        db.commit()
        metric_event(
            db,
            "checkout_started",
            entity_type="order",
            entity_id=order.id,
            payload={
                "amount_cents": HD_PRICE_AMOUNT_CENTS,
                "currency": "usd",
                "price_label": getattr(settings, "hd_price_label", "$9.99"),
                "product_type": "digital_hd",
                "stripe_price_id": getattr(settings, "stripe_hd_price_id", None) or "",
            },
        )
        if order.payment_status == "paid":
            metric_event(
                db,
                "checkout_paid",
                entity_type="order",
                entity_id=order.id,
                payload=self._digital_checkout_metric_payload(),
            )
        db.commit()
        return order

    def create_print_checkout(
        self,
        db: Session,
        *,
        order_id: str,
        user_id: str,
        sku: str,
        recipient: dict[str, Any] | None = None,
        shipping_rate_id: str | None = None,
    ) -> PrintOrder:
        order, print_order, option = PrintService().create_checkout_record(
            db,
            order_id=order_id,
            user_id=user_id,
            sku=sku,
            recipient=recipient,
            shipping_rate_id=shipping_rate_id,
        )
        if print_order.checkout_url:
            return print_order

        return self._create_print_checkout_session(db, order=order, print_order=print_order, option=option)

    def create_print_package_checkout(
        self,
        db: Session,
        *,
        preview_image_id: str,
        sku: str,
        user_id: str | None = None,
        recipient: dict[str, Any] | None = None,
        shipping_rate_id: str | None = None,
    ) -> PrintOrder:
        order, print_order, option = PrintService().create_package_checkout_record(
            db,
            preview_image_id=preview_image_id,
            sku=sku,
            user_id=user_id,
            recipient=recipient,
            shipping_rate_id=shipping_rate_id,
        )
        if print_order.checkout_url:
            return print_order

        return self._create_print_checkout_session(db, order=order, print_order=print_order, option=option)

    def _create_print_checkout_session(
        self,
        db: Session,
        *,
        order: Order,
        print_order: PrintOrder,
        option,
    ) -> PrintOrder:
        if settings.checkout_mode == "free":
            if order.payment_status != "paid":
                if order.user_id is None:
                    user = AuthService.get_or_create_user(db, f"{order.id}@guest.dog-portrait.local")
                    order.user_id = user.id
                    order.customer_email = user.email
                    if order.upload.user_id is None:
                        order.upload.user_id = user.id
                order.payment_status = "paid"
            print_order.payment_status = "paid"
            print_order.checkout_url = (
                f"{settings.web_base_url}/order-success/{order.id}?print_order_id={print_order.id}&access_token={create_order_access_token(order.id)}"
            )
        elif settings.checkout_mode == "dev_stripe" and settings.app_env != "production":
            return_token = secrets.token_urlsafe(32)
            print_order.checkout_return_token_hash = self._checkout_return_token_hash(return_token)
            print_order.stripe_session_id = f"cs_dev_print_{print_order.id}"
            if order.product_type == "print_package":
                order.stripe_session_id = print_order.stripe_session_id
            print_order.checkout_url = (
                f"{settings.api_base_url}/api/checkout/dev/print/{print_order.id}?token={return_token}"
            )
        elif settings.stripe_secret_key:
            import stripe

            stripe.api_key = settings.stripe_secret_key
            return_token = secrets.token_urlsafe(32)
            print_order.checkout_return_token_hash = self._checkout_return_token_hash(return_token)
            metadata = {
                "product_type": "print_package" if order.product_type == "print_package" else "print_poster",
                "order_id": order.id,
                "print_order_id": print_order.id,
                "print_sku": option.sku,
            }
            product_name = f"{option.title} {option.size_label}"
            if order.product_type == "print_package":
                product_name = f"{product_name} + HD Digital"
            product_type = metadata["product_type"]
            price_id = self._stripe_print_price_id_for(option.sku, product_type=product_type)
            if product_type == "print_package" and price_id:
                line_items = [{"price": price_id, "quantity": 1}]
            else:
                price_data = {
                    "currency": "usd",
                    "unit_amount": print_order.charged_amount_cents,
                }
                product_id = self._stripe_print_product_id_for(option.sku, product_type=product_type)
                if product_id:
                    price_data["product"] = product_id
                else:
                    price_data["product_data"] = {"name": product_name}
                line_items = [{"price_data": price_data, "quantity": 1}]
            session_kwargs = {
                "mode": "payment",
                "line_items": line_items,
                "allow_promotion_codes": True,
                "success_url": (
                    f"{settings.api_base_url}/api/checkout/print/return"
                    f"?order_id={order.id}&print_order_id={print_order.id}"
                    f"&session_id={{CHECKOUT_SESSION_ID}}&token={return_token}"
                ),
                "cancel_url": (
                    f"{settings.web_base_url}/?checkout=cancelled&order_id={order.id}"
                    if order.product_type == "print_package"
                    else f"{settings.web_base_url}/order-success/{order.id}?print_checkout=cancelled"
                ),
                "metadata": metadata,
                "payment_intent_data": {"metadata": metadata},
                "client_reference_id": print_order.id,
                "idempotency_key": print_order.id,
            }
            recipient_email = (print_order.recipient_json or {}).get("email")
            if isinstance(recipient_email, str) and recipient_email:
                session_kwargs["customer_email"] = recipient_email
            session_kwargs["shipping_address_collection"] = {"allowed_countries": ["US"]}
            session = stripe.checkout.Session.create(
                **session_kwargs,
            )
            print_order.stripe_session_id = session.id
            if order.product_type == "print_package":
                order.stripe_session_id = session.id
            print_order.checkout_url = session.url
        else:
            raise RuntimeError("Stripe checkout is not configured for print orders.")

        db.commit()
        if print_order.payment_status == "paid":
            metric_event(db, "print_checkout_paid", entity_type="print_order", entity_id=print_order.id)
        return print_order

    def dev_checkout_order(self, db: Session, *, order_id: str, token: str) -> Order:
        self._require_dev_checkout()
        order = db.get(Order, order_id)
        if order is None:
            raise ValueError("Order not found.")
        if not order.stripe_session_id or not order.stripe_session_id.startswith("cs_dev_"):
            raise ValueError("Order is not a local dev checkout.")
        if not order.checkout_return_token_hash or not constant_time_equal(
            order.checkout_return_token_hash,
            self._checkout_return_token_hash(token),
        ):
            raise ValueError("Checkout return token is invalid.")
        return order

    def complete_dev_checkout(
        self,
        db: Session,
        *,
        order_id: str,
        token: str,
        email: str,
        outcome: str = "paid",
    ) -> tuple[Order, User]:
        order = self.dev_checkout_order(db, order_id=order_id, token=token)
        normalized_outcome = outcome.strip().lower()
        if normalized_outcome not in {"paid", "promo"}:
            raise ValueError("Unsupported local checkout outcome.")
        user = self._link_order_customer_from_stripe_session(db, order, {"customer_email": email})
        order.checkout_return_token_hash = None
        session = {
            "id": order.stripe_session_id,
            "client_reference_id": order.id,
            "metadata": {"order_id": order.id},
            "payment_status": "no_payment_required" if normalized_outcome == "promo" else "paid",
            "status": "complete",
            "amount_total": 0 if normalized_outcome == "promo" else HD_PRICE_AMOUNT_CENTS,
            "customer_details": {"email": email},
        }
        paid_order = self._mark_order_paid_from_stripe_session(db, session) or order
        return paid_order, user

    def fail_dev_checkout(self, db: Session, *, order_id: str, token: str, email: str | None = None) -> Order:
        order = self.dev_checkout_order(db, order_id=order_id, token=token)
        if email:
            self._link_order_customer_from_stripe_session(db, order, {"customer_email": email})
        order.checkout_return_token_hash = None
        db.commit()
        self._mark_order_failed_and_cleanup(db, order)
        return order

    def dev_print_checkout_order(self, db: Session, *, print_order_id: str, token: str) -> PrintOrder:
        self._require_dev_checkout()
        print_order = db.get(PrintOrder, print_order_id)
        if print_order is None:
            raise ValueError("Print order not found.")
        if not print_order.stripe_session_id or not print_order.stripe_session_id.startswith("cs_dev_print_"):
            raise ValueError("Print order is not a local dev checkout.")
        if not print_order.checkout_return_token_hash or not constant_time_equal(
            print_order.checkout_return_token_hash,
            self._checkout_return_token_hash(token),
        ):
            raise ValueError("Checkout return token is invalid.")
        return print_order

    def complete_dev_print_checkout(
        self,
        db: Session,
        *,
        print_order_id: str,
        token: str,
        email: str,
        recipient: dict[str, Any],
    ) -> tuple[Order, PrintOrder]:
        print_order = self.dev_print_checkout_order(db, print_order_id=print_order_id, token=token)
        print_order.checkout_return_token_hash = None
        print_order.recipient_json = recipient
        print_order.shipping_country = (
            (recipient.get("address") or {}).get("country")
            if isinstance(recipient.get("address"), dict)
            else recipient.get("country")
        )
        session = {
            "id": print_order.stripe_session_id,
            "client_reference_id": print_order.id,
            "metadata": {"print_order_id": print_order.id, "order_id": print_order.order_id},
            "payment_status": "paid",
            "status": "complete",
            "amount_total": print_order.charged_amount_cents,
            "customer_details": {"email": email},
            "shipping_details": recipient,
        }
        paid_print_order = self._mark_print_order_paid_from_stripe_session(db, session) or print_order
        return paid_print_order.order, paid_print_order

    def fail_dev_print_checkout(self, db: Session, *, print_order_id: str, token: str) -> PrintOrder:
        print_order = self.dev_print_checkout_order(db, print_order_id=print_order_id, token=token)
        print_order.checkout_return_token_hash = None
        db.commit()
        self._mark_print_order_failed(db, print_order)
        return print_order

    def parse_stripe_event(self, payload: bytes, signature: str | None) -> dict:
        if settings.stripe_webhook_secret:
            import stripe

            return self._stripe_object_payload(
                stripe.Webhook.construct_event(payload, signature, settings.stripe_webhook_secret)
            )
        if settings.app_env == "production":
            raise ValueError("Stripe webhook signature verification is not configured for production.")
        import json

        return json.loads(payload.decode())

    def apply_stripe_event(self, db: Session, event: dict) -> tuple[str, Order | PrintOrder] | None:
        event_type = event.get("type")
        if event_type not in {
            "checkout.session.completed",
            "checkout.session.async_payment_succeeded",
            "checkout.session.async_payment_failed",
            "checkout.session.expired",
        }:
            return None
        session = self._stripe_session_payload(event.get("data", {}).get("object", {}))
        print_order = self._print_order_for_stripe_session(db, session)
        if print_order is not None:
            if event_type in {"checkout.session.async_payment_failed", "checkout.session.expired"}:
                self._mark_print_order_failed(db, print_order)
                return None
            if not self._stripe_session_is_fulfilled(session):
                return None
            paid_print_order = self._mark_print_order_paid_from_stripe_session(db, session)
            return ("print_order", paid_print_order or print_order)

        order = self._order_for_stripe_session(db, session)
        if order is None:
            return None
        self._link_order_customer_from_stripe_session(db, order, session)

        if event_type in {"checkout.session.async_payment_failed", "checkout.session.expired"}:
            self._mark_order_failed_and_cleanup(db, order)
            return None

        if not self._stripe_session_is_fulfilled(session):
            return None

        paid_order = self._mark_order_paid_from_stripe_session(db, session)
        return ("order", paid_order or order)

    def complete_checkout_return(
        self,
        db: Session,
        *,
        order_id: str,
        session_id: str,
        token: str,
    ) -> tuple[Order, User]:
        order = db.get(Order, order_id)
        if order is None:
            raise ValueError("Order not found.")
        if not order.checkout_return_token_hash or not constant_time_equal(
            order.checkout_return_token_hash,
            self._checkout_return_token_hash(token),
        ):
            raise ValueError("Checkout return token is invalid.")

        session = self._retrieve_stripe_checkout_session(session_id)
        self._validate_session_for_order(order, session, session_id=session_id)
        user = self._link_order_customer_from_stripe_session(db, order, session)
        if user is None:
            raise ValueError("Stripe checkout did not include a customer email.")

        order.checkout_return_token_hash = None
        if self._stripe_session_is_fulfilled(session):
            order = self._mark_order_paid_from_stripe_session(db, session) or order
        elif session.get("status") == "expired" and order.payment_status != "paid":
            self._mark_order_failed_and_cleanup(db, order)
        else:
            db.commit()
        return order, user

    def complete_print_checkout_return(
        self,
        db: Session,
        *,
        order_id: str,
        print_order_id: str,
        session_id: str,
        token: str,
    ) -> tuple[Order, PrintOrder]:
        print_order = db.get(PrintOrder, print_order_id)
        if print_order is None or print_order.order_id != order_id:
            raise ValueError("Print order not found.")
        if not print_order.checkout_return_token_hash or not constant_time_equal(
            print_order.checkout_return_token_hash,
            self._checkout_return_token_hash(token),
        ):
            raise ValueError("Checkout return token is invalid.")

        session = self._retrieve_stripe_checkout_session(session_id)
        self._validate_print_session_for_order(print_order, session, session_id=session_id)
        print_order.checkout_return_token_hash = None
        if self._stripe_session_is_fulfilled(session):
            paid_print_order = self._mark_print_order_paid_from_stripe_session(db, session) or print_order
            return paid_print_order.order, paid_print_order
        if session.get("status") == "expired" and print_order.payment_status != "paid":
            self._mark_print_order_failed(db, print_order)
            return print_order.order, print_order
        db.commit()
        return print_order.order, print_order

    def reconcile_stripe_checkout_session(
        self,
        db: Session,
        *,
        order: Order,
        session_id: str | None = None,
    ) -> Order:
        stripe_session_id = session_id or order.stripe_session_id
        if not stripe_session_id or not settings.stripe_secret_key:
            return order
        if order.stripe_session_id and order.stripe_session_id != stripe_session_id:
            raise ValueError("Stripe session does not match order.")

        session = self._retrieve_stripe_checkout_session(stripe_session_id)
        self._validate_session_for_order(order, session, session_id=stripe_session_id)

        if not order.stripe_session_id:
            order.stripe_session_id = stripe_session_id
            db.commit()
        self._link_order_customer_from_stripe_session(db, order, session)
        if self._stripe_session_is_fulfilled(session):
            return self._mark_order_paid_from_stripe_session(db, session) or order
        if session.get("status") == "expired" and order.payment_status != "paid":
            self._mark_order_failed_and_cleanup(db, order)
        return order

    def expire_open_checkout_session(self, db: Session, *, order: Order) -> Order:
        if order.payment_status == "paid":
            return order
        stripe_session_id = order.stripe_session_id
        if stripe_session_id and settings.stripe_secret_key:
            session = self._retrieve_stripe_checkout_session(stripe_session_id)
            self._validate_session_for_order(order, session, session_id=stripe_session_id)
            if self._stripe_session_is_fulfilled(session):
                paid_order = self._mark_order_paid_from_stripe_session(db, session)
                return paid_order or order
            if session.get("status") == "open":
                import stripe

                stripe.api_key = settings.stripe_secret_key
                stripe.checkout.Session.expire(stripe_session_id)
        self._mark_order_failed_and_cleanup(db, order)
        return order

    def _mark_order_paid_from_stripe_session(self, db: Session, session: dict) -> Order | None:
        order = self._order_for_stripe_session(db, session)
        if order is None:
            return None
        already_paid = order.payment_status == "paid"
        order.payment_status = "paid"
        order.speculative_render_expires_at = None
        if not already_paid:
            metric_event(
                db,
                "checkout_paid",
                entity_type="order",
                entity_id=order.id,
                payload=self._digital_checkout_metric_payload(session),
            )
        db.commit()
        if not already_paid:
            try:
                SaleNotificationService().send_order_sale(db, order, session=session)
            except Exception:
                logger.exception("sale_notification_unhandled_failure", extra={"order_id": order.id})
                db.rollback()
        return order

    def _mark_print_order_paid_from_stripe_session(self, db: Session, session: dict) -> PrintOrder | None:
        with serialized(db, f"payment-print:{session.get('id')}") as locked:
            result = self._apply_print_payment(locked, session)
            if result is not None:
                _parent = result.order  # Load parent for callers after the pinned session closes.
            return result

    def _apply_print_payment(self, db: Session, session: dict) -> PrintOrder | None:
        print_order = self._print_order_for_stripe_session(db, session)
        if print_order is None:
            return None
        order = print_order.order
        if order is not None and order.payment_status != "paid":
            self._link_order_customer_from_stripe_session(db, order, session)
            already_order_paid = order.payment_status == "paid"
            order.payment_status = "paid"
            order.speculative_render_expires_at = None
            if not already_order_paid:
                metric_event(
                    db,
                    "checkout_paid",
                    entity_type="order",
                    entity_id=order.id,
                    payload=self._print_checkout_metric_payload(print_order, session),
                )
        already_paid = print_order.payment_status == "paid"
        print_order.payment_status = "paid"
        if not already_paid:
            print_order.status = "preparing_asset"
        shipping_details = self._shipping_details_from_session(session)
        if isinstance(shipping_details, dict):
            raw_customer_details = session.get("customer_details")
            customer_details = raw_customer_details if isinstance(raw_customer_details, dict) else {}
            recipient = dict(shipping_details)
            email = self._customer_email_from_session(session)
            if email:
                recipient["email"] = email
            phone = customer_details.get("phone") if isinstance(customer_details, dict) else None
            if phone:
                recipient["phone"] = phone
            print_order.recipient_json = recipient
            address = shipping_details.get("address")
            if isinstance(address, dict):
                print_order.shipping_country = address.get("country")
            try:
                PrintService().apply_default_shipping_rate_if_needed(print_order, get_print_option(print_order.sku))
            except Exception:
                metric_event(
                    db,
                    "print_shipping_eta_lookup_failed",
                    entity_type="print_order",
                    entity_id=print_order.id,
                )
        if not already_paid:
            metric_event(
                db,
                "print_checkout_paid",
                entity_type="print_order",
                entity_id=print_order.id,
                payload=self._print_checkout_metric_payload(print_order, session),
            )
        db.commit()
        if not already_paid:
            try:
                SaleNotificationService().send_print_sale(db, print_order, session=session)
            except Exception:
                logger.exception(
                    "sale_notification_unhandled_failure",
                    extra={"print_order_id": print_order.id, "order_id": print_order.order_id},
                )
                db.rollback()
        return print_order

    def _mark_order_failed_and_cleanup(self, db: Session, order: Order) -> None:
        if order.payment_status == "paid":
            return
        order.payment_status = "failed"
        metric_event(db, "checkout_failed", entity_type="order", entity_id=order.id)
        db.commit()
        PreviewService().cleanup_unpaid_speculative_final(db, order.id, force=True)

    def _mark_print_order_failed(self, db: Session, print_order: PrintOrder) -> None:
        if print_order.payment_status == "paid":
            return
        print_order.payment_status = "failed"
        print_order.status = "failed"
        metric_event(db, "print_checkout_failed", entity_type="print_order", entity_id=print_order.id)
        db.commit()

    def _retrieve_stripe_checkout_session(self, session_id: str) -> dict:
        if not settings.stripe_secret_key:
            raise ValueError("Stripe checkout is not configured.")
        import stripe

        stripe.api_key = settings.stripe_secret_key
        return self._stripe_session_payload(stripe.checkout.Session.retrieve(session_id))

    def _validate_session_for_order(self, order: Order, session: dict, *, session_id: str) -> None:
        if session.get("id") != session_id or order.stripe_session_id != session_id:
            raise ValueError("Stripe session does not match order.")
        session_order_id = (session.get("metadata") or {}).get("order_id") or session.get("client_reference_id")
        if session_order_id and session_order_id != order.id:
            raise ValueError("Stripe session does not match order.")

    def _validate_print_session_for_order(self, print_order: PrintOrder, session: dict, *, session_id: str) -> None:
        if session.get("id") != session_id or print_order.stripe_session_id != session_id:
            raise ValueError("Stripe session does not match print order.")
        metadata = session.get("metadata") or {}
        session_print_order_id = metadata.get("print_order_id") or session.get("client_reference_id")
        if session_print_order_id and session_print_order_id != print_order.id:
            raise ValueError("Stripe session does not match print order.")
        session_order_id = metadata.get("order_id")
        if session_order_id and session_order_id != print_order.order_id:
            raise ValueError("Stripe session does not match parent order.")

    def _link_order_customer_from_stripe_session(
        self,
        db: Session,
        order: Order,
        session: dict,
    ) -> User | None:
        email = self._customer_email_from_session(session)
        if not email:
            return order.user
        # A receipt address never changes a verified purchaser's ownership.
        user = order.user or AuthService.get_or_create_user(db, email)
        if order.user_id is None:
            order.user = user
            order.user_id = user.id
        order.customer_email = email
        if order.upload.user_id is None:
            order.upload.user_id = user.id
        db.commit()
        return user

    def _order_for_stripe_session(self, db: Session, session: dict) -> Order | None:
        metadata = session.get("metadata") or {}
        if metadata.get("print_order_id"):
            return None
        order_id = (session.get("metadata") or {}).get("order_id") or session.get("client_reference_id")
        order = db.get(Order, order_id) if order_id else None
        if order is None and session.get("id"):
            order = db.scalars(select(Order).where(Order.stripe_session_id == session["id"])).first()
        return order

    def _print_order_for_stripe_session(self, db: Session, session: dict) -> PrintOrder | None:
        metadata = session.get("metadata") or {}
        print_order_id = metadata.get("print_order_id") or session.get("client_reference_id")
        print_order = db.get(PrintOrder, print_order_id) if print_order_id else None
        if print_order is None and session.get("id"):
            print_order = db.scalars(select(PrintOrder).where(PrintOrder.stripe_session_id == session["id"])).first()
        return print_order

    @staticmethod
    def _stripe_session_is_fulfilled(session: dict) -> bool:
        if session.get("payment_status") == "paid":
            return True
        if session.get("payment_status") != "no_payment_required" or session.get("status") != "complete":
            return False
        try:
            return int(session.get("amount_total") or 0) == 0
        except (TypeError, ValueError):
            return False

    @staticmethod
    def _customer_email_from_session(session: dict) -> str | None:
        customer_details = session.get("customer_details") or {}
        email = None
        if isinstance(customer_details, dict):
            email = customer_details.get("email")
        else:
            email = getattr(customer_details, "email", None)
        if not email:
            email = session.get("customer_email")
        return AuthService.normalize_email(email) if isinstance(email, str) and email.strip() else None

    @staticmethod
    def _checkout_return_token_hash(token: str) -> str:
        return sign_value(f"checkout-return:{token}")

    @classmethod
    def _stripe_print_product_id_for(cls, sku: str, *, product_type: str) -> str | None:
        return configured_stripe_id(
            getattr(settings, "stripe_print_product_ids", ""),
            sku,
            product_type=product_type,
            setting_name="STRIPE_PRINT_PRODUCT_IDS",
        )

    @classmethod
    def _stripe_print_price_id_for(cls, sku: str, *, product_type: str) -> str | None:
        return configured_stripe_id(
            getattr(settings, "stripe_print_price_ids", ""),
            sku,
            product_type=product_type,
            setting_name="STRIPE_PRINT_PRICE_IDS",
        )

    @staticmethod
    def _stripe_print_product_ids() -> dict[str, str]:
        return parse_stripe_id_map(
            getattr(settings, "stripe_print_product_ids", ""),
            setting_name="STRIPE_PRINT_PRODUCT_IDS",
        )

    @staticmethod
    def _digital_checkout_metric_payload(session: dict | None = None) -> dict[str, object]:
        session = session or {}
        amount_total = session.get("amount_total")
        return {
            "amount_cents": int(amount_total) if amount_total is not None else HD_PRICE_AMOUNT_CENTS,
            "currency": str(session.get("currency") or "usd").lower(),
            "price_label": getattr(settings, "hd_price_label", "$9.99"),
            "product_type": "digital_hd",
            "stripe_price_id": getattr(settings, "stripe_hd_price_id", None) or "",
        }

    @classmethod
    def _print_checkout_metric_payload(cls, print_order: PrintOrder, session: dict | None = None) -> dict[str, object]:
        session = session or {}
        product_type = "print_package" if print_order.order.product_type == "print_package" else "print_poster"
        amount_total = session.get("amount_total")
        return {
            "amount_cents": int(amount_total) if amount_total is not None else print_order.charged_amount_cents,
            "currency": str(session.get("currency") or "usd").lower(),
            "product_type": product_type,
            "sku": print_order.sku,
            "stripe_price_id": cls._stripe_print_price_id_for(print_order.sku, product_type=product_type) or "",
        }

    @staticmethod
    def _require_dev_checkout() -> None:
        if settings.app_env == "production" or settings.checkout_mode != "dev_stripe":
            raise ValueError("Local fake checkout is only available with CHECKOUT_MODE=dev_stripe outside production.")

    @staticmethod
    def _stripe_session_payload(session: Any) -> dict:
        payload = BillingService._stripe_object_payload(session)
        if payload is not None:
            return payload
        return {
            key: getattr(session, key)
            for key in (
                "id",
                "metadata",
                "client_reference_id",
                "payment_status",
                "status",
                "amount_total",
                "collected_information",
                "customer_details",
                "customer_email",
                "shipping_details",
            )
            if hasattr(session, key)
        }

    @staticmethod
    def _shipping_details_from_session(session: dict) -> dict | None:
        shipping_details = session.get("shipping_details")
        if isinstance(shipping_details, dict):
            return shipping_details

        collected_information = session.get("collected_information")
        if isinstance(collected_information, dict):
            shipping_details = collected_information.get("shipping_details")
            if isinstance(shipping_details, dict):
                return shipping_details

        customer_details = session.get("customer_details")
        if isinstance(customer_details, dict):
            address = customer_details.get("address")
            if isinstance(address, dict):
                return {
                    "name": customer_details.get("name") or customer_details.get("individual_name") or "",
                    "address": address,
                }
        return None

    @staticmethod
    def _stripe_object_payload(value: Any) -> dict | None:
        if isinstance(value, dict):
            return value
        if hasattr(value, "to_dict_recursive"):
            return value.to_dict_recursive()
        if hasattr(value, "_to_dict_recursive"):
            return value._to_dict_recursive()
        if hasattr(value, "to_dict"):
            return value.to_dict()
        return None
