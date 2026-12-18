from __future__ import annotations

import base64
import io
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.routes.orders as order_routes
from app.database import get_db
from app.main import app
from app.models import AuditLog, Base, FinalRender, Order, PreviewImage, PreviewSet, PrintOrder, Upload, User
from app.security import create_order_access_token
from app.services.billing import BillingService
from app.services.print_catalog import get_print_option, visible_print_options
from app.services.print_prep import PrintPrepService
from app.services.print_service import PrintService
from app.services.printful_client import PrintfulClient
from app.services.storage import StorageService


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _jpeg_bytes(size: tuple[int, int] = (1024, 1536), color: tuple[int, int, int] = (140, 120, 100)) -> bytes:
    image = Image.new("RGB", size, color)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=90)
    return output.getvalue()


def _portrait_jpeg_bytes(
    size: tuple[int, int] = (1024, 1536),
    color: tuple[int, int, int] = (164, 112, 72),
) -> bytes:
    image = Image.new("RGB", size, tuple(max(channel - 48, 0) for channel in color))
    draw = ImageDraw.Draw(image)
    width, height = size
    for y in range(height):
        blend = y / max(height - 1, 1)
        shade = tuple(int(channel * (0.85 + blend * 0.28)) for channel in color)
        draw.line((0, y, width, y), fill=shade)
    def box(left: float, top: float, right: float, bottom: float) -> tuple[int, int, int, int]:
        return (int(width * left), int(height * top), int(width * right), int(height * bottom))

    draw.ellipse(box(0.22, 0.18, 0.78, 0.68), fill=color)
    draw.ellipse(box(0.30, 0.06, 0.46, 0.28), fill=tuple(max(c - 25, 0) for c in color))
    draw.ellipse(box(0.54, 0.06, 0.70, 0.28), fill=tuple(max(c - 25, 0) for c in color))
    draw.ellipse(box(0.38, 0.32, 0.43, 0.36), fill=(22, 17, 14))
    draw.ellipse(box(0.57, 0.32, 0.62, 0.36), fill=(22, 17, 14))
    draw.ellipse(box(0.46, 0.42, 0.54, 0.47), fill=(35, 28, 24))
    for x in range(int(width * 0.28), int(width * 0.72), 38):
        draw.line(
            (x, int(height * 0.52), x + 90, int(height * 0.58)),
            fill=tuple(min(c + 45, 255) for c in color),
            width=4,
        )
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=92)
    return output.getvalue()


def _corner_marker_png_bytes(size: tuple[int, int] = (1024, 1536)) -> bytes:
    image = Image.new("RGB", size, (126, 101, 76))
    draw = ImageDraw.Draw(image)
    width, height = size
    for y in range(height):
        shade = int(70 + (y / max(height - 1, 1)) * 90)
        draw.line((0, y, width, y), fill=(shade, shade // 2, 120))
    for x in range(120, width - 120, 42):
        draw.line((x, int(height * 0.22), x + 160, int(height * 0.76)), fill=(238, 222, 184), width=5)
    draw.ellipse(
        (
            int(width * 0.26),
            int(height * 0.18),
            int(width * 0.74),
            int(height * 0.72),
        ),
        fill=(180, 115, 64),
    )
    marker = 150
    draw.rectangle((0, 0, marker, marker), fill=(230, 10, 10))
    draw.rectangle((width - marker, 0, width, marker), fill=(20, 220, 30))
    draw.rectangle((0, height - marker, marker, height), fill=(20, 40, 230))
    draw.rectangle((width - marker, height - marker, width, height), fill=(235, 220, 20))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _rendered_order(db, storage: StorageService) -> tuple[User, Order]:
    user = User(email="owner@example.com")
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
        payment_status="paid",
        render_status="rendered",
    )
    final_key = f"finals/{order.id or 'ord_test'}/image.jpg"
    storage.put_bytes("previews/source.jpg", _portrait_jpeg_bytes())
    storage.put_bytes("previews/watermarked.jpg", _portrait_jpeg_bytes(color=(90, 90, 90)))
    storage.put_bytes(final_key, _portrait_jpeg_bytes())
    db.add_all(
        [
            user,
            upload,
            preview_set,
            preview_image,
            order,
            FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536),
        ]
    )
    db.commit()
    return user, order


def _ready_preview(db) -> PreviewImage:
    upload = Upload(source_path="uploads/original.jpg", validation_status="accepted", validation_payload={})
    preview_set = PreviewSet(upload=upload, selected_style="renaissance_noble", presentation="neutral")
    preview_image = PreviewImage(
        preview_set=preview_set,
        style_key="renaissance_noble",
        slot_index=0,
        image_path="previews/source.jpg",
        watermarked_path="previews/watermarked.jpg",
    )
    db.add_all([upload, preview_set, preview_image])
    db.commit()
    return preview_image


