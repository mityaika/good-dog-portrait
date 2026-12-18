from __future__ import annotations

import pytest
from sqlalchemy import select
from test_preview_async import _accepted_upload, _jpeg_bytes, _paid_order, _session_factory, _store_reference_assets

from app.config import settings
from app.models import AuditLog, FinalRender, PreviewImage
from app.services.artwork_verification import ArtworkRejected
from app.services.cleanup_types import CleanupUnavailable
from app.services.dog_validation import ValidationMetric
from app.services.preview import PreviewService
from app.services.reference_preparation import REFERENCE_POLICY
from app.services.storage import StorageService


@pytest.mark.parametrize("stage", ["preview", "final"])
@pytest.mark.parametrize(
    "failure", [None, ArtworkRejected("Artwork rejected"), CleanupUnavailable("Verifier unavailable")],
)
def test_generated_pixels_never_published_before_verification(monkeypatch, tmp_path, stage, failure):
    monkeypatch.setattr(settings, "photo_cleanup_enabled", False)  # Persisted policy survives a flag rollback.
    monkeypatch.setattr(settings, "s3_endpoint", None)
    monkeypatch.setattr(settings, "run_jobs_inline", True)
    monkeypatch.setattr("app.services.preview.OpsAlertService.send_image_generation_failure", lambda *a, **k: None)
    monkeypatch.setattr(PreviewService, "send_final_ready_for_order", lambda *a: None)
    monkeypatch.setattr("app.services.print_service.PrintService.start_ready_paid_prints_for_order", lambda *a: None)
    storage = StorageService(root=str(tmp_path))
    _store_reference_assets(storage)
    factory = _session_factory()
    generated = []
    checked = []

    class Images:
        def generate_preview_slot(self, **kwargs):
            assert kwargs["on_partial"] is None
            generated.append("preview")
            return _jpeg_bytes()

        def generate_final(self, **kwargs):
            generated.append("final")
            return _jpeg_bytes()

    with factory() as db:
        if stage == "preview":
            upload = _accepted_upload(db)
        else:
            order = _paid_order(db)
            upload = order.upload
        upload.validation_payload = {"reference_policy": REFERENCE_POLICY}
        db.commit()

        class Verifier:
            metrics = []

            def verify(self, **kwargs):
                assert kwargs["reference"] == storage.read_bytes(upload.normalized_path)
                assert kwargs["stage"] == stage
                expected = PreviewService._final_jpeg(_jpeg_bytes())[0] if stage == "final" else _jpeg_bytes()
                assert kwargs["data"] == expected
                assert not list(tmp_path.glob("finals/**/*.*"))
                if stage == "preview":
                    assert db.scalar(select(PreviewImage)) is None
                checked.append(stage)
                self.metrics = [ValidationMetric("artwork_verification_complete", {"outcome": "test"})]
                if failure:
                    raise failure

        service = PreviewService(storage=storage, image_service=Images(), artwork_verifier_factory=Verifier)
        if stage == "preview":
            preview = service.create_preview_set(db, upload_id=upload.id, style_key="rococo_gold", render_inline=False)
            service.render_preview_slot(db, preview.id, 0, dispatch_remaining=False)
            image = db.scalar(select(PreviewImage))
            assert (image is None) == bool(failure)
            if failure:
                assert preview.status == "failed"
                assert not list(tmp_path.glob(f"previews/{preview.id}/**/*.*"))
            else:
                assert image.render_status == "ready"
        elif failure:
            with pytest.raises(type(failure)):
                service.render_final_for_order(db, order.id)
            assert order.render_status == "failed"
            assert db.scalar(select(FinalRender)) is None
            assert not list(tmp_path.glob("finals/**/*.*"))
        else:
            final = service.render_final_for_order(db, order.id)
            assert final and order.render_status == "rendered"
        assert generated == checked == [stage]
        assert db.scalar(select(AuditLog).where(AuditLog.event_name == "artwork_verification_complete")) is not None
