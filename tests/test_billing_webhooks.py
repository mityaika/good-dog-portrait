from __future__ import annotations

import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.routes.webhooks as webhook_routes
from app.database import get_db
from app.main import app
from app.models import AuditLog, Base, FinalRender, Order, PreviewImage, PreviewSet, Upload, User
from app.security import create_order_access_token
from app.services.billing import BillingService
from app.services.storage import StorageService
from app.services.webhook_receipts import WebhookReceipts


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _preview_fixture(db):
    user = User(email="person@example.com")
    upload = Upload(source_path="uploads/original.jpg", validation_status="accepted", validation_payload={})
    preview_set = PreviewSet(upload=upload, selected_style="renaissance_noble", presentation="neutral")
    preview_image = PreviewImage(
        preview_set=preview_set,
        style_key="renaissance_noble",
        slot_index=0,
        image_path="previews/source.jpg",
        watermarked_path="previews/watermarked.jpg",
    )
    db.add_all([user, upload, preview_set, preview_image])
    db.commit()
    return user, preview_image


def test_webhook_idempotency() -> None:
    Session = _session_factory()
    event = {"id": "evt_test", "type": "checkout.session.completed", "data": {"object": {}}}
    with Session() as db:
        receipts = WebhookReceipts()
        claim = receipts.claim(db, "stripe", event)
        assert claim
        receipts.complete(db, claim)
        assert receipts.claim(db, "stripe", event) is None


def test_stripe_webhook_returns_retryable_error_when_final_dispatch_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(app_env="development", stripe_webhook_secret=None),
    )
    Session = _session_factory()

    class FailingFinalRenderDispatcher:
        def start_for_paid_order(self, db, order):
            raise RuntimeError("broker unavailable")

    monkeypatch.setattr(webhook_routes, "FinalRenderDispatcher", FailingFinalRenderDispatcher)

    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = Order(
            user=user,
            upload=preview_image.preview_set.upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="pending",
            render_status="not_started",
            stripe_session_id="cs_test_dispatch_failure",
        )
        db.add(order)
        db.commit()

        event = {
            "id": "evt_dispatch_failure",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_dispatch_failure",
                    "client_reference_id": order.id,
                    "metadata": {"order_id": order.id},
                    "payment_status": "paid",
                    "status": "complete",
                    "amount_total": 0,
                    "customer_details": {"email": "Buyer@example.com"},
                }
            },
        }

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post("/api/webhooks/stripe", json=event)
        finally:
            app.dependency_overrides.clear()

        db.refresh(order)

    assert response.status_code == 503
    assert order.payment_status == "paid"
    assert order.customer_email == "buyer@example.com"


def test_failed_stripe_webhook_redelivery_reprocesses_order_and_dispatches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(app_env="development", stripe_webhook_secret=None),
    )
    Session = _session_factory()
    dispatched_orders: list[str] = []

    class RecordingFinalRenderDispatcher:
        def start_for_paid_order(self, db, order):
            dispatched_orders.append(order.id)

    monkeypatch.setattr(webhook_routes, "FinalRenderDispatcher", RecordingFinalRenderDispatcher)

    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = Order(
            user=user,
            upload=preview_image.preview_set.upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="pending",
            render_status="not_started",
            stripe_session_id="cs_test_duplicate_recovery",
        )
        db.add(order)
        db.commit()

        event = {
            "id": "evt_duplicate_recovery",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_duplicate_recovery",
                    "client_reference_id": order.id,
                    "metadata": {"order_id": order.id},
                    "payment_status": "paid",
                    "status": "complete",
                    "amount_total": 999,
                    "customer_details": {"email": "Retry@example.com"},
                }
            },
        }
        receipts = WebhookReceipts()
        claim = receipts.claim(db, "stripe", event)
        receipts.fail(db, claim, RuntimeError("simulated interrupted delivery"))

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post("/api/webhooks/stripe", json=event)
        finally:
            app.dependency_overrides.clear()

        db.refresh(order)

    assert response.status_code == 200
    assert response.json() == {"status": "processed"}
    assert order.payment_status == "paid"
    assert order.customer_email == "retry@example.com"
    assert dispatched_orders == [order.id]