def _recipient() -> dict:
    return {
        "email": "owner@example.com",
        "name": "Dog Owner",
        "phone": "555-0100",
        "address": {
            "line1": "1 Main St",
            "line2": "",
            "city": "Austin",
            "state": "TX",
            "postal_code": "78701",
            "country": "US",
        },
    }


def _dev_print_checkout_settings() -> SimpleNamespace:
    return SimpleNamespace(
        app_env="test",
        checkout_mode="dev_stripe",
        api_base_url="http://testserver",
        web_base_url="https://portrait.example.com",
        stripe_secret_key=None,
        print_provider="fake_printful",
        printful_store_id=None,
    )


def test_print_package_checkout_rejects_partial_preview(monkeypatch) -> None:
    Session = _session_factory()
    monkeypatch.setattr("app.services.print_service.settings.print_provider", "fake_printful")
    with Session() as db:
        preview = _ready_preview(db)
        preview.render_status = "partial"
        db.commit()

        try:
            BillingService().create_print_package_checkout(
                db,
                preview_image_id=preview.id,
                sku="poster_8x12",
            )
        except ValueError as exc:
            assert str(exc) == "Preview image is not ready yet."
        else:
            raise AssertionError("partial previews must not start print package checkout")


def test_print_checkout_uses_dynamic_price_data(monkeypatch, tmp_path) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_print_test", url="https://checkout.stripe.com/c/print")

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
            api_base_url="https://portrait.example.com",
            print_provider="fake_printful",
            printful_store_id=None,
            stripe_print_price_ids="poster_8x12=price_print_package_8x12",
        ),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_confirm_orders=False,
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        print_order = BillingService().create_print_checkout(db, order_id=order.id, user_id=user.id, sku="poster_8x12")

    assert print_order.payment_status == "pending"
    assert print_order.checkout_url == "https://checkout.stripe.com/c/print"
    assert created_sessions[0]["line_items"][0]["price_data"]["unit_amount"] == 3000
    assert created_sessions[0]["line_items"][0]["price_data"]["product_data"]["name"] == "Printed poster 8x12 in."
    assert created_sessions[0]["shipping_address_collection"] == {"allowed_countries": ["US"]}
    assert created_sessions[0]["metadata"]["product_type"] == "print_poster"
    assert created_sessions[0]["metadata"]["order_id"] == order.id
    assert created_sessions[0]["metadata"]["print_order_id"] == print_order.id


def test_print_checkout_uses_configured_product_for_product_scoped_promos(monkeypatch, tmp_path) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_print_product_test", url="https://checkout.stripe.com/c/print-product")

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_webhook_secret="whsec_test",
            stripe_print_product_ids="poster_8x12=prod_print_8x12",
            web_base_url="https://portrait.example.com",
            api_base_url="https://portrait.example.com",
            print_provider="fake_printful",
            printful_store_id=None,
            stripe_print_price_ids="poster_8x12=price_print_package_8x12",
        ),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_confirm_orders=False,
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        print_order = BillingService().create_print_checkout(db, order_id=order.id, user_id=user.id, sku="poster_8x12")

    price_data = created_sessions[0]["line_items"][0]["price_data"]
    assert print_order.checkout_url == "https://checkout.stripe.com/c/print-product"
    assert price_data["product"] == "prod_print_8x12"
    assert price_data["unit_amount"] == 3000
    assert "product_data" not in price_data
    assert created_sessions[0]["allow_promotion_codes"] is True


def test_print_package_checkout_from_preview_includes_hd_and_free_shipping_collection(monkeypatch) -> None:
    Session = _session_factory()
    created_sessions: list[dict] = []

    class FakeCheckoutSession:
        @staticmethod
        def create(**kwargs):
            created_sessions.append(kwargs)
            return SimpleNamespace(id="cs_print_package_test", url="https://checkout.stripe.com/c/package")

    fake_stripe = SimpleNamespace(api_key=None, checkout=SimpleNamespace(Session=FakeCheckoutSession))
    monkeypatch.setitem(sys.modules, "stripe", fake_stripe)
    monkeypatch.setattr(
        "app.services.billing.settings",
        SimpleNamespace(
            app_env="production",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_webhook_secret="whsec_test",
            web_base_url="https://portrait.example.com",
            api_base_url="https://portrait.example.com",
            print_provider="fake_printful",
            printful_store_id=None,
            stripe_print_price_ids="poster_8x12=price_print_package_8x12",
        ),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            stripe_print_price_ids="poster_8x12=price_print_package_8x12",
        ),
    )
    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_api_key="fake-key",
            printful_store_id=None,
            printful_confirm_orders=False,
        ),
    )

    with Session() as db:
        preview = _ready_preview(db)
        print_order = BillingService().create_print_package_checkout(
            db,
            preview_image_id=preview.id,
            sku="poster_8x12",
        )

        assert print_order.order.product_type == "print_package"
        assert print_order.order.payment_status == "pending"
        assert print_order.order.preview_image_id == preview.id
        assert print_order.charged_amount_cents == 3999
        assert print_order.hd_credit_amount_cents == 0
        assert print_order.shipping_method is None
        checkout_event = db.query(AuditLog).filter(AuditLog.event_name == "print_package_checkout_started").one()
        assert checkout_event.payload["amount_cents"] == 3999
        assert checkout_event.payload["sku"] == "poster_8x12"
        assert checkout_event.payload["stripe_price_id"] == "price_print_package_8x12"

    session_args = created_sessions[0]
    assert session_args["line_items"] == [{"price": "price_print_package_8x12", "quantity": 1}]
    assert session_args["shipping_address_collection"] == {"allowed_countries": ["US"]}
    assert "customer_email" not in session_args
    assert session_args["metadata"]["product_type"] == "print_package"
    assert session_args["metadata"]["print_order_id"] == print_order.id
    assert session_args["cancel_url"] == f"https://portrait.example.com/?checkout=cancelled&order_id={print_order.order_id}"


