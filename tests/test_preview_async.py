from __future__ import annotations

import io
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image, UnidentifiedImageError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.routes.previews as preview_routes
from app.database import get_db
from app.main import app
from app.models import AuditLog, Base, FinalRender, Order, PreviewImage, PreviewSet, Upload, User
from app.services.artwork_verification import ArtworkRejected
from app.services.openai_image import OpenAIImageError, OpenAIImageRetry
from app.services.preview import AI_PROVIDER_RETRY_MESSAGE, PreviewService
from app.services.storage import StorageService
from app.services.watermark import WatermarkService


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _accepted_upload(db) -> Upload:
    upload = Upload(
        source_path="uploads/original.jpg",
        normalized_path="uploads/normalized.jpg",
        face_crop_path="uploads/face-crop.jpg",
        validation_status="accepted",
        validation_payload={},
    )
    db.add(upload)
    db.commit()
    return upload


def _paid_order(db, *, rendered_prompt: str | None = None) -> Order:
    user = User(email="person@example.com")
    upload = Upload(
        source_path="uploads/original.jpg",
        normalized_path="uploads/normalized.jpg",
        face_crop_path="uploads/face-crop.jpg",
        validation_status="accepted",
        validation_payload={},
    )
    preview_set = PreviewSet(
        upload=upload,
        selected_style="baroque_red",
        presentation="neutral",
        rendered_prompt=rendered_prompt,
    )
    preview_image = PreviewImage(
        preview_set=preview_set,
        style_key="baroque_red",
        slot_index=0,
        image_path="previews/source.jpg",
        watermarked_path="previews/watermarked.jpg",
        selected=True,
    )
    order = Order(
        user=user,
        upload=upload,
        preview_image=preview_image,
        product_type="digital",
        payment_status="paid",
        render_status="queued",
    )
    db.add_all([user, upload, preview_set, preview_image, order])
    db.commit()
    return order


def _jpeg_bytes(size: tuple[int, int] = (900, 1200)) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", size, (42, 35, 30)).save(output, format="JPEG")
    return output.getvalue()


def _store_reference_assets(storage: StorageService, *, include_preview: bool = True) -> None:
    image = _jpeg_bytes()
    if include_preview:
        storage.put_bytes("previews/source.jpg", image)
    storage.put_bytes("uploads/normalized.jpg", image)
    storage.put_bytes("uploads/face-crop.jpg", image)


def test_create_previews_returns_queued_and_enqueues_when_jobs_are_not_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    queued_slots: list[tuple[str, int]] = []

    def override_db():
        with Session() as db:
            yield db

    with Session() as db:
        upload = _accepted_upload(db)

    monkeypatch.setattr(preview_routes.settings, "run_jobs_inline", False)
    monkeypatch.setattr(preview_routes.settings, "openai_preview_first_image_mode", True)
    monkeypatch.setattr(
        preview_routes,
        "render_preview_slot_task",
        SimpleNamespace(delay=lambda preview_set_id, slot_index: queued_slots.append((preview_set_id, slot_index))),
    )
    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post(
            "/api/previews",
            json={"upload_id": upload.id, "style": "baroque_red", "presentation": "female"},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "queued"
    assert payload["expected_image_count"] == 3
    assert payload["images"] == []
    assert payload["error_message"] is None
    assert queued_slots == [(payload["preview_set_id"], 0)]


def test_get_preview_set_returns_partial_render_states_and_errors() -> None:
    Session = _session_factory()

    def override_db():
        with Session() as db:
            yield db

    with Session() as db:
        upload = _accepted_upload(db)
        rendering_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="rendering",
        )
        ready_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="ready",
        )
        failed_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="failed",
            error_message="Preview rendering failed. Please try again.",
        )
        db.add_all([rendering_set, ready_set, failed_set])
        db.flush()
        db.add(
            PreviewImage(
                preview_set=rendering_set,
                style_key="baroque_red",
                slot_index=0,
                image_path="previews/rendering-source.jpg",
                watermarked_path="previews/rendering-watermarked.jpg",
                render_status="partial",
            )
        )
        db.add(
            PreviewImage(
                preview_set=ready_set,
                style_key="baroque_red",
                slot_index=0,
                image_path="previews/source.jpg",
                watermarked_path="previews/watermarked.jpg",
            )
        )
        db.commit()
        rendering_id = rendering_set.id
        ready_id = ready_set.id
        failed_id = failed_set.id

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        rendering = client.get(f"/api/previews/{rendering_id}").json()
        ready = client.get(f"/api/previews/{ready_id}").json()
        failed = client.get(f"/api/previews/{failed_id}").json()
    finally:
        app.dependency_overrides.clear()

    assert rendering["status"] == "rendering"
    assert rendering["expected_image_count"] == 3
    assert len(rendering["images"]) == 1
    assert rendering["images"][0]["render_status"] == "partial"
    assert ready["status"] == "ready"
    assert ready["expected_image_count"] == 3
    assert len(ready["images"]) == 1
    assert ready["images"][0]["render_status"] == "ready"
    assert failed["status"] == "failed"
    assert failed["expected_image_count"] == 3
    assert failed["images"] == []
    assert failed["error_message"] == "Preview rendering failed. Please try again."


