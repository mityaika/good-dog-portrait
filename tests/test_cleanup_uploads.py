from __future__ import annotations

import base64
import io
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops, ImageOps
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.routes import uploads
from app.config import settings
from app.database import get_db
from app.main import app
from app.models import AuditLog, Base, Order, PreviewImage, Upload
from app.schemas import ValidationResult
from app.services.cleanup_types import (
    CleanupRejected,
    CleanupUnavailable,
    PreparedPhoto,
)
from app.services.openai_image import OpenAIImageService
from app.services.preview import PreviewService
from app.services.storage import StorageService


@pytest.fixture
def upload_api(monkeypatch, tmp_path):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def get_session():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = get_session
    monkeypatch.setattr(settings, "photo_cleanup_enabled", True)
    monkeypatch.setattr(settings, "local_storage_root", str(tmp_path))
    monkeypatch.setattr(settings, "s3_endpoint", None)
    try:
        yield TestClient(app), factory, tmp_path
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def fake_prepared():
    image = Image.new("RGB", (2048, 1536), (102, 103, 104))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return PreparedPhoto(
        output.getvalue(),
        output.getvalue(),
        b"thumbnail",
        "mask",
        ValidationResult(
            allowed=True,
            dog_count=1,
            human_count=0,
            quality_score=90,
            face_visible=True,
        ),
        2048,
        1536,
    )


def service(monkeypatch, result=None, error=None):
    class FakeService:
        metrics = []

        async def prepare(self, **kwargs):
            if error:
                raise error
            return result

    monkeypatch.setattr(uploads, "ReferencePreparationService", FakeService)


@pytest.mark.parametrize("cleanup", [True, False])
def test_rejected_upload_does_not_log_untrusted_model_text(upload_api, monkeypatch, caplog, cleanup):
    client, factory, _ = upload_api
    monkeypatch.setattr(settings, "photo_cleanup_enabled", cleanup)
    reason = "untrusted-image-text-marker"
    service(monkeypatch, error=CleanupRejected(reason))

    async def reject(self, **kwargs):
        return ValidationResult(allowed=False, quality_score=0, reasons=[reason])

    monkeypatch.setattr(uploads.DogValidationService, "validate", reject)
    caplog.set_level("INFO", logger="dog_portrait")
    result = client.post("/api/uploads/dog-photo", files={"file": ("dog.jpg", b"original", "image/jpeg")})
    assert result.status_code == 422 and reason in result.text
    assert "upload_rejected" in caplog.text and reason not in caplog.text
    with factory() as db:
        payload = db.scalar(select(AuditLog).where(AuditLog.event_name == "upload_rejected")).payload
        assert payload["reason_count"] == 1 and "reasons" not in payload


def test_prepared_upload_keeps_browser_ownership_and_shared_preview_allowance(upload_api, monkeypatch):
    client, factory, _ = upload_api
    service(monkeypatch, result=fake_prepared())
    monkeypatch.setattr(settings, "run_jobs_inline", False)
    published = []
    monkeypatch.setattr("app.api.routes.previews.render_preview_slot_task.delay", lambda *args: published.append(args))
    response = client.post("/api/uploads/dog-photo", files={"file": ("dog.jpg", b"original", "image/jpeg")})
    assert response.status_code == 200
    upload_id = response.json()["upload_id"]
    with factory() as db:
        assert db.get(Upload, upload_id).browser_id == client.cookies["gdp_browser"].split(".")[0]
    outsider = TestClient(app)
    assert outsider.post("/api/previews", json={"upload_id": upload_id, "style": "rococo_gold"}).status_code == 403
    for style in ("rococo_gold", "renaissance_noble"):
        assert client.post("/api/previews", json={"upload_id": upload_id, "style": style}).status_code == 200
    accepted = len(published)
    exhausted = client.post("/api/previews", json={"upload_id": upload_id, "style": "rococo_gold"})
    assert exhausted.status_code == 401
    assert exhausted.json()["detail"]["code"] == "verification_required"
    assert accepted > 0 and len(published) == accepted