def test_paid_print_fulfillment_stores_default_flat_rate_eta(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.print_service.EmailService",
        lambda: SimpleNamespace(send_print_status=lambda **_: None),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            printful_api_key="fake-key",
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        print_order = PrintOrder(
            order_id=order.id,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            payment_status="paid",
            status="preparing_asset",
            charged_amount_cents=4499,
            recipient_json=_recipient(),
        )
        db.add(print_order)
        db.commit()

        fulfilled = PrintService(storage=storage).fulfill_paid_print_order(db, print_order.id)

        assert fulfilled is not None
        assert fulfilled.shipping_method == "STANDARD"
        assert fulfilled.shipping_method_name == "Flat Rate"
        assert fulfilled.shipping_rate_cents == 499
        assert fulfilled.shipping_eta_json["delivery_label"].startswith("arrives")
        assert fulfilled.charged_amount_cents == 4499


def test_print_shipping_rates_endpoint_returns_cost_and_eta(monkeypatch) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.billing.settings.app_env", "test")
    monkeypatch.setattr("app.services.print_service.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")

    with Session() as db:
        preview = _ready_preview(db)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post(
                "/api/checkout/print/shipping-rates",
                json={"preview_image_id": preview.id, "sku": "poster_8x12", "recipient": _recipient()},
                headers={"x-csrf-token": "test"},
            )
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["rates"][0]["id"] == "STANDARD"
    assert payload["rates"][0]["name"] == "Flat Rate"
    assert payload["rates"][0]["rate_label"] == "$4.99"
    assert payload["rates"][0]["delivery_label"].startswith("arrives")
    assert payload["rates"][0]["display_label"].startswith("Flat Rate · $4.99 · arrives")


def test_print_package_checkout_endpoint_starts_without_precheckout_auth(monkeypatch) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.security.settings.web_base_url", "https://portrait.example.com")
    monkeypatch.setattr("app.security.settings.api_base_url", "https://portrait.example.com")
    monkeypatch.setattr("app.services.billing.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.print_service.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")

    with Session() as db:
        preview = _ready_preview(db)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post(
                "/api/checkout/print",
                json={"preview_image_id": preview.id, "sku": "poster_8x12"},
                headers={"origin": "https://portrait.example.com"},
            )
        finally:
            app.dependency_overrides.clear()

        print_order = db.get(PrintOrder, response.json()["print_order_id"])
        assert print_order.order.product_type == "print_package"

    assert response.status_code == 200
    payload = response.json()
    assert payload["order_id"] == print_order.order_id
    assert payload["checkout_url"].startswith("http://testserver/api/checkout/dev/print/")
    assert print_order.sku == "poster_8x12"


def test_print_upgrade_checkout_endpoint_uses_scoped_order_access(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr("app.services.billing.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.print_service.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")

    with Session() as db:
        storage = StorageService(str(tmp_path))
        _user, order = _rendered_order(db, storage)
        order.stripe_session_id = "cs_hd_print_upgrade"
        db.commit()

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post(
                "/api/checkout/print",
                json={
                    "order_id": order.id,
                    "sku": "poster_12x18",
                    "access_token": create_order_access_token(order.id),
                },
                headers={"x-csrf-token": "test"},
            )
        finally:
            app.dependency_overrides.clear()

        print_order = db.get(PrintOrder, response.json()["print_order_id"])

    assert response.status_code == 200
    assert response.json()["order_id"] == order.id
    assert response.json()["checkout_url"].startswith("http://testserver/api/checkout/dev/print/")
    assert print_order.order_id == order.id
    assert print_order.sku == "poster_12x18"


def test_print_upgrade_checkout_endpoint_rejects_unmatched_checkout_session(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr("app.services.billing.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.print_service.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")

    with Session() as db:
        storage = StorageService(str(tmp_path))
        _user, order = _rendered_order(db, storage)
        order.stripe_session_id = "cs_matching_order"
        db.commit()

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post(
                "/api/checkout/print",
                json={
                    "order_id": order.id,
                    "sku": "poster_12x18",
                    "session_id": "cs_wrong_order",
                },
                headers={"x-csrf-token": "test"},
            )
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required."


def test_print_upgrade_checkout_endpoint_allows_order_access_token(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr("app.services.billing.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.print_service.settings", _dev_print_checkout_settings())
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")

    with Session() as db:
        storage = StorageService(str(tmp_path))
        _user, order = _rendered_order(db, storage)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post(
                "/api/checkout/print",
                json={
                    "order_id": order.id,
                    "sku": "poster_16x24",
                    "access_token": create_order_access_token(order.id),
                },
                headers={"x-csrf-token": "test"},
            )
        finally:
            app.dependency_overrides.clear()

        print_order = db.get(PrintOrder, response.json()["print_order_id"])

    assert response.status_code == 200
    assert response.json()["order_id"] == order.id
    assert print_order.order_id == order.id
    assert print_order.sku == "poster_16x24"


def test_paid_print_package_checkout_marks_parent_order_paid_and_links_customer(monkeypatch) -> None:
    Session = _session_factory()
    monkeypatch.setattr("app.services.print_service.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")
    sent: list[dict[str, object]] = []

    class EmailService:
        def send_sale_notification(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.sale_notifications.EmailService", EmailService)

    with Session() as db:
        preview = _ready_preview(db)
        order = Order(
            upload_id=preview.preview_set.upload_id,
            preview_image_id=preview.id,
            product_type="print_package",
            payment_status="pending",
            render_status="queued",
        )
        print_order = PrintOrder(
            order=order,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            stripe_session_id="cs_print_package_paid",
            payment_status="pending",
            status="checkout_pending",
            retail_amount_cents=3999,
            charged_amount_cents=3999,
        )
        db.add_all([order, print_order])
        db.commit()

        outcome = BillingService().apply_stripe_event(
            db,
            {
                "id": "evt_print_package_paid",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_print_package_paid",
                        "client_reference_id": print_order.id,
                        "metadata": {
                            "product_type": "print_package",
                            "order_id": order.id,
                            "print_order_id": print_order.id,
                        },
                        "payment_status": "paid",
                        "status": "complete",
                        "amount_total": 3999,
                        "customer_details": {"email": "owner@example.com", "phone": "555-0100"},
                        "collected_information": {
                            "shipping_details": {
                                "name": "Dog Owner",
                                "address": {
                                    "line1": "1 Main St",
                                    "city": "Austin",
                                    "state": "TX",
                                    "postal_code": "78701",
                                    "country": "US",
                                },
                            },
                        },
                    }
                },
            },
        )

        db.refresh(order)
        db.refresh(print_order)

        assert outcome == ("print_order", print_order)
        assert order.payment_status == "paid"
        assert order.user is not None
        assert order.user.email == "owner@example.com"
        assert print_order.payment_status == "paid"
        assert print_order.status == "preparing_asset"
        assert print_order.recipient_json["email"] == "owner@example.com"
        assert print_order.recipient_json["phone"] == "555-0100"
        assert print_order.shipping_method == "STANDARD"
        assert print_order.shipping_method_name == "Flat Rate"
        assert print_order.shipping_eta_json["delivery_label"].startswith("arrives")
        assert len(sent) == 1
        assert sent[0]["subject"] == "[Good Dog Portrait] New sale: Print package - $39.99"
        details = sent[0]["details"]
        assert details["product_type"] == "print_package"
        assert details["print_order_id"] == print_order.id
        assert details["order_id"] == order.id
        assert details["sku"] == "poster_8x12"
        assert details["amount_cents"] == 3999
        assert "line1" not in details
        assert db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_sent").count() == 1


def test_paid_print_upsell_sends_sale_notification_once(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.print_service.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.services.sale_notifications.settings.ops_alert_emails", "owner@example.com")
    sent: list[dict[str, object]] = []

    class EmailService:
        def send_sale_notification(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.sale_notifications.EmailService", EmailService)

    Session = _session_factory()
    with Session() as db:
        _user, order = _rendered_order(db, StorageService(str(tmp_path)))
        print_order = PrintOrder(
            order=order,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            stripe_session_id="cs_print_upsell_paid",
            payment_status="pending",
            status="checkout_pending",
            retail_amount_cents=3999,
            hd_credit_amount_cents=999,
            charged_amount_cents=3000,
        )
        db.add(print_order)
        db.commit()

        event = {
            "id": "evt_print_upsell_paid",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_print_upsell_paid",
                    "client_reference_id": print_order.id,
                    "metadata": {
                        "product_type": "print_poster",
                        "order_id": order.id,
                        "print_order_id": print_order.id,
                    },
                    "payment_status": "paid",
                    "status": "complete",
                    "amount_total": 3000,
                    "customer_details": {"email": "owner@example.com"},
                }
            },
        }

        outcome = BillingService().apply_stripe_event(db, event)
        BillingService().apply_stripe_event(db, event)
        db.refresh(print_order)

        assert outcome == ("print_order", print_order)
        assert print_order.payment_status == "paid"
        assert len(sent) == 1
        assert sent[0]["subject"] == "[Good Dog Portrait] New sale: Print upsell - $30.00"
        details = sent[0]["details"]
        assert details["product_type"] == "print_poster"
        assert details["print_order_id"] == print_order.id
        assert details["order_id"] == order.id
        assert details["sku"] == "poster_8x12"
        assert details["amount_cents"] == 3000
        assert db.query(AuditLog).filter(AuditLog.event_name == "sale_notification_sent").count() == 1


def test_print_checkout_accepts_no_payment_required_promo_session(monkeypatch) -> None:
    Session = _session_factory()
    monkeypatch.setattr("app.services.print_service.settings.print_provider", "fake_printful")
    monkeypatch.setattr("app.services.printful_client.settings.print_provider", "fake_printful")

    with Session() as db:
        preview = _ready_preview(db)
        order = Order(
            upload_id=preview.preview_set.upload_id,
            preview_image_id=preview.id,
            product_type="print_package",
            payment_status="pending",
            render_status="queued",
        )
        print_order = PrintOrder(
            order=order,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            stripe_session_id="cs_print_package_promo",
            payment_status="pending",
            status="checkout_pending",
            retail_amount_cents=4499,
            charged_amount_cents=4499,
        )
        db.add_all([order, print_order])
        db.commit()

        outcome = BillingService().apply_stripe_event(
            db,
            {
                "id": "evt_print_package_promo",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_print_package_promo",
                        "client_reference_id": print_order.id,
                        "metadata": {
                            "product_type": "print_package",
                            "order_id": order.id,
                            "print_order_id": print_order.id,
                        },
                        "payment_status": "no_payment_required",
                        "status": "complete",
                        "amount_total": 0,
                        "customer_details": {"email": "owner@example.com"},
                        "collected_information": {
                            "shipping_details": {
                                "name": "Dog Owner",
                                "address": {
                                    "line1": "1 Main St",
                                    "city": "Austin",
                                    "state": "TX",
                                    "postal_code": "78701",
                                    "country": "US",
                                },
                            },
                        },
                    }
                },
            },
        )

        db.refresh(order)
        db.refresh(print_order)

        assert outcome == ("print_order", print_order)
        assert order.payment_status == "paid"
        assert print_order.payment_status == "paid"
        assert print_order.status == "preparing_asset"
        assert print_order.recipient_json["email"] == "owner@example.com"


def test_dev_print_checkout_page_has_help_text_and_mobile_safe_layout(monkeypatch) -> None:
    Session = _session_factory()
    token = "dev-return-token"

    monkeypatch.setattr("app.services.billing.settings.app_env", "test")
    monkeypatch.setattr("app.services.billing.settings.checkout_mode", "dev_stripe")

    with Session() as db:
        preview = _ready_preview(db)
        order = Order(
            upload_id=preview.preview_set.upload_id,
            preview_image_id=preview.id,
            product_type="print_package",
            payment_status="pending",
            render_status="not_started",
        )
        print_order = PrintOrder(
            order=order,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            stripe_session_id="cs_dev_print_test",
            payment_status="pending",
            status="checkout_pending",
            checkout_return_token_hash=BillingService._checkout_return_token_hash(token),
            retail_amount_cents=4499,
            charged_amount_cents=4499,
        )
        db.add_all([order, print_order])
        db.commit()
        print_order_id = print_order.id

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).get(f"/api/checkout/dev/print/{print_order_id}?token={token}")
        finally:
            app.dependency_overrides.clear()

    assert response.status_code == 200
    html = response.text
    normalized_html = " ".join(html.split())
    assert "Fake Print Checkout" in html
    assert "creates a Printful draft for review" in normalized_html
    assert "keeps this order page updated" in normalized_html
    assert "box-sizing: border-box" in html
    assert "grid-template-columns: 1fr" in html
    assert f'value="{token}"' in html
    assert "Complete payment" in html
    assert "Simulate failed payment" in html