def test_get_preview_set_returns_provider_retry_countdown() -> None:
    Session = _session_factory()

    def override_db():
        with Session() as db:
            yield db

    with Session() as db:
        upload = _accepted_upload(db)
        retrying_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="rendering",
            error_message=AI_PROVIDER_RETRY_MESSAGE,
            updated_at=datetime.now(UTC),
        )
        db.add(retrying_set)
        db.commit()
        retrying_id = retrying_set.id

    app.dependency_overrides[get_db] = override_db
    try:
        payload = TestClient(app).get(f"/api/previews/{retrying_id}").json()
    finally:
        app.dependency_overrides.clear()

    assert payload["status"] == "rendering"
    assert payload["error_message"] == AI_PROVIDER_RETRY_MESSAGE
    assert 0 <= payload["retry_after_seconds"] <= 15


def test_partial_preview_image_is_returned_but_not_selectable() -> None:
    Session = _session_factory()

    def override_db():
        with Session() as db:
            yield db

    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="rendering",
        )
        preview_image = PreviewImage(
            preview_set=preview_set,
            style_key="baroque_red",
            slot_index=0,
            image_path="previews/partial-source.jpg",
            watermarked_path="previews/partial-watermarked.jpg",
            render_status="partial",
        )
        db.add_all([preview_set, preview_image])
        db.commit()
        preview_set_id = preview_set.id
        preview_image_id = preview_image.id

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        preview = client.get(f"/api/previews/{preview_set_id}")
        selected = client.post(f"/api/previews/images/{preview_image_id}/select")
    finally:
        app.dependency_overrides.clear()

    assert preview.status_code == 200
    assert preview.json()["images"][0]["render_status"] == "partial"
    assert selected.status_code == 400
    assert selected.json()["detail"] == "Preview image is not ready yet."


def test_get_preview_set_refreshes_stale_watermark(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    Session = _session_factory()

    def override_db():
        with Session() as db:
            yield db

    monkeypatch.setattr("app.services.storage.settings.local_storage_root", str(tmp_path))
    storage = StorageService(str(tmp_path))
    storage.put_bytes("previews/source.jpg", _jpeg_bytes())
    storage.put_bytes("previews/watermarked.jpg", b"stale-watermark")

    with Session() as db:
        upload = _accepted_upload(db)
        ready_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="ready",
        )
        db.add(ready_set)
        db.flush()
        db.add(
            PreviewImage(
                preview_set=ready_set,
                style_key="baroque_red",
                slot_index=0,
                image_path="previews/source.jpg",
                watermarked_path="previews/watermarked.jpg",
            )
        )
        db.commit()
        ready_id = ready_set.id

    app.dependency_overrides[get_db] = override_db
    try:
        ready = TestClient(app).get(f"/api/previews/{ready_id}").json()
    finally:
        app.dependency_overrides.clear()

    current_key = WatermarkService.preview_key("previews/source.jpg")
    assert ready["status"] == "ready"
    assert len(ready["images"]) == 1
    assert current_key in ready["images"][0]["image_url"]
    assert storage.read_bytes("previews/watermarked.jpg") == b"stale-watermark"
    assert storage.read_bytes(current_key) != b"stale-watermark"
    assert storage.read_bytes(WatermarkService.version_key(current_key)) == WatermarkService.VERSION.encode()


def test_render_previews_commits_each_slot_progressively(tmp_path) -> None:
    Session = _session_factory()

    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="queued",
        )
        db.add(preview_set)
        db.commit()
        preview_set_id = preview_set.id
        call_states: list[tuple[int, list[int]]] = []

        class ImageService:
            def generate_preview_slot(self, *, slot_index: int, **_kwargs):
                current = db.get(PreviewSet, preview_set_id)
                assert current is not None
                slot_indexes = [image.slot_index for image in sorted(current.images, key=lambda item: item.slot_index)]
                call_states.append((slot_index, slot_indexes))
                return _jpeg_bytes()

        storage = StorageService(str(tmp_path))
        result = PreviewService(storage=storage, image_service=ImageService()).render_previews(db, preview_set_id)

        assert result.status == "ready"
        assert [image.slot_index for image in sorted(result.images, key=lambda item: item.slot_index)] == [0, 1, 2]

    assert call_states == [(0, []), (1, [0]), (2, [0, 1])]


