from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import admin, previews, uploads
from app.config import settings
from app.database import get_db
from app.main import app
from app.models import AuditLog, Base, Order, PreviewImage, PreviewSet, Upload, User
from app.observability import metric_event
from app.schemas import ValidationResult
from app.services.cleanup_types import CleanupRejected, PreparedPhoto
from app.test_traffic import TEST_BROWSER_COOKIE


@pytest.fixture
def api(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    def session():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = session
    monkeypatch.setattr(settings, "local_storage_root", str(tmp_path))
    monkeypatch.setattr(settings, "s3_endpoint", None)
    monkeypatch.setattr(settings, "run_jobs_inline", False)
    monkeypatch.setattr(previews, "render_preview_slot_task", SimpleNamespace(delay=lambda *args: None))
    try:
        yield TestClient(app), factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def mock_validation(monkeypatch, accepted):
    validation = ValidationResult(allowed=accepted, dog_count=1, quality_score=90, face_visible=True)

    class Validator:
        metrics = []

        async def validate(self, **kwargs):
            return validation

        async def prepare(self, **kwargs):
            if not accepted:
                raise CleanupRejected("Test rejection")
            return PreparedPhoto(b"reference", b"face", b"thumbnail", "none", validation, 100, 100)

    monkeypatch.setattr(uploads, "DogValidationService", Validator)
    monkeypatch.setattr(uploads, "ReferencePreparationService", Validator)
    monkeypatch.setattr(uploads.ImagePrepService, "prepare", lambda *args, **kwargs: ("ref.jpg", "face.jpg"))


@pytest.mark.parametrize("prepared", [True, False])
@pytest.mark.parametrize("accepted", [True, False])
def test_signed_out_upload_marker_persists_and_does_not_leak(api, monkeypatch, prepared, accepted):
    client, factory = api
    monkeypatch.setattr(settings, "photo_cleanup_enabled", prepared)
    mock_validation(monkeypatch, accepted)
    client.cookies.set(TEST_BROWSER_COOKIE, "1")
    for is_test in (True, False):
        response = client.post("/api/uploads/dog-photo", files={"file": ("dog.jpg", b"fake", "image/jpeg")})
        assert response.status_code == (200 if accepted else 422)
        payload = response.json() if accepted else response.json()["detail"]
        with factory() as db:
            upload = db.get(Upload, payload["upload_id"])
            assert upload.user_id is None
            assert upload.is_test is is_test
            logs = db.scalars(select(AuditLog).where(AuditLog.entity_id == upload.id)).all()
            assert logs and all(log.is_test is is_test for log in logs)
            assert any(log.event_name == "upload_started" for log in logs)
        client.cookies.clear()


@pytest.mark.parametrize("marked_upload", [True, False])
def test_preview_reroll_and_worker_keep_marker_without_browser_cookie(api, marked_upload):
    client, factory = api
    with factory() as db:
        upload = Upload(source_path="test.jpg", validation_status="accepted", validation_payload={},
                        is_test=marked_upload)
        db.add(upload)
        db.commit()
        upload_id = upload.id
    if not marked_upload:
        client.cookies.set(TEST_BROWSER_COOKIE, "1")
    response = client.post("/api/previews", json={"upload_id": upload_id, "style": "rococo_gold"})
    assert response.status_code == 200
    preview_id = response.json()["preview_set_id"]
    if client.cookies.get(TEST_BROWSER_COOKIE):
        client.cookies.delete(TEST_BROWSER_COOKIE)
    reroll = client.post(f"/api/previews/{preview_id}/reroll")
    assert reroll.status_code == 200
    blocked = client.post(f"/api/previews/{preview_id}/reroll")
    assert blocked.status_code == 401
    assert blocked.json()["detail"]["code"] == "verification_required"
    with factory() as db:
        for preview in db.scalars(select(PreviewSet)).all():
            assert preview.is_test
            # No request context here, as in a Celery task after the browser has left.
            metric_event(db, "preview_generated", entity_type="preview_set", entity_id=preview.id)
        image = PreviewImage(preview_set_id=preview_id, slot_index=0, style_key="rococo_gold",
                             image_path="image.jpg", watermarked_path="wm.jpg")
        db.add(image)
        db.flush()
        order = Order(upload_id=upload_id, preview_image_id=image.id, product_type="digital")
        db.add(order)
        db.flush()
        metric_event(db, "preview_selected", entity_type="preview_image", entity_id=image.id)
        metric_event(db, "checkout_paid", entity_type="order", entity_id=order.id)
        db.commit()
        assert all(log.is_test for log in db.scalars(select(AuditLog)).all())
        metric_event(db, "customer_event")
        db.commit()
        assert admin.metrics(db, User(email="admin@example.com")) == {"customer_event": 1}


def test_logout_keeps_browser_preference_and_api_prevents_beacon_injection(api):
    client, _ = api
    client.cookies.set(TEST_BROWSER_COOKIE, "1")
    response = client.post("/api/auth/logout")
    assert response.status_code == 200
    assert client.cookies.get(TEST_BROWSER_COOKIE) == "1"
    assert "no-transform" in response.headers["cache-control"]
    client.cookies.clear()
    assert "no-transform" not in client.get("/api/health").headers.get("cache-control", "")