def test_paid_print_order_creates_prepress_asset_and_fake_provider_order(monkeypatch, tmp_path) -> None:
    Session = _session_factory()
    sent_emails: list[dict] = []

    class FakeEmailService:
        def send_print_status(self, **kwargs):
            sent_emails.append(kwargs)

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr("app.services.print_service.EmailService", FakeEmailService)
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            printful_api_key="fake-key",
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        print_order = PrintOrder(
            order_id=order.id,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            payment_status="paid",
            status="preparing_asset",
            charged_amount_cents=3900,
            recipient_json={
                "name": "Owner",
                "email": user.email,
                "address": {
                    "line1": "1 Main St",
                    "city": "Austin",
                    "state": "TX",
                    "postal_code": "78701",
                    "country": "US",
                },
            },
        )
        db.add(print_order)
        db.commit()

        fulfilled = PrintService(storage=storage).fulfill_paid_print_order(db, print_order.id)

        assert fulfilled is not None
        assert fulfilled.provider_order_id.startswith(f"fakepf_{print_order.id}")
        assert fulfilled.status == "draft"
        assert fulfilled.print_asset_path is not None
        with Image.open(storage.path_for(fulfilled.print_asset_path)) as image:
            assert image.size == (2400, 3600)
            assert image.info["dpi"] == (300, 300)
        assert sent_emails[0]["subject"] == "Your dog portrait print order was received"
        assert sent_emails[0]["email"] == user.email