def test_render_preview_slot_is_idempotent(tmp_path) -> None:
    Session = _session_factory()

    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="queued",
        )
        db.add(preview_set)
        db.commit()
        preview_set_id = preview_set.id
        calls: list[int] = []

        class ImageService:
            def generate_preview_slot(self, *, slot_index: int, **_kwargs):
                calls.append(slot_index)
                return _jpeg_bytes()

        storage = StorageService(str(tmp_path))
        service = PreviewService(storage=storage, image_service=ImageService())

        first = service.render_preview_slot(db, preview_set_id, 0, dispatch_remaining=False)
        second = service.render_preview_slot(db, preview_set_id, 0, dispatch_remaining=False)

        assert first.status == "rendering"
        assert second.status == "rendering"
        assert calls == [0]
        assert db.query(PreviewImage).filter(PreviewImage.preview_set_id == preview_set_id).count() == 1


def test_render_preview_slot_persists_partial_then_updates_same_row_to_ready(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    Session = _session_factory()

    monkeypatch.setattr("app.services.preview.settings.run_jobs_inline", True)
    monkeypatch.setattr("app.services.preview.settings.enable_streaming_previews", True)

    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="queued",
        )
        db.add(preview_set)
        db.commit()
        preview_set_id = preview_set.id
        partial_ids: list[str] = []

        class StreamingImageService:
            def generate_preview_slot(self, *, slot_index: int, on_partial=None, **_kwargs):
                assert on_partial is not None
                on_partial(slot_index, 0, _jpeg_bytes())
                partial = db.scalars(
                    db.query(PreviewImage)
                    .filter(PreviewImage.preview_set_id == preview_set_id, PreviewImage.slot_index == slot_index)
                    .statement
                ).one()
                partial_ids.append(partial.id)
                assert partial.render_status == "partial"
                return _jpeg_bytes(size=(1024, 1536))

        storage = StorageService(str(tmp_path))
        result = PreviewService(storage=storage, image_service=StreamingImageService()).render_preview_slot(
            db,
            preview_set_id,
            0,
            dispatch_remaining=False,
        )
        image = db.scalars(
            db.query(PreviewImage)
            .filter(PreviewImage.preview_set_id == preview_set_id, PreviewImage.slot_index == 0)
            .statement
        ).one()

        assert result.status == "rendering"
        assert partial_ids == [image.id]
        assert image.render_status == "ready"
        assert image.image_path == f"previews/{preview_set_id}/slot-0.jpg"


def test_first_partial_dispatches_remaining_slots_once(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    Session = _session_factory()
    queued_slots: list[tuple[str, int]] = []

    monkeypatch.setattr("app.services.preview.settings.run_jobs_inline", False)
    monkeypatch.setattr("app.services.preview.settings.openai_preview_first_image_mode", True)
    monkeypatch.setattr(
        PreviewService,
        "_enqueue_preview_slot",
        staticmethod(lambda preview_set_id, slot_index: queued_slots.append((preview_set_id, slot_index))),
    )

    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="queued",
        )
        db.add(preview_set)
        db.commit()
        preview_set_id = preview_set.id

        class StreamingImageService:
            def generate_preview_slot(self, *, slot_index: int, on_partial=None, **_kwargs):
                assert on_partial is not None
                on_partial(slot_index, 0, _jpeg_bytes())
                on_partial(slot_index, 1, _jpeg_bytes())
                return _jpeg_bytes(size=(1024, 1536))

        service = PreviewService(storage=StorageService(str(tmp_path)), image_service=StreamingImageService())

        service.render_preview_slot(db, preview_set_id, 0)
        service._dispatch_remaining_slots_once(db, preview_set_id, trigger="duplicate")

        assert queued_slots == [(preview_set_id, 1), (preview_set_id, 2)]
        assert db.get(PreviewSet, preview_set_id).remaining_slots_dispatched_at is not None