def test_verified_stripe_webhook_returns_retryable_error_when_apply_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = {
        "id": "evt_apply_failure",
        "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_apply_failure", "payment_status": "paid"}},
    }

    class FailingBillingService(BillingService):
        def parse_stripe_event(self, payload: bytes, signature: str | None) -> dict:
            return event

        def record_webhook(self, db, *, provider: str, event: dict) -> bool:
            return True

        def apply_stripe_event(self, db, event: dict):
            raise RuntimeError("bad order state")

    monkeypatch.setattr(webhook_routes, "BillingService", FailingBillingService)

    Session = _session_factory()
    with Session() as db:
        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post("/api/webhooks/stripe", json=event, headers={"stripe-signature": "sig"})
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"


def test_verified_stripe_webhook_returns_retryable_error_when_recording_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = {
        "id": "evt_record_failure",
        "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_record_failure", "payment_status": "paid"}},
    }

    class FailingBillingService(BillingService):
        def parse_stripe_event(self, payload: bytes, signature: str | None) -> dict:
            return event



    monkeypatch.setattr(webhook_routes, "BillingService", FailingBillingService)

    def fail_claim(*args, **kwargs):
        raise RuntimeError("database unavailable")
    monkeypatch.setattr(WebhookReceipts, "claim", fail_claim)
    Session = _session_factory()
    with Session() as db:
        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post("/api/webhooks/stripe", json=event, headers={"stripe-signature": "sig"})
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"


def test_production_checkout_does_not_auto_mark_paid_without_stripe(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()

    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key=None,
            stripe_hd_price_id=None,
            stripe_webhook_secret=None,
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        user, preview_image = _preview_fixture(db)

        with pytest.raises(RuntimeError, match="Stripe checkout is not configured"):
            BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)


def test_production_free_checkout_marks_order_paid(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()

    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            stripe_secret_key=None,
            stripe_hd_price_id=None,
            stripe_webhook_secret=None,
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        user, preview_image = _preview_fixture(db)

        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)

        assert order.payment_status == "paid"
        assert order.checkout_url == f"https://portrait.example.com/order-success/{order.id}?access_token={create_order_access_token(order.id)}"


def test_production_stripe_webhook_requires_signature_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(app_env="production", stripe_webhook_secret=None),
    )

    with pytest.raises(ValueError, match="signature verification"):
        BillingService().parse_stripe_event(b'{"id":"evt_test"}', signature=None)


def test_stripe_webhook_parser_normalizes_stripe_objects(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeStripeEvent:
        def to_dict_recursive(self):
            return {
                "id": "evt_stripe_object",
                "type": "checkout.session.completed",
                "data": {"object": {"id": "cs_stripe_object", "payment_status": "paid"}},
            }

    class FakeWebhook:
        @staticmethod
        def construct_event(payload, signature, secret):
            assert payload == b"payload"
            assert signature == "sig"
            assert secret == "whsec_test"
            return FakeStripeEvent()

    monkeypatch.setitem(sys.modules, "stripe", SimpleNamespace(Webhook=FakeWebhook))
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(app_env="production", stripe_webhook_secret="whsec_test"),
    )

    event = BillingService().parse_stripe_event(b"payload", signature="sig")

    assert event == {
        "id": "evt_stripe_object",
        "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_stripe_object", "payment_status": "paid"}},
    }
    assert event.get("id") == "evt_stripe_object"


def test_stripe_webhook_parser_normalizes_legacy_private_stripe_objects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeStripeEvent:
        def _to_dict_recursive(self):
            return {
                "id": "evt_private_stripe_object",
                "type": "checkout.session.completed",
                "data": {"object": {"id": "cs_private_stripe_object", "payment_status": "paid"}},
            }

    class FakeWebhook:
        @staticmethod
        def construct_event(payload, signature, secret):
            return FakeStripeEvent()

    monkeypatch.setitem(sys.modules, "stripe", SimpleNamespace(Webhook=FakeWebhook))
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(app_env="production", stripe_webhook_secret="whsec_test"),
    )

    event = BillingService().parse_stripe_event(b"payload", signature="sig")

    assert event["id"] == "evt_private_stripe_object"
    assert event["data"]["object"]["id"] == "cs_private_stripe_object"


