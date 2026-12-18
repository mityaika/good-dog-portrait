from __future__ import annotations

import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.api.routes.orders import _authorize_order_access
from app.config import settings
from app.database import get_db
from app.main import app
from app.models import Order, PrintOrder, User
from app.security import create_order_access_token, create_session_token, parse_session_token, sign_value
from app.services.auth import AuthService
from app.services.billing import BillingService
from test_checkout_routes import _preview_fixture, _session_factory


def test_only_versioned_account_sessions_are_accepted():
    expires = int(time.time()) + 1000
    legacy = f"user-id.{expires}"
    assert parse_session_token(f"{legacy}.{sign_value(legacy)}") is None
    assert parse_session_token(create_session_token("user-id")) == "user-id"
    assert parse_session_token(create_session_token("user-id", -1)) is None


@pytest.mark.parametrize("promotion", [False, True])
@pytest.mark.parametrize("email", ["existing@example.com", "admin@example.com"])
def test_checkout_email_cannot_authenticate_existing_account(monkeypatch, promotion, email):
    monkeypatch.setattr(settings, "admin_emails", "admin@example.com")
    monkeypatch.setattr("app.api.routes.checkout.FinalRenderDispatcher.start_for_paid_order", lambda *a: None)
    with _session_factory()() as db:
        preview = _preview_fixture(db)
        owner = User(email=email)
        previous = Order(product_type="digital", user=owner, upload=preview.preview_set.upload, preview_image=preview, payment_status="paid")
        order = Order(product_type="digital", upload=preview.preview_set.upload, preview_image=preview,
                      stripe_session_id="cs_purchased", checkout_return_token_hash=BillingService._checkout_return_token_hash("return"))
        db.add_all([owner, previous, order])
        db.commit()
        monkeypatch.setattr(BillingService, "_retrieve_stripe_checkout_session", lambda *a: {
            "id": "cs_purchased", "metadata": {"order_id": order.id}, "status": "complete",
            "payment_status": "no_payment_required" if promotion else "paid", "amount_total": 0 if promotion else 999,
            "customer_details": {"email": email},
        })
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app, follow_redirects=False)
            response = client.get("/api/checkout/return", params={"order_id": order.id, "session_id": "cs_purchased", "token": "return"})
            assert response.status_code == 303
            assert settings.session_cookie_name not in client.cookies
            token = parse_qs(urlparse(response.headers["location"]).query)["access_token"][0]
            assert client.get(f"/api/orders/{order.id}", params={"access_token": token}).status_code == 200
            assert client.get(f"/api/orders/{previous.id}", params={"access_token": token}).status_code == 401
            assert client.get("/api/gallery").status_code == 401
            assert client.get("/api/admin/metrics").status_code == 401
            assert owner.last_login_at is None
            code = AuthService().start(db, email)
            verified = client.post("/api/auth/verify", json={"email": email, "code": code})
            assert verified.status_code == 200
            assert client.get("/api/gallery").status_code == 200
        finally:
            app.dependency_overrides.clear()


def test_receipt_email_preserves_verified_owner_and_token_works_with_other_login():
    with _session_factory()() as db:
        preview = _preview_fixture(db)
        owner, other = User(email="owner@example.com"), User(email="other@example.com")
        order = Order(product_type="digital", user=owner, upload=preview.preview_set.upload, preview_image=preview, stripe_session_id="cs_exact")
        db.add_all([owner, other, order])
        db.commit()
        BillingService()._link_order_customer_from_stripe_session(db, order, {"customer_email": other.email})
        assert order.user_id == owner.id
        assert order.customer_email == other.email
        assert _authorize_order_access(db, order, user=other, access_token=create_order_access_token(order.id)) is order
        with pytest.raises(ValueError, match="does not match"):
            BillingService()._validate_session_for_order(order, {"id": "cs_other"}, session_id="cs_other")


@pytest.mark.parametrize("promotion", [False, True])
def test_guest_print_return_is_order_scoped(monkeypatch, promotion):
    monkeypatch.setattr("app.api.routes.checkout._start_paid_print_work", lambda *a: None)
    with _session_factory()() as db:
        preview = _preview_fixture(db)
        order = Order(product_type="print_package", upload=preview.preview_set.upload, preview_image=preview)
        print_order = PrintOrder(order=order, provider="printful", sku="poster_8x12", stripe_session_id="cs_print",
                                 checkout_return_token_hash=BillingService._checkout_return_token_hash("return"))
        db.add_all([order, print_order])
        db.commit()
        monkeypatch.setattr(BillingService, "_retrieve_stripe_checkout_session", lambda *a: {
            "id": "cs_print", "metadata": {"order_id": order.id, "print_order_id": print_order.id},
            "status": "complete", "payment_status": "no_payment_required" if promotion else "paid",
            "amount_total": 0 if promotion else 1000, "customer_email": "guest@example.com",
        })
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app, follow_redirects=False)
            response = client.get("/api/checkout/print/return", params={"order_id": order.id,
                "print_order_id": print_order.id, "session_id": "cs_print", "token": "return"})
            assert response.status_code == 303
            assert "set-cookie" not in response.headers
            token = parse_qs(urlparse(response.headers["location"]).query)["access_token"][0]
            assert _authorize_order_access(db, order, user=None, access_token=token) is order
            assert order.payment_status == print_order.payment_status == "paid"
            assert client.get("/api/gallery").status_code == 401
        finally:
            app.dependency_overrides.clear()