def test_preview_slots_share_one_prompt_snapshot(tmp_path) -> None:
    Session = _session_factory()

    with Session() as db:
        upload = _accepted_upload(db)
        prompt_builds: list[str] = []
        prompts_used: list[str] = []

        class PromptBuilder:
            def build(self, style_key: str, *, presentation: str = "neutral") -> str:
                prompt = f"prompt-{len(prompt_builds) + 1}:{style_key}:{presentation}"
                prompt_builds.append(prompt)
                return prompt

        class ImageService:
            def generate_preview_slot(self, *, prompt: str, **_kwargs):
                prompts_used.append(prompt)
                return _jpeg_bytes()

        storage = StorageService(str(tmp_path))
        service = PreviewService(storage=storage, image_service=ImageService(), prompt_builder=PromptBuilder())
        preview_set = service.create_preview_set(
            db,
            upload_id=upload.id,
            style_key="baroque_red",
            presentation="female",
            render_inline=False,
        )
        service.render_preview_slot(db, preview_set.id, 0, dispatch_remaining=False)
        service.render_preview_slot(db, preview_set.id, slot_index=1, dispatch_remaining=False)

        assert prompt_builds == ["prompt-1:baroque_red:female"]
        assert prompts_used == ["prompt-1:baroque_red:female", "prompt-1:baroque_red:female"]
        assert db.get(PreviewSet, preview_set.id).rendered_prompt == "prompt-1:baroque_red:female"


def test_render_previews_reports_transient_provider_retry_until_slot_succeeds(
    caplog: pytest.LogCaptureFixture,
    tmp_path,
) -> None:
    Session = _session_factory()
    caplog.set_level(logging.INFO, logger="dog_portrait.preview")

    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="queued",
        )
        db.add(preview_set)
        db.commit()
        preview_set_id = preview_set.id

        class RetryingImageService:
            def generate_preview_slot(self, *, slot_index: int, on_retry=None, **_kwargs):
                if slot_index == 0 and on_retry is not None:
                    on_retry(
                        OpenAIImageRetry(
                            attempt=1,
                            max_attempts=3,
                            delay_seconds=15,
                            error_type="ProviderError",
                            duration_seconds=1.25,
                            status_code=502,
                        )
                    )
                    current = db.get(PreviewSet, preview_set_id)
                    assert current is not None
                    assert current.status == "rendering"
                    assert current.error_message == AI_PROVIDER_RETRY_MESSAGE
                return _jpeg_bytes()

        storage = StorageService(str(tmp_path))
        result = PreviewService(storage=storage, image_service=RetryingImageService()).render_previews(
            db,
            preview_set_id,
        )

        assert result.status == "ready"
        assert result.error_message is None
        retry_log = db.query(AuditLog).filter(AuditLog.event_name == "preview_provider_retry").one()
        assert retry_log.payload["retry_after_seconds"] == 15
        assert retry_log.payload["status_code"] == 502
        assert retry_log.payload["preview_set_id"] == preview_set_id
        assert retry_log.payload["duration_seconds"] == 1.25
        log_text = "\n".join(record.getMessage() for record in caplog.records)
        assert "preview_provider_retry" in log_text
        assert "preview_slot_generated" in log_text
        assert f'"preview_set_id": "{preview_set_id}"' in log_text
        assert '"slot_index": 0' in log_text
        assert '"attempt": 2' in log_text
        assert '"duration_seconds":' in log_text


def test_failed_render_stores_sanitized_error_message_and_preserves_finished_slots(tmp_path) -> None:
    class FailingImageService:
        def generate_preview_slot(self, *, slot_index: int, **_kwargs):
            if slot_index == 0:
                return _jpeg_bytes()
            raise OpenAIImageError("provider-specific failure details")

    Session = _session_factory()
    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="queued",
        )
        db.add(preview_set)
        db.commit()
        preview_set_id = preview_set.id

        storage = StorageService(str(tmp_path))
        result = PreviewService(
            storage=storage,
            image_service=FailingImageService(),
        ).render_previews(db, preview_set_id)

        assert result.status == "failed"
        assert result.error_message == "Image generation is temporarily unavailable. Please try again in a few minutes."
        assert [image.slot_index for image in sorted(result.images, key=lambda item: item.slot_index)] == [0]


