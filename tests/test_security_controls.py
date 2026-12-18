from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.security as security
from app.api.routes.orders import _order_out
from app.main import app
from app.models import Base, FinalRender, Order, PreviewImage, PreviewSet, Upload, User
from app.services.print_service import PrintService
from app.services.storage import StorageService, object_key


def _session_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _order_fixture(db, *, user: User, payment_status: str = "paid") -> Order:
    upload = Upload(source_path="uploads/original.jpg", validation_status="accepted", validation_payload={})
    preview_set = PreviewSet(upload=upload, selected_style="renaissance_noble", presentation="neutral")
    preview_image = PreviewImage(
        preview_set=preview_set,
        style_key="renaissance_noble",
        slot_index=0,
        image_path="previews/source.jpg",
        watermarked_path="previews/watermarked.jpg",
    )
    order = Order(
        user=user,
        upload=upload,
        preview_image=preview_image,
        product_type="digital",
        payment_status=payment_status,
    )
    db.add_all([user, upload, preview_set, preview_image, order])
    db.commit()
    return order


def test_security_headers_are_added_to_api_responses() -> None:
    response = TestClient(app).get("/api/health")

    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in response.headers["permissions-policy"]


def test_admin_metrics_requires_configured_admin_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security.settings, "admin_emails", "admin@example.com")

    with pytest.raises(HTTPException) as exc_info:
        security.current_admin_required(User(email="person@example.com"))

    assert exc_info.value.status_code == 403
    admin = User(email="admin@example.com")
    assert security.current_admin_required(admin) is admin


def test_print_order_requires_order_owner() -> None:
    Session = _session_factory()
    with Session() as db:
        owner = User(email="owner@example.com")
        other = User(email="other@example.com")
        order = _order_fixture(db, user=owner)
        db.add(other)
        db.commit()

        with pytest.raises(ValueError, match="Order not found"):
            PrintService().submit_print_order(
                db,
                order_id=order.id,
                user_id=other.id,
                sku="canvas-12x16",
                shipping_address={},
            )


def test_print_order_requires_paid_order() -> None:
    Session = _session_factory()
    with Session() as db:
        owner = User(email="owner@example.com")
        order = _order_fixture(db, user=owner, payment_status="pending")

        with pytest.raises(ValueError, match="paid order"):
            PrintService().submit_print_order(
                db,
                order_id=order.id,
                user_id=owner.id,
                sku="canvas-12x16",
                shipping_address={},
            )


def test_print_order_accepts_paid_owner_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.print_service.settings.print_provider", "fake_printful")
    Session = _session_factory()
    with Session() as db:
        owner = User(email="owner@example.com")
        order = _order_fixture(db, user=owner)

        print_order = PrintService().submit_print_order(
            db,
            order_id=order.id,
            user_id=owner.id,
            sku="canvas-12x16",
            shipping_address={"country": "US"},
        )

        assert print_order.order_id == order.id
        assert print_order.status == "submitted"


def test_unpaid_order_does_not_expose_final_download_url() -> None:
    Session = _session_factory()
    with Session() as db:
        owner = User(email="owner@example.com")
        order = _order_fixture(db, user=owner, payment_status="pending")
        order.render_status = "rendered"
        db.add(FinalRender(order=order, image_path="finals/order/image.jpg", format="jpeg", width=1024, height=1536))
        db.commit()

        payload = _order_out(order)

        assert payload.final_render is None


def test_storage_rejects_path_traversal_keys(tmp_path) -> None:
    storage = StorageService(str(tmp_path))

    with pytest.raises(ValueError, match="Invalid storage key"):
        storage.path_for("../secret.txt")

    assert storage.path_for("previews/image.jpg").is_relative_to(tmp_path.resolve())


def test_storage_object_keys_are_posix_paths() -> None:
    assert object_key("previews", "ps_123", "slot-0.jpg") == "previews/ps_123/slot-0.jpg"


def test_csrf_accepts_header_when_cookie_is_missing() -> None:
    request = SimpleNamespace(method="POST", headers={"x-csrf-token": "token-123"})

    security.require_csrf(request=request, csrf_cookie=None)


def test_csrf_accepts_same_origin_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security.settings, "web_base_url", "https://portrait.example.com")
    monkeypatch.setattr(security.settings, "api_base_url", "https://portrait.example.com")
    request = SimpleNamespace(method="POST", headers={"origin": "https://portrait.example.com"})

    security.require_csrf(request=request, csrf_cookie=None)


def test_csrf_accepts_same_origin_case_insensitively(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security.settings, "web_base_url", "https://portrait.example.com")
    monkeypatch.setattr(security.settings, "api_base_url", "https://portrait.example.com")
    request = SimpleNamespace(method="POST", headers={"origin": "https://portrait.example.com"})

    security.require_csrf(request=request, csrf_cookie=None)


def test_csrf_accepts_same_origin_referer_without_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(security.settings, "web_base_url", "https://portrait.example.com")
    monkeypatch.setattr(security.settings, "api_base_url", "https://portrait.example.com")
    request = SimpleNamespace(method="POST", headers={"referer": "https://portrait.example.com/gallery"})

    security.require_csrf(request=request, csrf_cookie="other-token")


def test_csrf_rejects_missing_header() -> None:
    request = SimpleNamespace(method="POST", headers={})

    with pytest.raises(HTTPException) as exc_info:
        security.require_csrf(request=request, csrf_cookie=None)

    assert exc_info.value.status_code == 403


def test_csrf_rejects_cookie_header_mismatch() -> None:
    request = SimpleNamespace(method="POST", headers={"x-csrf-token": "token-123"})

    with pytest.raises(HTTPException) as exc_info:
        security.require_csrf(request=request, csrf_cookie="other-token")

    assert exc_info.value.status_code == 403