def test_stripe_checkout_session_keeps_order_pending_and_passes_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_test_123", url="https://checkout.stripe.com/c/test")

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_hd_999",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)

    with Session() as db:
        checkout_event = db.query(AuditLog).filter(AuditLog.event_name == "checkout_started").one()
        assert checkout_event.payload == {
            "amount_cents": 999,
            "currency": "usd",
            "price_label": "$9.99",
            "product_type": "digital_hd",
            "stripe_price_id": "price_hd_999",
        }

    assert order.payment_status == "pending"
    assert order.user_id == user.id
    assert order.stripe_session_id == "cs_test_123"
    assert order.checkout_return_token_hash
    assert order.checkout_url == "https://checkout.stripe.com/c/test"
    assert fake_stripe.api_key == "sk_live_test"
    session_args = created_sessions[0]
    assert session_args["mode"] == "payment"
    assert session_args["line_items"] == [{"price": "price_hd_999", "quantity": 1}]
    assert session_args["allow_promotion_codes"] is True
    assert "customer_email" not in session_args
    assert session_args["payment_intent_data"] == {"metadata": session_args["metadata"]}
    assert session_args["client_reference_id"] == order.id
    assert session_args["metadata"]["order_id"] == order.id
    assert session_args["metadata"]["product_type"] == "digital_hd"
    assert session_args["success_url"].startswith(
        f"https://portrait.example.com/api/checkout/return?order_id={order.id}&session_id={{CHECKOUT_SESSION_ID}}&token="
    )
    assert session_args["cancel_url"] == f"https://portrait.example.com/?checkout=cancelled&order_id={order.id}"


def test_guest_stripe_checkout_does_not_require_existing_user(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_test_guest", url="https://checkout.stripe.com/c/guest")

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_hd_999",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        _user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, preview_image_id=preview_image.id)

    assert order.user_id is None
    assert order.customer_email is None
    assert order.payment_status == "pending"
    assert created_sessions[0]["success_url"].startswith("https://portrait.example.com/api/checkout/return")


def test_stripe_webhook_marks_paid_only_after_paid_payment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_test_123"
        db.commit()

        unpaid_event = {
            "id": "evt_unpaid",
            "type": "checkout.session.completed",
            "data": {"object": {"id": "cs_test_123", "client_reference_id": order.id, "payment_status": "unpaid"}},
        }
        paid_event = {
            "id": "evt_paid",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_123",
                    "client_reference_id": order.id,
                    "payment_status": "paid",
                    "customer_details": {"email": "PaidPerson@example.com"},
                }
            },
        }

        assert BillingService().apply_stripe_event(db, unpaid_event) is None
        assert db.get(type(order), order.id).payment_status == "pending"
        paid_order = BillingService().apply_stripe_event(db, paid_event)
        assert paid_order is not None
        reloaded = db.get(type(order), order.id)
        assert reloaded.payment_status == "paid"
        assert reloaded.customer_email == "paidperson@example.com"
        assert reloaded.user.email == "person@example.com"


def test_paid_stripe_webhook_sends_sale_notification_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")
    sent: list[dict[str, object]] = []

    class EmailService:
        def send_sale_notification(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.sale_notifications.EmailService", EmailService)

    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_sale_once"
        db.commit()

        paid_event = {
            "id": "evt_sale_once",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_sale_once",
                    "client_reference_id": order.id,
                    "metadata": {"order_id": order.id},
                    "payment_status": "paid",
                    "status": "complete",
                    "amount_total": 999,
                    "currency": "usd",
                    "customer_details": {"email": "Buyer@example.com"},
                }
            },
        }

        paid_order = BillingService().apply_stripe_event(db, paid_event)
        BillingService().apply_stripe_event(db, paid_event)
        db.refresh(order)

        assert paid_order == ("order", order)
        assert order.payment_status == "paid"
        assert len(sent) == 1
        alert = sent[0]
        assert alert["recipients"] == ["owner@example.com"]
        assert alert["subject"] == "[Good Dog Portrait] New sale: HD digital - $9.99"
        details = alert["details"]
        assert details["order_id"] == order.id
        assert details["product_type"] == "digital_hd"
        assert details["amount_cents"] == 999
        assert details["customer_email"] == "buyer@example.com"
        assert details["style_key"] == "renaissance_noble"
        assert "access_token" not in details
        assert db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_sent").count() == 1


def test_stripe_webhook_accepts_completed_no_payment_required_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")
    sent: list[dict[str, object]] = []

    class EmailService:
        def send_sale_notification(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.sale_notifications.EmailService", EmailService)

    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_test_100_off"
        db.commit()

        paid_event = {
            "id": "evt_no_payment_required",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_100_off",
                    "client_reference_id": order.id,
                    "payment_status": "no_payment_required",
                    "status": "complete",
                    "amount_total": 0,
                    "customer_details": {"email": "HundredOff@example.com"},
                }
            },
        }

        paid_order = BillingService().apply_stripe_event(db, paid_event)

        assert paid_order is not None
        reloaded = db.get(type(order), order.id)
        assert reloaded.payment_status == "paid"
        assert reloaded.customer_email == "hundredoff@example.com"
        assert reloaded.user.email == "person@example.com"
        assert len(sent) == 1
        assert sent[0]["subject"] == "[Good Dog Portrait] New sale: HD digital - $0.00"
        details = sent[0]["details"]
        assert details["payment_status"] == "no_payment_required"
        assert details["amount_cents"] == 0
        assert details["amount_label"] == "$0.00"