@pytest.mark.parametrize("completion_order", [(1, 2), (2, 1)])
def test_parallel_preview_failure_waits_for_other_slot(monkeypatch, tmp_path, completion_order) -> None:
    Session = _session_factory()
    monkeypatch.setattr(preview_routes.settings, "run_jobs_inline", False)
    monkeypatch.setattr(preview_routes.settings, "openai_preview_first_image_mode", True)
    monkeypatch.setattr(PreviewService, "_enqueue_preview_slot", staticmethod(lambda *_args: None))

    class ImageService:
        def generate_preview_slot(self, *, slot_index, **_kwargs):
            if slot_index == 1:
                raise ArtworkRejected("The artwork did not pass our dog-only quality check. Please try again.")
            return _jpeg_bytes()

    service = PreviewService(storage=StorageService(str(tmp_path)), image_service=ImageService())
    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = service.create_preview_set(db, upload_id=upload.id, style_key="baroque_red", render_inline=False)
        preview_set_id = preview_set.id
        service.render_preview_slot(db, preview_set_id, 0)

    # Both workers have a cached rendering state before either finishes.
    with Session() as first_db, Session() as last_db:
        first_set = first_db.get(PreviewSet, preview_set_id)
        last_set = last_db.get(PreviewSet, preview_set_id)
        assert first_set.status == last_set.status == "rendering"
        first = service.render_preview_slot(first_db, preview_set_id, completion_order[0])
        assert first.status == "rendering", "A sibling slot is still running, so polling must continue."
        last = service.render_preview_slot(last_db, preview_set_id, completion_order[1])
        assert last.status == "failed"
        assert last.failed_slot_indexes == [1]
        assert sorted(image.slot_index for image in last.images) == [0, 2]

    def override_db():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    try:
        payload = TestClient(app).get(f"/api/previews/{preview_set_id}").json()
    finally:
        app.dependency_overrides.clear()
    assert payload["status"] == "failed"
    assert payload["failed_slot_indexes"] == [1]
    assert [image["slot_index"] for image in payload["images"]] == [0, 2]


@pytest.mark.parametrize("last_slot_fails", [False, True])
def test_failure_during_sibling_generation_is_not_lost(monkeypatch, tmp_path, last_slot_fails) -> None:
    Session = _session_factory()
    monkeypatch.setattr(preview_routes.settings, "run_jobs_inline", False)
    monkeypatch.setattr(preview_routes.settings, "openai_preview_first_image_mode", True)
    monkeypatch.setattr(PreviewService, "_enqueue_preview_slot", staticmethod(lambda *_args: None))

    class ImageService:
        def generate_preview_slot(self, *, slot_index, **_kwargs):
            if slot_index == 1:
                raise ArtworkRejected("The artwork did not pass our dog-only quality check. Please try again.")
            if slot_index == 2:
                # Settle a sibling after this worker has loaded its state and started rendering.
                with Session() as sibling_db:
                    sibling = service.render_preview_slot(sibling_db, preview_set_id, 1)
                    assert sibling.status == "rendering"
                if last_slot_fails:
                    raise OpenAIImageError("provider-specific details")
            return _jpeg_bytes()

    service = PreviewService(storage=StorageService(str(tmp_path)), image_service=ImageService())
    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = service.create_preview_set(db, upload_id=upload.id, style_key="baroque_red", render_inline=False)
        preview_set_id = preview_set.id
        service.render_preview_slot(db, preview_set_id, 0)
        result = service.render_preview_slot(db, preview_set_id, 2)
        assert result.status == "failed"
        assert result.failed_slot_indexes == ([1, 2] if last_slot_fails else [1])
        assert sorted(image.slot_index for image in result.images) == ([0] if last_slot_fails else [0, 2])


@pytest.mark.parametrize("stream_partial", [False, True])
def test_first_slot_failure_only_finishes_batch_when_no_siblings_dispatched(
    monkeypatch, tmp_path, stream_partial,
) -> None:
    Session = _session_factory()
    queued_slots = []
    monkeypatch.setattr(preview_routes.settings, "run_jobs_inline", False)
    monkeypatch.setattr(preview_routes.settings, "openai_preview_first_image_mode", True)
    monkeypatch.setattr(
        PreviewService, "_enqueue_preview_slot", staticmethod(lambda _set_id, slot: queued_slots.append(slot)),
    )

    class ImageService:
        def generate_preview_slot(self, *, slot_index, on_partial=None, **_kwargs):
            if stream_partial:
                on_partial(slot_index, 0, _jpeg_bytes())
            raise OpenAIImageError("provider-specific details")

    service = PreviewService(storage=StorageService(str(tmp_path)), image_service=ImageService())
    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = service.create_preview_set(db, upload_id=upload.id, style_key="baroque_red", render_inline=False)
        result = service.render_preview_slot(db, preview_set.id, 0)
        assert result.status == ("rendering" if stream_partial else "failed")
        assert result.failed_slot_indexes == [0]
        assert queued_slots == ([1, 2] if stream_partial else [])
        # A failed streaming partial must not remain in the public response.
        assert preview_routes._response(result).images == []


