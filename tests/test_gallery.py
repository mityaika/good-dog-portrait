from __future__ import annotations

import io
import zipfile

import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.api.routes.orders as order_routes
from app.api.routes.gallery import download_gallery_finals_zip, gallery
from app.api.routes.orders import (
    get_final_share_file,
    list_orders,
    remove_failed_order_from_gallery,
    resume_paid_order_render,
    retry_failed_order_checkout,
)
from app.models import Base, FinalRender, Order, PreviewImage, PreviewSet, Upload, User
from app.security import create_order_access_token
from app.services.storage import StorageService, object_key


def _session_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _jpeg_bytes(color: tuple[int, int, int] = (80, 90, 100), size: tuple[int, int] = (1024, 1536)) -> bytes:
    image = Image.new("RGB", size, color)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=92)
    return output.getvalue()


def _paid_order_fixture(db, *, user: User, render_status: str = "rendered") -> Order:
    upload = Upload(
        user=user,
        source_path="uploads/original.jpg",
        normalized_path="uploads/normalized.jpg",
        face_crop_path="uploads/face-crop.jpg",
        validation_status="accepted",
        validation_payload={},
    )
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
        render_status=render_status,
    )
    db.add_all([user, upload, preview_set, preview_image, order])
    db.commit()
    return order


