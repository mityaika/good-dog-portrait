from __future__ import annotations

import io

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import get_db
from app.main import app
from app.models import Base, FinalRender, Order, PreviewImage, PreviewSet, Upload, User
from app.services.share import PreviewShareService
from app.services.storage import StorageService
from app.services.watermark import WatermarkService


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _preview_fixture(db) -> PreviewImage:
    user = User(email="owner@example.com")
    upload = Upload(
        user=user,
        source_path="uploads/private-source.jpg",
        normalized_path="uploads/private-normalized.jpg",
        validation_status="accepted",
        validation_payload={},
    )
    preview_set = PreviewSet(upload=upload, selected_style="renaissance_noble", presentation="neutral", status="ready")
    preview_image = PreviewImage(
        preview_set=preview_set,
        style_key="renaissance_noble",
        slot_index=0,
        image_path="previews/private-raw.jpg",
        watermarked_path="previews/shared-watermarked.jpg",
    )
    order = Order(
        user=user,
        upload=upload,
        preview_image=preview_image,
        product_type="digital",
        payment_status="paid",
        render_status="rendered",
        customer_email="owner@example.com",
    )
    final_render = FinalRender(order=order, image_path="finals/private-hd.jpg", format="jpeg", width=1024, height=1536)
    db.add_all([user, upload, preview_set, preview_image, order, final_render])
    db.commit()
    return preview_image


def _jpeg_bytes() -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (900, 1200), (42, 35, 30)).save(output, format="JPEG")
    return output.getvalue()


def test_share_creation_is_idempotent_and_uses_public_share_url(monkeypatch, tmp_path) -> None:
    Session = _session_factory()
    monkeypatch.setattr("app.services.share.settings.public_site_url", "https://portrait.example.com")
    with Session() as db:
        preview_image = _preview_fixture(db)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app)
            first = client.post(f"/api/previews/images/{preview_image.id}/share")
            second = client.post(f"/api/previews/images/{preview_image.id}/share")
        finally:
            app.dependency_overrides.clear()

        assert first.status_code == 200
        assert second.status_code == 200
        first_payload = first.json()
        second_payload = second.json()
        assert first_payload == second_payload
        assert first_payload["preview_image_id"] == preview_image.id
        assert first_payload["share_id"].startswith("shr_")
        assert first_payload["share_url"].startswith("https://portrait.example.com/s/")
        assert first_payload["image_url"].startswith("https://portrait.example.com/api/share/")


def test_public_share_page_metadata_and_image_do_not_expose_private_data(monkeypatch, tmp_path) -> None:
    Session = _session_factory()
    monkeypatch.setattr("app.services.share.settings.public_site_url", "https://portrait.example.com")
    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    (tmp_path / "previews").mkdir()
    StorageService(str(tmp_path)).put_bytes("previews/private-raw.jpg", _jpeg_bytes())
    (tmp_path / "previews" / "shared-watermarked.jpg").write_bytes(b"stale-watermark")
    with Session() as db:
        preview_image = _preview_fixture(db)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app)
            share_payload = client.post(f"/api/previews/images/{preview_image.id}/share").json()
            slug = share_payload["share_url"].rsplit("/", 1)[-1]
            metadata_response = client.get(f"/api/share/{slug}")
            page_response = client.get(f"/s/{slug}")
            image_response = client.get(f"/api/share/{slug}/image")
            missing_response = client.get("/api/share/not-a-real-share/image")
        finally:
            app.dependency_overrides.clear()

        assert metadata_response.status_code == 200
        assert metadata_response.json()["image_url"] == f"https://portrait.example.com/api/share/{slug}/image"
        assert metadata_response.json()["title"] == "See this Renaissance Noble dog portrait preview"
        assert "Try your own Good Dog Portrait portrait" in metadata_response.json()["description"]

        assert page_response.status_code == 200
        assert page_response.headers["x-robots-tag"] == "noindex"
        html = page_response.text
        assert 'property="og:title"' in html
        assert 'property="og:image"' in html
        assert 'name="twitter:card" content="summary_large_image"' in html
        assert f"https://portrait.example.com/api/share/{slug}/image" in html
        assert "Create your dog portrait" in html

        public_text = html + metadata_response.text
        assert "owner@example.com" not in public_text
        assert "private-source" not in public_text
        assert "private-raw" not in public_text
        assert "private-hd" not in public_text

        assert image_response.status_code == 200
        assert image_response.headers["content-type"] == "image/jpeg"
        assert image_response.content != b"stale-watermark"
        assert (tmp_path / "previews" / "shared-watermarked.jpg").read_bytes() == b"stale-watermark"
        share_image_key = PreviewShareService.share_image_key("previews/private-raw.jpg")
        storage = StorageService(str(tmp_path))
        assert storage.exists(share_image_key)
        assert (
            storage.read_bytes(WatermarkService.version_key(share_image_key))
            == WatermarkService.SHARE_VERSION.encode()
        )
        assert missing_response.status_code == 404


def test_preview_share_allows_finished_images_before_full_set_is_ready() -> None:
    Session = _session_factory()
    with Session() as db:
        preview_image = _preview_fixture(db)
        preview_image.preview_set.status = "rendering"
        db.commit()

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            client = TestClient(app)
            rendering = client.post(f"/api/previews/images/{preview_image.id}/share")
            preview_image.preview_set.status = "failed"
            db.commit()
            failed = client.post(f"/api/previews/images/{preview_image.id}/share")
            missing = client.post("/api/previews/images/pi_missing/share")
        finally:
            app.dependency_overrides.clear()

        assert rendering.status_code == 200
        assert failed.status_code == 200
        assert failed.json() == rendering.json()
        assert missing.status_code == 404


def test_preview_share_rejects_partial_preview_images() -> None:
    Session = _session_factory()
    with Session() as db:
        preview_image = _preview_fixture(db)
        preview_image.render_status = "partial"
        preview_image.preview_set.status = "rendering"
        db.commit()

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            response = TestClient(app).post(f"/api/previews/images/{preview_image.id}/share")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 400
        assert response.json()["detail"] == "Preview image is not ready yet."