def test_openai_preview_billing_failure_sends_ops_alert(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.ops_alerts.settings.openai_preview_image_model", "preview-only")

    class FailingImageService:
        def generate_preview_slot(self, **_kwargs):
            raise OpenAIImageError(
                "OpenAI image generation failed with model preview-only",
                status_code=400,
                provider_error_type="billing_limit_user_error",
                provider_error_code="billing_hard_limit_reached",
                provider_error_message="Billing hard limit has been reached.",
                retryable=False,
            )

    sent: list[dict[str, object]] = []

    class EmailService:
        def send_ops_alert(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.ops_alerts.EmailService", EmailService)
    monkeypatch.setattr("app.services.ops_alerts.settings.ops_alert_emails", "owner@example.com")
    monkeypatch.setattr("app.services.ops_alerts.settings.ops_alert_cooldown_seconds", 900)

    Session = _session_factory()
    with Session() as db:
        upload = _accepted_upload(db)
        preview_set = PreviewSet(
            upload=upload,
            selected_style="baroque_red",
            presentation="neutral",
            status="queued",
        )
        db.add(preview_set)
        db.commit()

        result = PreviewService(
            storage=StorageService(str(tmp_path)),
            image_service=FailingImageService(),
        ).render_preview_slot(db, preview_set.id, 0, dispatch_remaining=False)

        assert result.status == "failed"
        assert sent == [
            {
                "recipients": ["owner@example.com"],
                "subject": "[Good Dog Portrait] Image generation failed: billing_hard_limit_reached",
                "heading": "Image generation failure",
                "message": sent[0]["message"],
                "details": sent[0]["details"],
            }
        ]
        details = sent[0]["details"]
        assert details["stage"] == "preview"
        assert details["model"] == "preview-only"
        assert details["entity_id"] == preview_set.id
        assert details["provider_error_code"] == "billing_hard_limit_reached"
        assert details["provider_error_message"] == "Billing hard limit has been reached."
        alert_log = db.query(AuditLog).filter(AuditLog.event_name == "ops_alert_sent").one()
        assert alert_log.payload["fingerprint"] == (
            "openai_image:billing_hard_limit_reached:billing_limit_user_error:400"
        )


def test_repeated_openai_preview_failure_suppresses_duplicate_ops_alert(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    class FailingImageService:
        def generate_preview_slot(self, **_kwargs):
            raise OpenAIImageError(
                "OpenAI image generation failed with model gpt-image-2",
                status_code=400,
                provider_error_type="billing_limit_user_error",
                provider_error_code="billing_hard_limit_reached",
                provider_error_message="Billing hard limit has been reached.",
                retryable=False,
            )

    sent: list[dict[str, object]] = []

    class EmailService:
        def send_ops_alert(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.ops_alerts.EmailService", EmailService)
    monkeypatch.setattr("app.services.ops_alerts.settings.ops_alert_emails", "owner@example.com")
    monkeypatch.setattr("app.services.ops_alerts.settings.ops_alert_cooldown_seconds", 900)

    Session = _session_factory()
    with Session() as db:
        upload = _accepted_upload(db)
        sets = [
            PreviewSet(
                upload=upload,
                selected_style="baroque_red",
                presentation="neutral",
                status="queued",
            )
            for _index in range(2)
        ]
        db.add_all(sets)
        db.commit()
        service = PreviewService(storage=StorageService(str(tmp_path)), image_service=FailingImageService())

        for preview_set in sets:
            service.render_preview_slot(db, preview_set.id, 0, dispatch_remaining=False)

        assert len(sent) == 1
        assert db.query(AuditLog).filter(AuditLog.event_name == "ops_alert_sent").count() == 1
        assert db.query(AuditLog).filter(AuditLog.event_name == "ops_alert_suppressed").count() == 1


def test_failed_final_render_marks_order_failed_for_invalid_openai_final(tmp_path) -> None:
    class ImageService:
        def generate_final(self, **_kwargs):
            return b"not-an-image"

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Snapshot prompt.")
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)

        with pytest.raises(UnidentifiedImageError):
            PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(db, order.id)

        assert db.get(Order, order.id).render_status == "failed"


def test_openai_final_failure_sends_ops_alert(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr("app.services.ops_alerts.settings.openai_final_image_model", "final-only")

    class ImageService:
        def generate_final(self, **_kwargs):
            raise OpenAIImageError(
                "OpenAI image generation failed with model final-only",
                status_code=400,
                provider_error_type="billing_limit_user_error",
                provider_error_code="billing_hard_limit_reached",
                provider_error_message="Billing hard limit has been reached.",
                retryable=False,
            )

    sent: list[dict[str, object]] = []

    class EmailService:
        def send_ops_alert(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.ops_alerts.EmailService", EmailService)
    monkeypatch.setattr("app.services.ops_alerts.settings.ops_alert_emails", "owner@example.com")

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Snapshot prompt.")
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)

        with pytest.raises(OpenAIImageError):
            PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(db, order.id)

        assert db.get(Order, order.id).render_status == "failed"
        assert len(sent) == 1
        assert sent[0]["details"]["stage"] == "final"
        assert sent[0]["details"]["model"] == "final-only"
        assert sent[0]["details"]["entity_id"] == order.id


def test_final_render_uses_openai_high_quality_with_selected_preview_reference(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    captured: dict[str, object] = {}

    class ImageService:
        def generate_final(self, **kwargs):
            captured.update(kwargs)
            return _jpeg_bytes(size=(1024, 1536))

    class EmailService:
        def send_final_ready(self, **_kwargs) -> None:
            return None

    monkeypatch.setattr("app.services.preview.EmailService", EmailService)

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)
        storage.put_bytes("previews/source.jpg", _jpeg_bytes(size=(1024, 1536)))

        final = PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(db, order.id)

        assert final is not None
        assert final.image_path.startswith(f"finals/{order.id}/")
        assert final.image_path != order.preview_image.image_path
        assert captured["reference_keys"] == [
            "previews/source.jpg",
            "uploads/normalized.jpg",
            "uploads/face-crop.jpg",
        ]
        assert captured["idempotency_key"] == f"final:{order.id}"
        assert "Preview prompt snapshot." in captured["prompt"]
        assert "HD fidelity block" in captured["prompt"]
        with Image.open(storage.path_for(final.image_path)) as image:
            assert image.format == "JPEG"
            assert image.size == (1024, 1536)
        assert db.get(Order, order.id).render_status == "rendered"
        final_log = db.query(AuditLog).filter(AuditLog.event_name == "final_generated").one()
        assert final_log.payload == {"source": "openai_high_quality"}


def test_final_render_rejects_watermarked_preview_source(tmp_path) -> None:
    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)
        order.preview_image.image_path = order.preview_image.watermarked_path
        db.commit()

        with pytest.raises(ValueError, match="unwatermarked preview"):
            PreviewService(storage=storage).render_final_for_order(db, order.id)

        assert db.get(Order, order.id).render_status == "failed"


def test_missing_selected_preview_reference_marks_order_failed_and_records_metric(tmp_path) -> None:
    class ImageService:
        def generate_final(self, **_kwargs):
            pytest.fail("final generation should not run without the selected preview reference")

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage, include_preview=False)

        with pytest.raises(FileNotFoundError, match="Selected preview reference asset is missing."):
            PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(db, order.id)

        missing_log = db.query(AuditLog).filter(AuditLog.event_name == "final_preview_reference_missing").one()

        assert db.get(Order, order.id).render_status == "failed"
        assert db.query(FinalRender).count() == 0
        assert missing_log.entity_id == order.id
        assert missing_log.payload == {
            "preview_image_id": order.preview_image.id,
            "preview_image_path": order.preview_image.image_path,
        }


def test_successful_final_render_sends_delivery_email(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    class ImageService:
        def generate_final(self, **_kwargs):
            return _jpeg_bytes()

    sent: list[dict[str, str]] = []

    class EmailService:
        def send_final_ready(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.preview.EmailService", EmailService)
    monkeypatch.setattr("app.services.preview.settings.api_base_url", "https://api.example.test")
    monkeypatch.setattr("app.services.preview.settings.web_base_url", "https://web.example.test")
    monkeypatch.setattr("app.services.preview.settings.hd_download_link_ttl_seconds", 604800)

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)

        PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(
            db,
            order.id,
        )

    assert sent == [
        {
            "email": "person@example.com",
            "order_url": sent[0]["order_url"],
            "download_url": sent[0]["download_url"],
        }
    ]
    assert sent[0]["download_url"].startswith("https://api.example.test/api/files/finals/")
    assert sent[0]["order_url"].startswith(f"https://web.example.test/order-success/{order.id}?access_token=")


def test_successful_final_render_recovers_missing_sale_notification(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    class ImageService:
        def generate_final(self, **_kwargs):
            return _jpeg_bytes()

    class EmailService:
        def send_final_ready(self, **_kwargs) -> None:
            return None

    recovered: list[dict[str, object]] = []

    class SaleNotificationService:
        def send_order_sale(self, db, order, *, session):
            recovered.append({"order_id": order.id, "session": session})
            return True

    monkeypatch.setattr("app.services.preview.EmailService", EmailService)
    monkeypatch.setattr("app.services.preview.SaleNotificationService", SaleNotificationService)

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        order.stripe_session_id = "cs_test_sale_recovery"
        db.commit()
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)

        PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(db, order.id)

    assert recovered == [
        {
            "order_id": order.id,
            "session": {
                "id": "cs_test_sale_recovery",
                "payment_status": "paid",
                "notification_source": "final_delivery_recovery",
            },
        }
    ]


def test_final_render_normalizes_selected_preview_png_to_jpeg(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    output = io.BytesIO()
    Image.new("RGB", (512, 768), (40, 60, 80)).save(output, format="PNG")

    class ImageService:
        def generate_final(self, **_kwargs):
            return output.getvalue()

    class EmailService:
        def send_final_ready(self, **_kwargs) -> None:
            return None

    monkeypatch.setattr("app.services.preview.EmailService", EmailService)

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)
        storage.put_bytes("previews/source.jpg", output.getvalue())

        final = PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(db, order.id)

        assert final is not None
        with Image.open(storage.path_for(final.image_path)) as image:
            assert image.format == "JPEG"
            assert image.size == (512, 768)
        assert final.format == "jpeg"


def test_speculative_final_render_waits_for_payment_before_email(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    class ImageService:
        def generate_final(self, **_kwargs):
            return _jpeg_bytes()

    sent: list[dict[str, str]] = []

    class EmailService:
        def send_final_ready(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr("app.services.preview.EmailService", EmailService)
    monkeypatch.setattr("app.services.preview.settings.api_base_url", "https://api.example.test")
    monkeypatch.setattr("app.services.preview.settings.web_base_url", "https://web.example.test")

    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        order.payment_status = "pending"
        order.speculative_render_expires_at = datetime.now(UTC) + timedelta(minutes=30)
        db.commit()
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)

        PreviewService(storage=storage, image_service=ImageService()).render_final_for_order(db, order.id)
        reloaded = db.get(Order, order.id)

        assert sent == []
        assert reloaded.final_render is not None
        assert reloaded.final_render.delivery_email_sent_at is None
        assert reloaded.render_status == "rendered"

        reloaded.payment_status = "paid"
        reloaded.speculative_render_expires_at = None
        db.commit()
        PreviewService(storage=storage, image_service=ImageService()).send_final_ready_for_order(db, reloaded)
        PreviewService(storage=storage, image_service=ImageService()).send_final_ready_for_order(db, reloaded)

        assert len(sent) == 1
        assert sent[0]["email"] == "person@example.com"
        assert db.get(FinalRender, reloaded.final_render.id).delivery_email_sent_at is not None


def test_expired_speculative_final_is_skipped_and_cleaned(tmp_path) -> None:
    Session = _session_factory()

    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        order.payment_status = "pending"
        order.speculative_render_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
        storage = StorageService(str(tmp_path))
        _store_reference_assets(storage)

        result = PreviewService(storage=storage).render_final_for_order(db, order.id)

        reloaded = db.get(Order, order.id)
        assert result is None
        assert reloaded.final_render is None
        assert reloaded.render_status == "not_started"
        assert reloaded.speculative_render_expires_at is None


def test_cleanup_unpaid_speculative_final_deletes_files_and_resets_order(tmp_path) -> None:
    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        order.payment_status = "pending"
        order.render_status = "rendered"
        order.speculative_render_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        storage = StorageService(str(tmp_path))
        final_key = "finals/order/private.jpg"
        thumbnail_key = f"finals/{order.id}/gallery-thumb.jpg"
        storage.put_bytes(final_key, _jpeg_bytes())
        storage.put_bytes(thumbnail_key, _jpeg_bytes(size=(480, 720)))
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        PreviewService(storage=storage).cleanup_unpaid_speculative_final(db, order.id)

        reloaded = db.get(Order, order.id)
        assert reloaded.final_render is None
        assert reloaded.render_status == "not_started"
        assert reloaded.speculative_render_expires_at is None
        assert not storage.exists(final_key)
        assert not storage.exists(thumbnail_key)


def test_cleanup_does_not_delete_paid_final(tmp_path) -> None:
    Session = _session_factory()
    with Session() as db:
        order = _paid_order(db, rendered_prompt="Preview prompt snapshot.")
        order.render_status = "rendered"
        storage = StorageService(str(tmp_path))
        final_key = "finals/order/paid.jpg"
        storage.put_bytes(final_key, _jpeg_bytes())
        db.add(FinalRender(order=order, image_path=final_key, format="jpeg", width=1024, height=1536))
        db.commit()

        PreviewService(storage=storage).cleanup_unpaid_speculative_final(db, order.id, force=True)

        assert db.get(Order, order.id).final_render is not None
        assert storage.exists(final_key)