def test_paid_gallery_uses_final_derived_thumbnail(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    storage = StorageService(str(tmp_path))
    storage.put_bytes("previews/source.jpg", _jpeg_bytes((20, 30, 40)))
    storage.put_bytes("finals/ord/gallery-final.jpg", _jpeg_bytes((180, 150, 120)))

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.render_status = "rendered"
        db.add(
            FinalRender(
                order=order,
                image_path="finals/ord/gallery-final.jpg",
                format="jpeg",
                width=1024,
                height=1536,
            )
        )
        db.commit()

        items = gallery(db=db, user=user)

        assert len(items) == 1
        item = items[0]
        assert item.gallery_image_kind == "final_thumbnail"
        assert item.gallery_thumbnail_url is not None
        assert item.style_name == "Renaissance Noble"
        assert object_key("finals", order.id, "gallery-thumb.jpg") in item.gallery_thumbnail_url
        assert "watermarked" not in item.gallery_thumbnail_url
        assert item.order.final_render is not None
        with Image.open(storage.path_for(object_key("finals", order.id, "gallery-thumb.jpg"))) as thumbnail:
            assert thumbnail.size == (480, 720)


def test_gallery_download_zip_includes_only_owner_paid_rendered_finals(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    storage = StorageService(str(tmp_path))
    owner_final = _jpeg_bytes((180, 150, 120))
    pending_final = _jpeg_bytes((60, 70, 80))
    other_final = _jpeg_bytes((20, 30, 40))
    storage.put_bytes("finals/owner/rendered.jpg", owner_final)
    storage.put_bytes("finals/owner/pending.jpg", pending_final)
    storage.put_bytes("finals/other/rendered.jpg", other_final)

    Session = _session_factory()
    with Session() as db:
        owner = User(email="owner@example.com")
        other = User(email="other@example.com")
        rendered_order = _paid_order_fixture(db, user=owner)
        pending_order = _paid_order_fixture(db, user=owner, render_status="queued")
        other_order = _paid_order_fixture(db, user=other)
        db.add_all(
            [
                FinalRender(
                    order=rendered_order,
                    image_path="finals/owner/rendered.jpg",
                    format="jpeg",
                    width=1024,
                    height=1536,
                ),
                FinalRender(
                    order=pending_order,
                    image_path="finals/owner/pending.jpg",
                    format="jpeg",
                    width=1024,
                    height=1536,
                ),
                FinalRender(
                    order=other_order,
                    image_path="finals/other/rendered.jpg",
                    format="jpeg",
                    width=1024,
                    height=1536,
                ),
            ]
        )
        db.commit()

        response = download_gallery_finals_zip(db=db, user=owner)

        assert response.media_type == "application/zip"
        assert response.headers["content-disposition"] == 'attachment; filename="dog-portrait-gallery.zip"'
        with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
            names = archive.namelist()
            assert len(names) == 1
            assert names[0].endswith(f"renaissance-noble-{rendered_order.id}.jpg")
            assert archive.read(names[0]) == owner_final


def test_gallery_download_zip_returns_404_without_rendered_finals(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("finals/owner/pending.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        owner = User(email="owner@example.com")
        pending_order = _paid_order_fixture(db, user=owner, render_status="queued")
        db.add(
            FinalRender(
                order=pending_order,
                image_path="finals/owner/pending.jpg",
                format="jpeg",
                width=1024,
                height=1536,
            )
        )
        db.commit()

        with pytest.raises(Exception) as exc_info:
            download_gallery_finals_zip(db=db, user=owner)

        assert exc_info.value.status_code == 404


def test_paid_owner_can_fetch_protected_final_share_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    final_key = "finals/ord/protected-share.jpg"
    final_bytes = _jpeg_bytes((180, 150, 120))
    StorageService(str(tmp_path)).put_bytes(final_key, final_bytes)

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        response = get_final_share_file(order.id, db=db, user=user)

        assert response.body == final_bytes
        assert response.media_type == "image/jpeg"
        assert response.headers["cache-control"] == "private, no-store"


def test_protected_final_share_file_allows_valid_order_access_token(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    final_key = "finals/ord/token-share.jpg"
    final_bytes = _jpeg_bytes((120, 160, 190))
    StorageService(str(tmp_path)).put_bytes(final_key, final_bytes)

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        response = get_final_share_file(
            order.id,
            session_id=None,
            access_token=create_order_access_token(order.id),
            db=db,
            user=None,
        )

        assert response.body == final_bytes


def test_protected_final_share_file_allows_order_token(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    final_key = "finals/ord/session-share.jpg"
    final_bytes = _jpeg_bytes((90, 120, 170))
    StorageService(str(tmp_path)).put_bytes(final_key, final_bytes)

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.stripe_session_id = "cs_test_paid_share"
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        response = get_final_share_file(
            order.id,
            session_id=None,
            access_token=create_order_access_token(order.id),
            db=db,
            user=None,
        )

        assert response.body == final_bytes


@pytest.mark.parametrize(
    ("payment_status", "render_status"),
    [
        ("pending", "rendered"),
        ("failed", "rendered"),
        ("paid", "queued"),
    ],
)
def test_protected_final_share_file_rejects_non_ready_orders(
    monkeypatch,
    tmp_path,
    payment_status: str,
    render_status: str,
) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    final_key = "finals/ord/unpaid-share.jpg"
    StorageService(str(tmp_path)).put_bytes(final_key, _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.payment_status = payment_status
        order.render_status = render_status
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        with pytest.raises(Exception) as exc_info:
            get_final_share_file(order.id, db=db, user=user)

        assert exc_info.value.status_code == 404


def test_protected_final_share_file_requires_owner(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    final_key = "finals/ord/owner-share.jpg"
    StorageService(str(tmp_path)).put_bytes(final_key, _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        owner = User(email="owner@example.com")
        other = User(email="other@example.com")
        order = _paid_order_fixture(db, user=owner)
        db.add_all([other, FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536)])
        db.commit()

        with pytest.raises(Exception) as exc_info:
            get_final_share_file(order.id, db=db, user=other)

        assert exc_info.value.status_code == 404


def test_protected_final_share_file_rejects_preview_or_watermark_paths(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("previews/watermarked.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.render_status = "rendered"
        db.add(
            FinalRender(
                order=order,
                image_path=order.preview_image.watermarked_path,
                format="jpeg",
                width=1024,
                height=1536,
            )
        )
        db.commit()

        with pytest.raises(Exception) as exc_info:
            get_final_share_file(order.id, db=db, user=user)

        assert exc_info.value.status_code == 404


def test_pending_gallery_item_reconciles_paid_stripe_order(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    storage = StorageService(str(tmp_path))
    storage.put_bytes("previews/source.jpg", _jpeg_bytes((20, 30, 40)))
    storage.put_bytes("finals/ord/gallery-final.jpg", _jpeg_bytes((180, 150, 120)))

    class FakeBillingService:
        def reconcile_stripe_checkout_session(self, db, *, order, session_id=None):
            order.payment_status = "paid"
            db.commit()
            return order

    class FakeFinalRenderDispatcher:
        def start_for_paid_order(self, db, order: Order) -> None:
            db.commit()

    monkeypatch.setattr(order_routes, "BillingService", FakeBillingService)
    monkeypatch.setattr(order_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.payment_status = "pending"
        order.render_status = "rendered"
        db.add(
            FinalRender(
                order=order,
                image_path="finals/ord/gallery-final.jpg",
                format="jpeg",
                width=1024,
                height=1536,
            )
        )
        db.commit()

        item = gallery(db=db, user=user)[0]

        assert item.order.payment_status == "paid"
        assert item.gallery_image_kind == "final_thumbnail"
        assert item.order.final_render is not None


def test_list_orders_reconciles_paid_pending_stripe_order(monkeypatch) -> None:
    class FakeBillingService:
        def reconcile_stripe_checkout_session(self, db, *, order, session_id=None):
            order.payment_status = "paid"
            db.commit()
            return order

    class FakeFinalRenderDispatcher:
        def start_for_paid_order(self, db, order: Order) -> None:
            db.commit()

    monkeypatch.setattr(order_routes, "BillingService", FakeBillingService)
    monkeypatch.setattr(order_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.payment_status = "pending"
        order.stripe_session_id = "cs_test_paid_pending"
        db.commit()

        items = list_orders(db=db, user=user)

        assert items[0].payment_status == "paid"


def test_paid_gallery_support_needed_when_final_is_missing(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("previews/source.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.render_status = "rendered"
        db.commit()

        item = gallery(db=db, user=user)[0]

        assert item.gallery_image_kind == "support_needed"
        assert item.gallery_thumbnail_url is None
        assert item.order.final_render is None


def test_paid_gallery_keeps_preview_available_while_final_is_queued(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("previews/source.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        _paid_order_fixture(db, user=user, render_status="queued")

        item = gallery(db=db, user=user)[0]

        assert item.gallery_image_kind == "pending"
        assert item.gallery_thumbnail_url is None
        assert "previews/source" in item.preview_image_url


def test_paid_gallery_recovers_stale_rendering_order(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("previews/source.jpg", _jpeg_bytes())

    started_orders: list[tuple[str, str]] = []

    class FakeFinalRenderDispatcher:
        def start_for_paid_order(self, db, order: Order) -> None:
            started_orders.append((order.id, order.render_status))
            order.render_status = "queued"
            db.commit()

    monkeypatch.setattr("app.api.routes.gallery.FinalRenderDispatcher", FakeFinalRenderDispatcher)

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user, render_status="rendering")
        db.commit()

        item = gallery(db=db, user=user)[0]

        assert started_orders == [(order.id, "rendering")]
        assert item.order.render_status == "queued"
        assert item.gallery_image_kind == "pending"


def test_paid_gallery_can_resume_stalled_render(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("previews/source.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user, render_status="failed")
        order.final_render = None
        db.commit()

        item = gallery(db=db, user=user)[0]

        assert item.gallery_image_kind == "pending"
        assert item.can_resume_render is True
        assert item.can_complete_payment is False


def test_pending_gallery_can_complete_payment(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("previews/source.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user, render_status="not_started")
        order.payment_status = "pending"
        order.checkout_url = "https://checkout.stripe.com/c/pay/test"
        db.commit()

        item = gallery(db=db, user=user)[0]

        assert item.can_complete_payment is True
        assert item.can_retry_payment is False
        assert item.can_resume_render is False
        assert item.can_remove is True


def test_paid_gallery_rejects_watermarked_final_path(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    storage = StorageService(str(tmp_path))
    storage.put_bytes("previews/source.jpg", _jpeg_bytes())
    storage.put_bytes("previews/watermarked.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.render_status = "rendered"
        db.add(FinalRender(order=order, image_path="previews/watermarked.jpg", format="jpeg", width=1024, height=1536))
        db.commit()

        item = gallery(db=db, user=user)[0]

        assert item.gallery_image_kind == "support_needed"
        assert item.gallery_thumbnail_url is None
        assert item.order.final_render is None


def test_failed_payment_gallery_item_has_recovery_actions(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    StorageService(str(tmp_path)).put_bytes("previews/source.jpg", _jpeg_bytes())

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.payment_status = "failed"
        order.render_status = "not_started"
        db.commit()

        item = gallery(db=db, user=user)[0]

        assert item.gallery_image_kind == "payment_failed"
        assert item.can_complete_payment is False
        assert item.can_retry_payment is True
        assert item.can_remove is True
        assert "previews/source" in item.preview_image_url


def test_failed_payment_can_be_retried_without_real_stripe(monkeypatch) -> None:
    Session = _session_factory()
    started_orders: list[tuple[str, str]] = []

    class FakeFinalRenderDispatcher:
        def start_for_checkout(self, db, order: Order) -> None:
            started_orders.append((order.id, order.payment_status))
            order.render_status = "queued"
            db.commit()

    monkeypatch.setattr(order_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)
    monkeypatch.setattr(
        "app.services.billing.settings",
        type(
            "Settings",
            (),
            {
                "app_env": "development",
                "checkout_mode": "dev_stripe",
                "api_base_url": "http://testserver",
                "web_base_url": "http://localhost:4210",
            },
        )(),
    )

    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.payment_status = "failed"
        db.commit()

        response = retry_failed_order_checkout(order.id, _csrf=None, db=db, user=user)
        retry_order = db.get(Order, response.order_id)

        assert response.payment_status == "pending"
        assert response.checkout_url.startswith("http://testserver/api/checkout/dev/")
        assert retry_order.user_id == user.id
        assert retry_order.preview_image_id == order.preview_image_id
        assert started_orders == [(retry_order.id, "pending")]


def test_paid_order_render_can_be_resumed(monkeypatch) -> None:
    Session = _session_factory()
    started_orders: list[tuple[str, str]] = []

    class FakeFinalRenderDispatcher:
        def start_for_paid_order(self, db, order: Order) -> None:
            started_orders.append((order.id, order.render_status))
            order.render_status = "queued"
            db.commit()

    monkeypatch.setattr(order_routes, "FinalRenderDispatcher", FakeFinalRenderDispatcher)

    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user, render_status="failed")

        response = resume_paid_order_render(order.id, _csrf=None, db=db, user=user)

        assert response.payment_status == "paid"
        assert response.render_status == "queued"
        assert started_orders == [(order.id, "failed")]


def test_resume_render_rejects_unpaid_order() -> None:
    Session = _session_factory()

    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user, render_status="not_started")
        order.payment_status = "pending"
        db.commit()

        with pytest.raises(Exception) as exc_info:
            resume_paid_order_render(order.id, _csrf=None, db=db, user=user)

        assert exc_info.value.status_code == 400
        assert "Only paid orders" in exc_info.value.detail


def test_failed_payment_can_be_removed_from_gallery() -> None:
    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user)
        order.payment_status = "failed"
        db.commit()
        order_id = order.id

        response = remove_failed_order_from_gallery(order.id, _csrf=None, db=db, user=user)

        assert response.status_code == 204
        assert db.get(Order, order_id) is None


def test_pending_not_started_order_can_be_removed_from_gallery(monkeypatch) -> None:
    Session = _session_factory()
    expired_orders: list[str] = []

    class FakeBillingService:
        def expire_open_checkout_session(self, db, *, order: Order):
            expired_orders.append(order.id)
            order.payment_status = "failed"
            db.commit()
            return order

    monkeypatch.setattr(order_routes, "BillingService", FakeBillingService)

    with Session() as db:
        user = User(email="owner@example.com")
        order = _paid_order_fixture(db, user=user, render_status="not_started")
        order.payment_status = "pending"
        order.checkout_url = "https://checkout.stripe.com/c/pay/test"
        db.commit()
        order_id = order.id

        response = remove_failed_order_from_gallery(order.id, _csrf=None, db=db, user=user)

        assert response.status_code == 204
        assert db.get(Order, order_id) is None
        assert expired_orders == [order_id]


def test_gallery_dedupes_orders_for_same_preview_image(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    storage = StorageService(str(tmp_path))
    storage.put_bytes("previews/source.jpg", _jpeg_bytes((20, 30, 40)))
    storage.put_bytes("finals/ord/older-final.jpg", _jpeg_bytes((180, 150, 120)))
    storage.put_bytes("finals/ord/newer-final.jpg", _jpeg_bytes((200, 170, 140)))

    Session = _session_factory()
    with Session() as db:
        user = User(email="owner@example.com")
        upload = Upload(
            user=user,
            source_path="uploads/original.jpg",
            normalized_path="uploads/normalized.jpg",
            face_crop_path="uploads/face-crop.jpg",
            validation_status="accepted",
            validation_payload={},
        )
        preview_set = PreviewSet(upload=upload, selected_style="rococo_gold", presentation="neutral")
        preview_image = PreviewImage(
            preview_set=preview_set,
            style_key="rococo_gold",
            slot_index=2,
            image_path="previews/source.jpg",
            watermarked_path="previews/watermarked.jpg",
        )
        failed = Order(
            user=user,
            upload=upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="failed",
            render_status="not_started",
        )
        older_paid = Order(
            user=user,
            upload=upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="paid",
            render_status="rendered",
        )
        newer_paid = Order(
            user=user,
            upload=upload,
            preview_image=preview_image,
            product_type="digital",
            payment_status="paid",
            render_status="rendered",
        )
        db.add_all(
            [
                user,
                upload,
                preview_set,
                preview_image,
                failed,
                older_paid,
                newer_paid,
                FinalRender(
                    order=older_paid,
                    image_path="finals/ord/older-final.jpg",
                    format="jpeg",
                    width=1024,
                    height=1536,
                ),
                FinalRender(
                    order=newer_paid,
                    image_path="finals/ord/newer-final.jpg",
                    format="jpeg",
                    width=1024,
                    height=1536,
                ),
            ]
        )
        db.commit()

        failed.created_at = failed.created_at.replace(year=2026, month=4, day=27, hour=13, minute=18)
        older_paid.created_at = older_paid.created_at.replace(year=2026, month=4, day=30, hour=1, minute=28)
        newer_paid.created_at = newer_paid.created_at.replace(year=2026, month=4, day=30, hour=1, minute=29)
        db.commit()

        items = gallery(db=db, user=user)

        assert len(items) == 1
        assert items[0].order.id == newer_paid.id
        assert items[0].gallery_image_kind == "final_thumbnail"
