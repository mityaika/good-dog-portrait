from __future__ import annotations

import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.routes.checkout as checkout_routes
from app.database import get_db
from app.main import app
from app.models import AuditLog, Base, FinalRender, Order, PreviewImage, PreviewSet, Upload, User
from app.security import create_order_access_token
from app.services.billing import BillingService


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _preview_fixture(db):
    user = User(email="seed@example.com")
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
    return preview_image


def test_hd_checkout_rejects_partial_preview_image() -> None:
    Session = _session_factory()
    with Session() as db:
        preview_image = _preview_fixture(db)
        preview_image.render_status = "partial"
        db.commit()

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post("/api/checkout/hd", json={"preview_image_id": preview_image.id})
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 400
    assert response.json()["detail"] == "Preview image is not ready yet."


def test_hd_checkout_starts_speculative_render_without_precheckout_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []
    started_orders: list[tuple[str, str]] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_test_speculative", url="https://checkout.stripe.com/c/speculative")

    class FakeFinalRenderDispatcher:
        def start_for_checkout(self, db, order: Order) -> None:
            started_orders.append((order.id, order.payment_status))
            order.render_status = "queued"
            db.commit()

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(checkout_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_live_test",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        preview_image = _preview_fixture(db)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post("/api/checkout/hd", json={"preview_image_id": preview_image.id})
        finally:
            app.dependency_overrides.clear()

        payload = response.json()
        order = db.get(Order, payload["order_id"])

    assert response.status_code == 200
    assert payload["payment_status"] == "pending"
    assert payload["checkout_url"] == "https://checkout.stripe.com/c/speculative"
    assert started_orders == [(payload["order_id"], "pending")]
    assert order.user_id is None
    assert order.render_status == "queued"
    assert created_sessions[0]["allow_promotion_codes"] is True


def test_dev_stripe_checkout_page_completes_without_real_stripe(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    started_checkout: list[tuple[str, str]] = []
    started_paid: list[tuple[str, str]] = []

    class FakeFinalRenderDispatcher:
        def start_for_checkout(self, db, order: Order) -> None:
            started_checkout.append((order.id, order.payment_status))
            order.render_status = "queued"
            db.commit()

        def start_for_paid_order(self, db, order: Order) -> None:
            started_paid.append((order.id, order.payment_status))
            db.commit()

    monkeypatch.setattr(checkout_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="dev_stripe",
            api_base_url="http://testserver",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(checkout_routes.settings, "web_base_url", "https://portrait.example.com")

    with Session() as db:
        preview_image = _preview_fixture(db)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app, follow_redirects=False)
            checkout_response = client.post("/api/checkout/hd", json={"preview_image_id": preview_image.id})
            payload = checkout_response.json()
            checkout_url = urlparse(payload["checkout_url"])
            token = parse_qs(checkout_url.query)["token"][0]
            page_response = client.get(f"{checkout_url.path}?token={token}")
            complete_response = client.get(
                f"{checkout_url.path}/complete?token={token}&email=DEV@example.com&outcome=promo"
            )
        finally:
            app.dependency_overrides.clear()

        order = db.get(Order, payload["order_id"])
        order_user_email = order.user.email

    assert checkout_response.status_code == 200
    assert payload["payment_status"] == "pending"
    assert payload["checkout_url"].startswith("http://testserver/api/checkout/dev/")
    assert started_checkout == [(payload["order_id"], "pending")]
    assert page_response.status_code == 200
    assert "Fake Stripe Checkout" in page_response.text
    assert complete_response.status_code == 303
    assert complete_response.headers["location"] == f"/order-success/{order.id}?access_token={create_order_access_token(order.id)}"
    assert "set-cookie" not in complete_response.headers
    assert started_paid == [(order.id, "paid")]
    assert order.payment_status == "paid"
    assert order_user_email == "dev@example.com"
    assert order.customer_email == "dev@example.com"
    assert order.checkout_return_token_hash is None


def test_dev_stripe_failed_checkout_links_email_for_gallery(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()

    class FakeFinalRenderDispatcher:
        def start_for_checkout(self, db, order: Order) -> None:
            order.render_status = "queued"
            db.commit()

    monkeypatch.setattr(checkout_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="development",
            checkout_mode="dev_stripe",
            api_base_url="http://testserver",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(checkout_routes.settings, "web_base_url", "https://portrait.example.com")

    with Session() as db:
        preview_image = _preview_fixture(db)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app, follow_redirects=False)
            checkout_response = client.post("/api/checkout/hd", json={"preview_image_id": preview_image.id})
            payload = checkout_response.json()
            checkout_url = urlparse(payload["checkout_url"])
            token = parse_qs(checkout_url.query)["token"][0]
            fail_response = client.get(f"{checkout_url.path}/fail?token={token}&email=FAIL@example.com")
        finally:
            app.dependency_overrides.clear()

        order = db.get(Order, payload["order_id"])
        order_user_email = order.user.email

    assert fail_response.status_code == 303
    assert fail_response.headers["location"] == f"/?checkout=dev_failed&order_id={order.id}"
    assert "set-cookie" not in fail_response.headers
    assert order.payment_status == "failed"
    assert order.render_status == "not_started"
    assert order_user_email == "fail@example.com"
    assert order.customer_email == "fail@example.com"
    assert order.checkout_return_token_hash is None


def test_checkout_return_links_customer_without_login_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_test_return_route", url="https://checkout.stripe.com/c/route")

        @staticmethod
        def retrieve(session_id: str):
            return {
                "id": session_id,
                "client_reference_id": order_id,
                "metadata": {"order_id": order_id},
                "payment_status": "paid",
                "status": "complete",
                "amount_total": 999,
                "customer_details": {"email": "ROUTE@example.com"},
            }

    class FakeFinalRenderDispatcher:
        def start_for_paid_order(self, db, order: Order) -> None:
            order.render_status = "queued"
            db.commit()

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(checkout_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_live_test",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(checkout_routes.settings, "web_base_url", "https://portrait.example.com")

    with Session() as db:
        preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, preview_image_id=preview_image.id)
        order_id = order.id
        token = parse_qs(urlparse(created_sessions[0]["success_url"]).query)["token"][0]

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app, follow_redirects=False).get(
                f"/api/checkout/return?order_id={order.id}&session_id=cs_test_return_route&token={token}"
            )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 303
        assert response.headers["location"] == f"https://portrait.example.com/order-success/{order.id}?access_token={create_order_access_token(order.id)}"
        assert "set-cookie" not in response.headers

        reloaded = db.get(Order, order.id)
        assert reloaded.user.email == "route@example.com"
        assert reloaded.customer_email == "route@example.com"
        assert reloaded.payment_status == "paid"
        assert reloaded.render_status == "queued"
        assert reloaded.checkout_return_token_hash is None


def test_order_route_allows_access_token_without_auth_cookie() -> None:
    Session = _session_factory()

    with Session() as db:
        preview_image = _preview_fixture(db)
        user = User(email="owner@example.com")
        order = Order(
            user=user,
            upload=preview_image.preview_set.upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="paid",
            render_status="rendered",
            customer_email=user.email,
            stripe_session_id="cs_test_access_token",
        )
        db.add_all(
            [
                user,
                order,
                FinalRender(order=order, image_path="finals/test.jpg", format="jpeg", width=1024, height=1536),
            ]
        )
        db.commit()
        order_id = order.id

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app)
            response = client.get(
                f"/api/orders/{order_id}",
                params={"access_token": create_order_access_token(order_id)},
            )
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["id"] == order_id
    assert response.json()["payment_status"] == "paid"


def test_order_route_rejects_session_id_only_without_auth_cookie() -> None:
    Session = _session_factory()

    with Session() as db:
        preview_image = _preview_fixture(db)
        user = User(email="owner@example.com")
        order = Order(
            user=user,
            upload=preview_image.preview_set.upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="paid",
            render_status="rendered",
            customer_email=user.email,
            stripe_session_id="cs_test_session_access",
        )
        db.add_all(
            [
                user,
                order,
                FinalRender(order=order, image_path="finals/test.jpg", format="jpeg", width=1024, height=1536),
            ]
        )
        db.commit()
        order_id = order.id

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app)
            response = client.get(
                f"/api/orders/{order_id}",
                params={"session_id": "cs_test_session_access"},
            )
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 401