def test_upload_saves_png_references_and_separate_signed_thumbnail(
    upload_api, monkeypatch
):
    client, factory, root = upload_api
    prepared = fake_prepared()
    service(monkeypatch, result=prepared)
    response = client.post(
        "/api/uploads/dog-photo", files={"file": ("dog.jpg", b"original", "image/jpeg")}
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["cleanup_method"] == "mask"
    assert "/thumbnail.jpg?" in payload["prepared_thumbnail_url"]
    assert "signature=" in payload["prepared_thumbnail_url"]
    with factory() as db:
        upload = db.get(Upload, payload["upload_id"])
        assert upload.validation_status == "accepted"
        assert upload.normalized_path.endswith("normalized.png")
        assert upload.face_crop_path.endswith("face-crop.png")
        assert (root / upload.normalized_path).read_bytes() == prepared.reference
        assert (root / upload.face_crop_path).read_bytes() == prepared.face
        assert (root / upload.source_path).read_bytes() == b"original"
        assert upload.validation_payload["cleanup"]["width"] == 2048
        # The generation pipeline's references are paths, not format-dependent JPEG assumptions.
        preview = PreviewService().create_preview_set(
            db, upload_id=upload.id, style_key="renaissance_noble", render_inline=False
        )
        assert preview.upload.normalized_path == upload.normalized_path

        class ImageService:
            def generate_preview_slot(self, **kwargs):
                assert kwargs["reference_keys"] == [
                    upload.normalized_path,
                    upload.face_crop_path,
                ]
                return prepared.reference

        class Verifier:
            metrics = []

            def verify(self, **kwargs):
                assert kwargs["reference"] == prepared.reference

        renderer = PreviewService(image_service=ImageService(), artwork_verifier_factory=Verifier)
        renderer.render_preview_slot(db, preview.id, 0, dispatch_remaining=False)
        image = db.scalar(
            select(PreviewImage).where(PreviewImage.preview_set_id == preview.id)
        )
        order = Order(upload=upload, preview_image=image, product_type="hd_download")
        db.add(order)
        db.commit()
        final_keys = renderer._final_reference_keys(db, order)
        assert final_keys == [
            image.image_path,
            upload.normalized_path,
            upload.face_crop_path,
        ]
        assert upload.source_path not in final_keys
        assert not any("thumbnail" in key for key in final_keys)


@pytest.mark.parametrize("mime", ["image/jpeg", "image/mpo"])
def test_phone_mpo_upload_preserves_original_and_full_resolution_references(upload_api, monkeypatch, mime):
    from test_phone_photos import phone_photo
    from test_reference_policy import Vision

    from app.services.reference_preparation import ReferencePreparationService

    client, factory, root = upload_api
    vision = Vision()
    monkeypatch.setattr(uploads, "ReferencePreparationService", lambda: ReferencePreparationService(vision=vision))
    data = phone_photo((5712, 4284), orientation=6)
    response = client.post("/api/uploads/dog-photo", files={"file": ("phone.jpg", data, mime)})
    assert response.status_code == 200, response.text
    with Image.open(io.BytesIO(data)) as source:
        original = ImageOps.exif_transpose(source).convert("RGB")
    with factory() as db:
        upload = db.get(Upload, response.json()["upload_id"])
        assert upload.validation_status == "accepted"
        assert (root / upload.source_path).read_bytes() == data
        for key in (upload.normalized_path, upload.face_crop_path):
            with Image.open(root / key) as reference:
                assert reference.format == "PNG" and reference.size == (4284, 5712)
                assert ImageChops.difference(reference, original).getbbox() is None


@pytest.mark.parametrize(
    "error,code",
    [
        (CleanupRejected("Human parts remain"), 422),
        (CleanupUnavailable("Checks unavailable"), 503),
    ],
)
def test_rejected_upload_never_unlocks_generation(upload_api, monkeypatch, error, code):
    client, factory, _ = upload_api
    service(monkeypatch, error=error)
    response = client.post(
        "/api/uploads/dog-photo", files={"file": ("dog.jpg", b"original", "image/jpeg")}
    )
    assert response.status_code == code
    assert response.json()["detail"]["validation"]["allowed"] is False
    with factory() as db:
        upload = db.scalar(select(Upload))
        assert upload.validation_status == "rejected" and upload.normalized_path is None
        with pytest.raises(ValueError, match="pass validation"):
            PreviewService().create_preview_set(
                db, upload_id=upload.id, style_key="renaissance_noble"
            )


def test_storage_failure_cannot_mark_upload_accepted(upload_api, monkeypatch):
    client, factory, _ = upload_api
    service(monkeypatch, result=fake_prepared())
    monkeypatch.setattr(
        "app.services.storage.StorageService.put_bytes",
        lambda *a: (_ for _ in ()).throw(OSError()),
    )
    response = client.post(
        "/api/uploads/dog-photo", files={"file": ("dog.jpg", b"original", "image/jpeg")}
    )
    assert response.status_code == 503
    with factory() as db:
        upload = db.scalar(select(Upload))
        assert upload.validation_status == "rejected" and upload.face_crop_path is None


def test_disabled_feature_keeps_legacy_path(upload_api, monkeypatch):
    client, _, _ = upload_api
    monkeypatch.setattr(settings, "photo_cleanup_enabled", False)
    service(monkeypatch, error=AssertionError("Disabled cleanup must not run"))
    response = client.post(
        "/api/uploads/dog-photo", files={"file": ("bad.txt", b"bad", "text/plain")}
    )
    assert response.status_code == 422
    assert "JPG" in response.json()["detail"]["validation"]["reasons"][0]


def test_cached_assessment_still_creates_separate_upload_assets(upload_api, monkeypatch):
    from test_reference_policy import Vision, photo

    from app.services.reference_preparation import ReferencePreparationService
    from app.services.validation_cache import AcceptedValidationCache

    client, factory, root = upload_api
    cache, vision = AcceptedValidationCache(), Vision()
    monkeypatch.setattr(uploads, "ReferencePreparationService",
                        lambda: ReferencePreparationService(vision=vision, cache=cache))
    data = photo()
    responses = [client.post("/api/uploads/dog-photo", files={"file": ("dog.jpg", data, "image/jpeg")})
                 for _ in range(2)]
    assert all(response.status_code == 200 for response in responses)
    assert len(vision.seen) == 1
    ids = [response.json()["upload_id"] for response in responses]
    assert ids[0] != ids[1]
    with factory() as db:
        first, second = [db.get(Upload, upload_id) for upload_id in ids]
        for field in ("source_path", "normalized_path", "face_crop_path"):
            a, b = getattr(first, field), getattr(second, field)
            assert a != b and (root / a).read_bytes() == (root / b).read_bytes()


@pytest.mark.parametrize("kind", ["preview", "final"])
def test_portrait_provider_receives_full_frame_png_once(monkeypatch, tmp_path, kind):
    prepared = fake_prepared()
    storage = StorageService(root=str(tmp_path))
    references = {}
    expected = []
    if kind == "final":
        references["previews/selected.jpg"] = b"selected preview"
        expected.append(b"selected preview")
    references["uploads/test/normalized.png"] = prepared.reference
    references["uploads/test/face-crop.png"] = prepared.face
    expected.append(prepared.reference)
    for key, data in references.items():
        storage.put_bytes(key, data)
    calls = []

    class Client:
        def __init__(self, **kwargs):
            self.images = self

        def edit(self, **kwargs):
            contents = [file.read() for file in kwargs["image"]]
            calls.append(contents)
            assert contents == expected
            with Image.open(io.BytesIO(contents[-1])) as image:
                assert image.format == "PNG" and image.size == (2048, 1536)
            return SimpleNamespace(
                data=[SimpleNamespace(b64_json=base64.b64encode(b"portrait").decode())]
            )

    monkeypatch.setattr("openai.OpenAI", Client)
    monkeypatch.setattr(
        "app.services.openai_image.OpenAIPreviewConcurrencyLimiter", nullcontext
    )
    monkeypatch.setattr(settings, "mock_image_generation", False)
    monkeypatch.setattr(settings, "openai_api_key", "test-only-key")
    renderer = OpenAIImageService(storage)
    kwargs = dict(
        reference_keys=list(references), prompt="portrait", idempotency_key="test-png"
    )
    if kind == "preview":
        assert renderer.generate_preview_slot(**kwargs, slot_index=0) == b"portrait"
    else:
        assert renderer.generate_final(**kwargs) == b"portrait"
    assert len(calls) == 1