def test_stripe_webhook_rejects_nonzero_no_payment_required_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_test_invalid_100_off"
        db.commit()

        event = {
            "id": "evt_invalid_no_payment_required",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_test_invalid_100_off",
                    "client_reference_id": order.id,
                    "payment_status": "no_payment_required",
                    "status": "complete",
                    "amount_total": 999,
                    "customer_details": {"email": "InvalidPromo@example.com"},
                }
            },
        }

        assert BillingService().apply_stripe_event(db, event) is None
        reloaded = db.get(type(order), order.id)
        assert reloaded.payment_status == "pending"
        assert reloaded.customer_email == "invalidpromo@example.com"


def test_reconcile_paid_stripe_checkout_session_marks_order_paid(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    retrieved_sessions: list[str] = []

    class FakeCheckoutSession:
        @staticmethod
        def retrieve(session_id: str):
            retrieved_sessions.append(session_id)
            return {
                "id": session_id,
                "client_reference_id": order_id,
                "metadata": {"order_id": order_id},
                "payment_status": "paid",
                "status": "complete",
                "amount_total": 999,
            }

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            stripe_secret_key="sk_live_test",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_test_paid"
        db.commit()
        order_id = order.id

        paid_order = BillingService().reconcile_stripe_checkout_session(db, order=order)

        assert paid_order.payment_status == "paid"
        assert db.get(type(order), order.id).payment_status == "paid"

    assert retrieved_sessions == ["cs_test_paid"]
    assert fake_stripe.api_key == "sk_live_test"


def test_paid_order_reconciliation_does_not_resend_sale_notification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict[str, object]] = []
    retrieved_sessions: list[str] = []

    class EmailService:
        def send_sale_notification(self, **kwargs) -> None:
            sent.append(kwargs)

    class FakeCheckoutSession:
        @staticmethod
        def retrieve(session_id: str):
            retrieved_sessions.append(session_id)
            return {
                "id": session_id,
                "client_reference_id": order_id,
                "metadata": {"order_id": order_id},
                "payment_status": "paid",
                "status": "complete",
                "amount_total": 999,
                "customer_details": {"email": "Buyer@example.com"},
            }

    monkeypatch.setitem(
        sys.modules,
        "stripe",
        SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession)),
    )
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            stripe_secret_key="sk_live_test",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")
    monkeypatch.setattr("app.services.sale_notifications.EmailService", EmailService)

    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_sale_reconcile"
        db.commit()
        order_id = order.id

        BillingService().apply_stripe_event(
            db,
            {
                "id": "evt_sale_reconcile",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_sale_reconcile",
                        "client_reference_id": order.id,
                        "metadata": {"order_id": order.id},
                        "payment_status": "paid",
                        "status": "complete",
                        "amount_total": 999,
                        "customer_details": {"email": "Buyer@example.com"},
                    }
                },
            },
        )
        BillingService().reconcile_stripe_checkout_session(db, order=order)

        assert len(sent) == 1
        assert db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_sent").count() == 1

    assert retrieved_sessions == ["cs_sale_reconcile"]