def test_order_route_requires_auth_or_token() -> None:
    Session = _session_factory()

    with Session() as db:
        preview_image = _preview_fixture(db)
        user = User(email="owner@example.com")
        order = Order(
            user=user,
            upload=preview_image.preview_set.upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="paid",
            render_status="rendered",
            customer_email=user.email,
            stripe_session_id="cs_test_no_access",
        )
        db.add_all(
            [
                user,
                order,
                FinalRender(order=order, image_path="finals/test.jpg", format="jpeg", width=1024, height=1536),
            ]
        )
        db.commit()
        order_id = order.id

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app)
            response = client.get(f"/api/orders/{order_id}")
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required"


def test_checkout_return_accepts_no_payment_required_promo_session(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []
    sent: list[dict[str, object]] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_test_promo_return", url="https://checkout.stripe.com/c/promo")

        @staticmethod
        def retrieve(session_id: str):
            return {
                "id": session_id,
                "client_reference_id": order_id,
                "metadata": {"order_id": order_id},
                "payment_status": "no_payment_required",
                "status": "complete",
                "amount_total": 0,
                "customer_details": {"email": "PROMO@example.com"},
            }

    class FakeFinalRenderDispatcher:
        def start_for_paid_order(self, db, order: Order) -> None:
            order.render_status = "queued"
            db.commit()

    class EmailService:
        def send_sale_notification(self, **kwargs) -> None:
            sent.append(kwargs)

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(checkout_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")
    monkeypatch.setattr("app.services.sale_notifications.EmailService", EmailService)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_live_test",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(checkout_routes.settings, "web_base_url", "https://portrait.example.com")

    with Session() as db:
        preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, preview_image_id=preview_image.id)
        order_id = order.id
        token = parse_qs(urlparse(created_sessions[0]["success_url"]).query)["token"][0]

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app, follow_redirects=False).get(
                f"/api/checkout/return?order_id={order.id}&session_id=cs_test_promo_return&token={token}"
            )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 303
        assert response.headers["location"] == f"https://portrait.example.com/order-success/{order.id}?access_token={create_order_access_token(order.id)}"
        assert "set-cookie" not in response.headers

        reloaded = db.get(Order, order.id)
        assert reloaded.user.email == "promo@example.com"
        assert reloaded.customer_email == "promo@example.com"
        assert reloaded.payment_status == "paid"
        assert reloaded.render_status == "queued"
        assert reloaded.checkout_return_token_hash is None
        assert len(sent) == 1
        assert sent[0]["subject"] == "[Good Dog Portrait] New sale: HD digital - $0.00"
        details = sent[0]["details"]
        assert details["payment_status"] == "no_payment_required"
        assert details["amount_cents"] == 0
        assert db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_sent").count() == 1


def test_checkout_return_rejects_invalid_return_token(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_test_invalid_token", url="https://checkout.stripe.com/c/invalid-token")

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_live_test",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        preview_image = _preview_fixture(db)
        order = BillingService().create_hd_checkout(db, preview_image_id=preview_image.id)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app, follow_redirects=False).get(
                f"/api/checkout/return?order_id={order.id}&session_id=cs_test_invalid_token&token=wrong-token"
            )
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 400
        reloaded = db.get(Order, order.id)
        assert reloaded.payment_status == "pending"
        assert reloaded.user_id is None
        assert reloaded.checkout_return_token_hash