def test_print_fulfillment_uses_high_quality_final_not_preview_file(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.print_service.EmailService",
        lambda: SimpleNamespace(send_print_status=lambda **_: None),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            printful_api_key="fake-key",
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        storage.put_bytes(order.preview_image.image_path, _portrait_jpeg_bytes(color=(210, 84, 50)))
        storage.put_bytes(order.final_render.image_path, _portrait_jpeg_bytes(color=(40, 92, 210)))
        print_order = PrintOrder(
            order_id=order.id,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            payment_status="paid",
            status="preparing_asset",
            charged_amount_cents=4499,
            recipient_json=_recipient(),
        )
        db.add(print_order)
        db.commit()

        fulfilled = PrintService(storage=storage).fulfill_paid_print_order(db, print_order.id)

        assert fulfilled is not None
        assert fulfilled.print_asset_path is not None
        with Image.open(storage.path_for(fulfilled.print_asset_path)) as image:
            center = image.getpixel((image.width // 2, image.height // 2))
        assert center[2] > center[0]


def test_print_prepress_outputs_exact_launch_sizes_with_300_dpi(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.print_service.EmailService",
        lambda: SimpleNamespace(send_print_status=lambda **_: None),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            printful_api_key="fake-key",
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        expected_sizes: dict[str, tuple[int, int]] = {}
        for option in visible_print_options():
            print_order = PrintOrder(
                order_id=order.id,
                provider="fake_printful",
                sku=option.sku,
                provider_variant_id=str(option.provider_variant_id),
                payment_status="paid",
                status="preparing_asset",
                charged_amount_cents=option.charged_amount_cents,
                recipient_json={**_recipient(), "email": user.email},
            )
            db.add(print_order)
            db.commit()
            fulfilled = PrintService(storage=storage).fulfill_paid_print_order(db, print_order.id)
            assert fulfilled is not None
            assert fulfilled.print_asset_path is not None
            expected_sizes[option.sku] = (option.target_width_px, option.target_height_px)
            with Image.open(storage.path_for(fulfilled.print_asset_path)) as image:
                assert image.size == expected_sizes[option.sku]
                assert image.info["dpi"] == (300, 300)


def test_visible_print_prep_preserves_full_2x3_preview_frame_without_fill() -> None:
    source = _corner_marker_png_bytes()
    prepress = PrintPrepService()

    assert [option.sku for option in visible_print_options()] == [
        "poster_8x12",
        "poster_12x18",
        "poster_16x24",
    ]
    assert get_print_option("poster_8x10").sku == "poster_8x10"

    for option in visible_print_options():
        rendered = prepress.render(source, option)
        with Image.open(io.BytesIO(rendered)) as image:
            assert image.size == (option.target_width_px, option.target_height_px)
            width, height = image.size
            sample = {
                "top_left": image.getpixel((int(width * 0.025), int(height * 0.025))),
                "top_right": image.getpixel((int(width * 0.975), int(height * 0.025))),
                "bottom_left": image.getpixel((int(width * 0.025), int(height * 0.975))),
                "bottom_right": image.getpixel((int(width * 0.975), int(height * 0.975))),
            }
            assert sample["top_left"][0] > 170 and sample["top_left"][1] < 80 and sample["top_left"][2] < 80
            assert sample["top_right"][1] > 160 and sample["top_right"][0] < 100 and sample["top_right"][2] < 100
            assert sample["bottom_left"][2] > 170 and sample["bottom_left"][0] < 100 and sample["bottom_left"][1] < 110
            assert (
                sample["bottom_right"][0] > 160
                and sample["bottom_right"][1] > 150
                and sample["bottom_right"][2] < 100
            )


def test_print_package_waits_for_hd_final_before_preparing_print(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.print_service.EmailService",
        lambda: SimpleNamespace(send_print_status=lambda **_: None),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            printful_api_key="fake-key",
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        storage.put_bytes("previews/source.jpg", _portrait_jpeg_bytes())
        preview = _ready_preview(db)
        order = Order(
            upload_id=preview.preview_set.upload_id,
            preview_image_id=preview.id,
            product_type="print_package",
            payment_status="paid",
            render_status="queued",
        )
        print_order = PrintOrder(
            order=order,
            provider="fake_printful",
            sku="poster_12x18",
            provider_variant_id="3876",
            payment_status="paid",
            status="checkout_pending",
            charged_amount_cents=4999,
            recipient_json=_recipient(),
        )
        db.add_all([order, print_order])
        db.commit()

        PrintService(storage=storage).start_paid_fulfillment(db, print_order)

        assert print_order.status == "preparing_asset"
        assert print_order.print_asset_path is None


def test_print_fulfillment_waits_for_valid_final_source(monkeypatch, tmp_path) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr(
        "app.services.print_service.EmailService",
        lambda: SimpleNamespace(send_print_status=lambda **_: None),
    )
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        order.final_render.image_path = order.preview_image.watermarked_path
        print_order = PrintOrder(
            order_id=order.id,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            payment_status="paid",
            status="preparing_asset",
            charged_amount_cents=4499,
            recipient_json={**_recipient(), "email": user.email},
        )
        db.add(print_order)
        db.commit()

        fulfilled = PrintService(storage=storage).fulfill_paid_print_order(db, print_order.id)

        assert fulfilled is not None
        assert fulfilled.status == "preparing_asset"
        assert fulfilled.print_asset_path is None


def test_order_response_exposes_signed_print_proof_url(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr("app.services.storage.settings.api_base_url", "http://testserver")

    Session = _session_factory()
    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        storage.put_bytes("prints/order/proof.jpg", _portrait_jpeg_bytes(size=(2400, 3600)))
        print_order = PrintOrder(
            order_id=order.id,
            provider="fake_printful",
            sku="poster_8x12",
            provider_variant_id="48490",
            payment_status="paid",
            status="draft",
            charged_amount_cents=4499,
            recipient_json={**_recipient(), "email": user.email},
            print_asset_path="prints/order/proof.jpg",
        )
        db.add(print_order)
        db.commit()

        response = order_routes._order_out(order)

        assert response.print_orders[0].print_proof_url is not None
        assert "/api/files/prints/order/proof.jpg" in response.print_orders[0].print_proof_url


def test_print_service_recovers_duplicate_external_id_failure(monkeypatch, tmp_path, caplog) -> None:
    Session = _session_factory()
    sent_emails: list[dict] = []

    class FakeEmailService:
        def send_print_status(self, **kwargs):
            sent_emails.append(kwargs)

    class FakeProviderClient:
        unavailable = True

        def get_order_by_external_id(self, external_id: str) -> dict:
            assert external_id == "po_duplicate"
            if self.unavailable:
                raise RuntimeError("private-provider-marker")
            return {"id": 1592256018, "status": "archived"}

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr("app.services.print_service.EmailService", FakeEmailService)
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )
    monkeypatch.setattr(PrintService, "_provider_client", lambda self: FakeProviderClient())

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        print_order = PrintOrder(
            id="po_duplicate",
            order_id=order.id,
            provider="printful",
            sku="poster_12x18",
            provider_variant_id="3876",
            payment_status="paid",
            status="failed",
            charged_amount_cents=4400,
            recipient_json={"email": user.email},
            provider_error_message="Printful API error: Order with this External ID already exists",
        )
        db.add(print_order)
        db.commit()

        service = PrintService(storage=storage)
        service.recover_duplicate_external_id_failures(db, order)
        assert "type=RuntimeError" in caplog.text and "private-provider-marker" not in caplog.text
        assert print_order.status == "failed" and not sent_emails
        FakeProviderClient.unavailable = False
        service.recover_duplicate_external_id_failures(db, order)

        assert print_order.provider_order_id == "1592256018"
        assert print_order.status == "draft"
        assert print_order.provider_error_message is None
        assert sent_emails[0]["subject"] == "Your dog portrait print order was received"


def test_printful_client_uploads_file_data_before_creating_order(monkeypatch) -> None:
    requests: list[tuple[str, dict]] = []

    class FakeResponse:
        is_error = False
        text = ""

        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class FakeHttpClient:
        def post(self, url: str, *, headers: dict, json: dict | None = None):
            requests.append((url, json or {}))
            if url.endswith("/files"):
                return FakeResponse({"result": {"id": 12345, "filename": "print.jpg"}})
            if url.endswith("/orders"):
                return FakeResponse({"result": {"id": 67890, "status": "draft"}})
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="printful",
            printful_api_key="fake-key",
            printful_store_id=None,
            printful_confirm_orders=False,
        ),
    )

    client = PrintfulClient()
    client._client = FakeHttpClient()

    result = client.create_order(
        external_id="po_test",
        recipient={"name": "Owner", "address1": "1 Main St", "city": "Austin", "country_code": "US", "zip": "78701"},
        variant_id=48490,
        shipping="STANDARD",
        file_data=b"jpeg-bytes",
        filename="print.jpg",
        confirm=False,
    )

    assert result["id"] == 67890
    assert requests[0][0] == "https://api.printful.com/files"
    assert requests[0][1]["filename"] == "print.jpg"
    assert requests[0][1]["data"] == base64.b64encode(b"jpeg-bytes").decode("ascii")
    assert requests[1][0] == "https://api.printful.com/orders"
    assert requests[1][1]["items"][0]["files"] == [{"type": "default", "id": 12345}]
    assert requests[1][1]["shipping"] == "STANDARD"


def test_printful_client_recovers_existing_order_after_duplicate_external_id(monkeypatch) -> None:
    requests: list[tuple[str, dict | None]] = []

    class FakeResponse:
        text = ""

        def __init__(self, payload: dict, *, is_error: bool = False) -> None:
            self._payload = payload
            self.is_error = is_error

        def json(self) -> dict:
            return self._payload

    class FakeHttpClient:
        def post(self, url: str, *, headers: dict, json: dict | None = None):
            requests.append((url, json or {}))
            if url.endswith("/files"):
                return FakeResponse({"result": {"id": 12345, "filename": "print.jpg"}})
            if url.endswith("/orders"):
                return FakeResponse(
                    {"error": {"message": "Order with this External ID already exists"}},
                    is_error=True,
                )
            raise AssertionError(f"Unexpected URL: {url}")

        def get(self, url: str, *, headers: dict):
            requests.append((url, None))
            if url.endswith("/orders/@po_test"):
                return FakeResponse({"result": {"id": 67890, "status": "draft"}})
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(
        "app.services.printful_client.settings",
        SimpleNamespace(
            print_provider="printful",
            printful_api_key="fake-key",
            printful_store_id=None,
            printful_confirm_orders=False,
        ),
    )

    client = PrintfulClient()
    client._client = FakeHttpClient()

    result = client.create_order(
        external_id="po_test",
        recipient={"name": "Owner", "address1": "1 Main St", "city": "Austin", "country_code": "US", "zip": "78701"},
        variant_id=48490,
        shipping="STANDARD",
        file_data=b"jpeg-bytes",
        filename="print.jpg",
        confirm=False,
    )

    assert result == {"id": 67890, "status": "draft"}
    assert requests[-1] == ("https://api.printful.com/orders/@po_test", None)


def test_printful_shipped_webhook_sends_tracking_email_once(monkeypatch, tmp_path) -> None:
    Session = _session_factory()
    sent_emails: list[dict] = []

    class FakeEmailService:
        def send_print_status(self, **kwargs):
            sent_emails.append(kwargs)

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    monkeypatch.setattr("app.services.print_service.EmailService", FakeEmailService)
    monkeypatch.setattr(
        "app.services.print_service.settings",
        SimpleNamespace(
            print_provider="fake_printful",
            printful_store_id=None,
            printful_confirm_orders=False,
            hd_download_link_ttl_seconds=604800,
            run_jobs_inline=True,
            printful_api_key="fake-key",
            app_env="test",
            printful_webhook_secret="secret",
            web_base_url="https://portrait.example.com",
        ),
    )

    with Session() as db:
        storage = StorageService(str(tmp_path))
        user, order = _rendered_order(db, storage)
        print_order = PrintOrder(
            order_id=order.id,
            provider="fake_printful",
            provider_order_id="pf_123",
            sku="poster_12x18",
            payment_status="paid",
            status="submitted",
            charged_amount_cents=4400,
            recipient_json={"email": user.email},
        )
        db.add(print_order)
        db.commit()

        event = {
            "id": "evt_printful_shipped",
            "type": "package_shipped",
            "data": {
                "id": "pf_123",
                "status": "fulfilled",
                "shipments": [{"tracking_url": "https://carrier.test/track", "tracking_number": "1Z999"}],
            },
        }

        PrintService(storage=storage).sync_printful_event(db, event)
        PrintService(storage=storage).sync_printful_event(db, event)

        assert len(sent_emails) == 1
        assert sent_emails[0]["subject"] == "Your dog portrait print has shipped"
        assert sent_emails[0]["tracking_url"] == "https://carrier.test/track"