def test_checkout_return_links_customer_and_consumes_return_token(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_test_return", url="https://checkout.stripe.com/c/return")

        @staticmethod
        def retrieve(session_id: str):
            return {
                "id": session_id,
                "client_reference_id": order_id,
                "metadata": {"order_id": order_id},
                "payment_status": "paid",
                "status": "complete",
                "amount_total": 999,
                "customer_details": {"email": "RETURN@example.com"},
            }

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_hd_999",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        _user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, preview_image_id=preview_image.id)
        order_id = order.id
        token = parse_qs(urlparse(created_sessions[0]["success_url"]).query)["token"][0]

        paid_order, user = BillingService().complete_checkout_return(
            db,
            order_id=order.id,
            session_id="cs_test_return",
            token=token,
        )

        assert user.email == "return@example.com"
        assert paid_order.user_id == user.id
        assert paid_order.customer_email == "return@example.com"
        assert paid_order.payment_status == "paid"
        assert paid_order.checkout_return_token_hash is None


def test_sale_notification_missing_recipients_records_skip_and_keeps_payment_paid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "")
    monkeypatch.setattr("app.services.sale_notifications.settings.admin_emails", "")
    monkeypatch.setattr("app.services.sale_notifications.settings.support_email", "support@example.com")

    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_sale_skip"
        db.commit()

        BillingService().apply_stripe_event(
            db,
            {
                "id": "evt_sale_skip",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_sale_skip",
                        "client_reference_id": order.id,
                        "payment_status": "paid",
                        "status": "complete",
                        "amount_total": 999,
                        "customer_details": {"email": "Buyer@example.com"},
                    }
                },
            },
        )
        db.refresh(order)

        assert order.payment_status == "paid"
        skipped = db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_skipped").one()
        assert skipped.entity_type == "order"
        assert skipped.entity_id == order.id
        assert skipped.payload["reason"] == "no_recipients"


def test_sale_notification_failure_records_failure_and_keeps_payment_paid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")

    class EmailService:
        def send_sale_notification(self, **_kwargs) -> None:
            raise RuntimeError("smtp unavailable")

    monkeypatch.setattr("app.services.sale_notifications.EmailService", EmailService)

    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_sale_failure"
        db.commit()

        BillingService().apply_stripe_event(
            db,
            {
                "id": "evt_sale_failure",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_sale_failure",
                        "client_reference_id": order.id,
                        "payment_status": "paid",
                        "status": "complete",
                        "amount_total": 999,
                        "customer_details": {"email": "Buyer@example.com"},
                    }
                },
            },
        )
        db.refresh(order)

        assert order.payment_status == "paid"
        failed = db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_failed").one()
        assert failed.entity_type == "order"
        assert failed.entity_id == order.id
        assert failed.payload["alert_error_type"] == "RuntimeError"


def test_sale_notification_never_uses_real_email_transport_under_pytest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")

    def fail_if_called(self, **_kwargs) -> None:
        raise AssertionError("tests must not send real sale notification email")

    monkeypatch.setattr("app.services.email.EmailService.send_sale_notification", fail_if_called)

    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_sale_test_guard"
        db.commit()

        BillingService().apply_stripe_event(
            db,
            {
                "id": "evt_sale_test_guard",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_sale_test_guard",
                        "client_reference_id": order.id,
                        "payment_status": "paid",
                        "status": "complete",
                        "amount_total": 999,
                        "customer_details": {"email": "Buyer@example.com"},
                    }
                },
            },
        )
        db.refresh(order)

        assert order.payment_status == "paid"
        skipped = db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_skipped").one()
        assert skipped.entity_type == "order"
        assert skipped.entity_id == order.id
        assert skipped.payload["reason"] == "test_run"


def test_stripe_async_failed_marks_order_failed_and_cleans_speculative_final(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_test_123"
        order.render_status = "rendered"
        storage = StorageService(str(tmp_path))
        final_key = "finals/order/speculative.jpg"
        storage.put_bytes(final_key, b"speculative-final")
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        failed_event = {
            "id": "evt_failed",
            "type": "checkout.session.async_payment_failed",
            "data": {"object": {"id": "cs_test_123", "client_reference_id": order.id}},
        }

        assert BillingService().apply_stripe_event(db, failed_event) is None
        reloaded = db.get(type(order), order.id)
        assert reloaded.payment_status == "failed"
        assert reloaded.render_status == "not_started"
        assert reloaded.final_render is None
        assert not storage.exists(final_key)


def test_stripe_expired_session_marks_failed_and_cleans_speculative_final(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="free",
            web_base_url="https://portrait.example.com",
        ),
    )
    Session = _session_factory()
    with Session() as db:
        user, preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, user_id=user.id, preview_image_id=preview_image.id)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_test_expired"
        order.render_status = "rendered"
        storage = StorageService(str(tmp_path))
        final_key = "finals/order/expired.jpg"
        storage.put_bytes(final_key, b"speculative-final")
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        expired_event = {
            "id": "evt_expired",
            "type": "checkout.session.expired",
            "data": {"object": {"id": "cs_test_expired", "client_reference_id": order.id}},
        }

        assert BillingService().apply_stripe_event(db, expired_event) is None
        reloaded = db.get(type(order), order.id)
        assert reloaded.payment_status == "failed"
        assert reloaded.final_render is None
        assert not storage.exists(final_key)
