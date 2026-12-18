from __future__ import annotations

import io
import json
import logging
import time
from datetime import UTC, datetime

from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.ids import new_id
from app.models import FinalRender, Order, PreviewImage, PreviewSet, Upload
from app.observability import metric_event
from app.security import create_order_access_token
from app.services.artwork_verification import ArtworkRejected, ArtworkVerificationService, verification_required
from app.services.cleanup_types import CleanupUnavailable
from app.services.email import EmailService
from app.services.final_assets import FinalAssetService
from app.services.openai_image import OpenAIImageError, OpenAIImageRetry, OpenAIImageService
from app.services.ops_alerts import OpsAlertService
from app.services.prompt import PromptBuilder
from app.services.sale_notifications import SaleNotificationService
from app.services.serialization import serialized_entity
from app.services.storage import StorageService, object_key
from app.services.styles import PetPresentation, normalize_presentation
from app.services.watermark import WatermarkService
from app.test_traffic import test_request

logger = logging.getLogger("dog_portrait.preview")
AI_PROVIDER_RETRY_MESSAGE = "Image generation is temporarily unavailable. We will retry automatically."
AI_PROVIDER_FAILED_MESSAGE = "Image generation is temporarily unavailable. Please try again in a few minutes."
PREVIEW_RENDER_STATUS_PARTIAL = "partial"
PREVIEW_RENDER_STATUS_READY = "ready"

HD_FIDELITY_BLOCK = """HD fidelity block: increase only detail and resolution of the chosen preview.
Match the crop, head angle, pose, direction, costume, accessories, background and lighting.
Never mirror or rearrange the scene."""


class PreviewService:
    def __init__(
        self,
        storage: StorageService | None = None,
        image_service: OpenAIImageService | None = None,
        watermark_service: WatermarkService | None = None,
        prompt_builder: PromptBuilder | None = None,
        artwork_verifier_factory=None,
    ) -> None:
        self.storage = storage or StorageService()
        self.image_service = image_service or OpenAIImageService(self.storage)
        self.watermark_service = watermark_service or WatermarkService()
        self.prompt_builder = prompt_builder or PromptBuilder()
        self.artwork_verifier_factory = artwork_verifier_factory or ArtworkVerificationService

    def create_preview_set(
        self,
        db: Session,
        *,
        upload_id: str,
        style_key: str,
        presentation: PetPresentation | str = "neutral",
        render_inline: bool = True,
        is_test: bool = False,
    ) -> PreviewSet:
        upload = db.get(Upload, upload_id)
        if upload is None:
            raise ValueError("Upload not found.")
        if upload.validation_status != "accepted":
            raise ValueError("Upload must pass validation before preview generation.")
        prompt = self.prompt_builder.build(style_key, presentation=normalize_presentation(presentation))
        preview_set = PreviewSet(
            upload_id=upload.id,
            is_test=bool(is_test or upload.is_test or test_request.get()),
            selected_style=style_key,
            presentation=normalize_presentation(presentation),
            status="queued",
            rendered_prompt=prompt,
        )
        db.add(preview_set)
        db.flush()
        metric_event(db, "preview_started", entity_type="preview_set", entity_id=preview_set.id)
        db.commit()
        if render_inline:
            self.render_previews(db, preview_set.id)
        return preview_set

    def render_previews(self, db: Session, preview_set_id: str) -> PreviewSet:
        preview_set = db.get(PreviewSet, preview_set_id)
        if preview_set is None:
            raise ValueError("Preview set not found.")
        if preview_set.status == "failed":
            return preview_set
        if (
            preview_set.status == "ready"
            and self._completed_slot_count(db, preview_set.id) >= settings.preview_image_count
        ):
            return preview_set
        self._prepare_preview_set_for_rendering(db, preview_set)
        result = preview_set
        for slot_index in range(settings.preview_image_count):
            result = self.render_preview_slot(db, preview_set_id, slot_index, dispatch_remaining=False)
            if result.status == "failed":
                return result
        return result

    @serialized_entity("worker-preview", PreviewSet, slot=True)
    def render_preview_slot(
        self,
        db: Session,
        preview_set_id: str,
        slot_index: int,
        *,
        dispatch_remaining: bool = True,
    ) -> PreviewSet:
        if slot_index < 0 or slot_index >= settings.preview_image_count:
            raise ValueError("Preview slot index is out of range.")
        preview_set = db.get(PreviewSet, preview_set_id)
        if preview_set is None:
            raise ValueError("Preview set not found.")
        # Broker redelivery must not turn a settled quality failure into a reroll.
        if slot_index in preview_set.failed_slot_indexes or preview_set.status == "failed":
            return preview_set
        if (
            preview_set.status == "ready"
            and self._completed_slot_count(db, preview_set.id) >= settings.preview_image_count
        ):
            return preview_set
        self._prepare_preview_set_for_rendering(db, preview_set)
        # Admission may have failed and refunded the job while we waited for the row lock.
        if preview_set.status == "failed":
            return preview_set
        existing_slot = self._preview_image_for_slot(db, preview_set.id, slot_index)
        if existing_slot is not None and existing_slot.render_status == PREVIEW_RENDER_STATUS_READY:
            if dispatch_remaining and slot_index == 0:
                self._dispatch_remaining_slots_once(db, preview_set.id, trigger="slot_ready_existing")
            return self._finalize_preview_set_status(db, preview_set)

        upload = db.get(Upload, preview_set.upload_id)
        if upload is None or not upload.normalized_path or not upload.face_crop_path:
            raise ValueError("Upload reference assets are missing.")
        prompt = preview_set.rendered_prompt or self.prompt_builder.build(
            preview_set.selected_style,
            presentation=preview_set.presentation,
        )
        preview_set.rendered_prompt = prompt
        db.commit()
        active_slot_index: int | None = None
        active_slot_started_at: float | None = None
        active_slot_attempt = 1
        check_artwork = verification_required(upload)
        try:
            active_slot_index = slot_index
            active_slot_started_at = time.perf_counter()
            self._log_worker_event(
                "preview_slot_started",
                preview_set_id=preview_set.id,
                slot_index=slot_index,
                attempt=active_slot_attempt,
            )

            def on_provider_retry(retry: OpenAIImageRetry, slot_index: int = slot_index) -> None:
                nonlocal active_slot_attempt
                active_slot_attempt = retry.attempt + 1
                self._mark_provider_retry(
                    db,
                    preview_set,
                    slot_index=slot_index,
                    retry=retry,
                )

            def on_provider_partial(
                partial_slot_index: int,
                partial_index: int,
                partial_data: bytes,
            ) -> None:
                if check_artwork:
                    return  # Never publish unverified intermediate pixels.
                self._store_preview_slot_partial(
                    db,
                    preview_set,
                    partial_slot_index,
                    partial_index,
                    partial_data,
                )
                if dispatch_remaining and partial_slot_index == 0:
                    self._dispatch_remaining_slots_once(db, preview_set.id, trigger="slot_partial")

            data = self.image_service.generate_preview_slot(
                reference_keys=[upload.normalized_path, upload.face_crop_path],
                prompt=prompt,
                slot_index=slot_index,
                idempotency_key=f"{preview_set.id}:{slot_index}",
                on_retry=on_provider_retry,
                on_partial=None if check_artwork else on_provider_partial,
            )
            if check_artwork:
                self._verify_artwork(
                    db, upload, data, stage="preview", entity_type="preview_set", entity_id=preview_set.id,
                )
            self._clear_provider_retry_notice(db, preview_set)
            self._store_preview_slot(db, preview_set, slot_index, data)
            if dispatch_remaining and slot_index == 0:
                self._dispatch_remaining_slots_once(db, preview_set.id, trigger="slot_ready")
            self._log_worker_event(
                "preview_slot_generated",
                preview_set_id=preview_set.id,
                slot_index=slot_index,
                attempt=active_slot_attempt,
                duration_seconds=self._elapsed_seconds(active_slot_started_at),
            )
        except Exception as exc:
            self._log_worker_event(
                "preview_slot_failed",
                level=logging.WARNING,
                preview_set_id=preview_set.id,
                slot_index=active_slot_index,
                attempt=active_slot_attempt,
                duration_seconds=self._elapsed_seconds(active_slot_started_at),
                error_type=exc.__class__.__name__,
            )
            self._finalize_preview_set_status(
                db,
                preview_set,
                failed_slot_index=slot_index,
                error_message=self._render_error_message(exc),
                stop_after_failure=not dispatch_remaining,
            )
            metric_event(
                db,
                "preview_failed",
                entity_type="preview_set",
                entity_id=preview_set.id,
                payload={"error_type": exc.__class__.__name__, "slot_index": slot_index},
            )
            OpsAlertService().send_image_generation_failure(
                db,
                stage="preview",
                entity_type="preview_set",
                entity_id=preview_set.id,
                exc=exc,
                context={
                    "slot_index": active_slot_index,
                    "attempt": active_slot_attempt,
                    "duration_seconds": self._elapsed_seconds(active_slot_started_at),
                },
            )
            return preview_set
        return self._finalize_preview_set_status(db, preview_set)

    def _prepare_preview_set_for_rendering(self, db: Session, preview_set: PreviewSet) -> None:
        db.refresh(preview_set, with_for_update=True)
        if not preview_set.rendered_prompt:
            preview_set.rendered_prompt = self.prompt_builder.build(
                preview_set.selected_style,
                presentation=preview_set.presentation,
            )
        if preview_set.status not in {"rendering", "failed"}:
            preview_set.status = "rendering"
            preview_set.error_message = None
        elif (
            preview_set.status == "rendering"
            and not preview_set.failed_slot_indexes
            and preview_set.error_message != AI_PROVIDER_RETRY_MESSAGE
        ):
            preview_set.error_message = None
        db.commit()

    def _finalize_preview_set_status(
        self,
        db: Session,
        preview_set: PreviewSet,
        *,
        failed_slot_index: int | None = None,
        error_message: str | None = None,
        stop_after_failure: bool = False,
    ) -> PreviewSet:
        # Worker sessions cache the set while generating. Serialize settlement and
        # reload it so a late success cannot erase another worker's failure.
        db.refresh(preview_set, with_for_update=True)
        ready_slots = set(db.scalars(select(PreviewImage.slot_index).where(
            PreviewImage.preview_set_id == preview_set.id,
            PreviewImage.render_status == PREVIEW_RENDER_STATUS_READY,
        )))
        failed_slots = set(preview_set.failed_slot_indexes)
        if failed_slot_index is not None:
            failed_slots.add(failed_slot_index)
        failed_slots -= ready_slots
        preview_set.failed_slot_indexes = sorted(failed_slots)
        if error_message:
            preview_set.error_message = error_message
        first_slot_blocked = (
            failed_slot_index == 0
            and 0 not in ready_slots
            and settings.openai_preview_first_image_mode
            and preview_set.remaining_slots_dispatched_at is None
        )
        if len(ready_slots) >= settings.preview_image_count:
            was_ready = preview_set.status == "ready"
            preview_set.status = "ready"
            preview_set.error_message = None
            if not was_ready:
                metric_event(db, "preview_generated", entity_type="preview_set", entity_id=preview_set.id)
        elif (
            stop_after_failure
            or first_slot_blocked
            or len(ready_slots | failed_slots) >= settings.preview_image_count
        ):
            preview_set.status = "failed"
        elif preview_set.status != "failed" or failed_slots:
            preview_set.status = "rendering"
        db.commit()
        db.refresh(preview_set)
        return preview_set

    @staticmethod
    def _preview_image_for_slot(db: Session, preview_set_id: str, slot_index: int) -> PreviewImage | None:
        return db.scalars(
            select(PreviewImage).where(
                PreviewImage.preview_set_id == preview_set_id,
                PreviewImage.slot_index == slot_index,
            )
        ).first()

    @staticmethod
    def _completed_slot_count(db: Session, preview_set_id: str) -> int:
        return int(
            db.scalar(
                select(func.count(PreviewImage.id)).where(
                    PreviewImage.preview_set_id == preview_set_id,
                    PreviewImage.render_status == PREVIEW_RENDER_STATUS_READY,
                )
            )
            or 0
        )

    def current_preview_key(self, image: PreviewImage) -> str:
        target_key = self.watermark_service.preview_key(image.image_path)
        if not self.watermark_service.is_current(self.storage, target_key, variant="preview"):
            self.watermark_service.render_to_storage(
                self.storage,
                source_key=image.image_path,
                watermarked_key=target_key,
                variant="preview",
            )
        return target_key

    def current_preview_keys(self, images: list[PreviewImage]) -> dict[str, str]:
        keys: dict[str, str] = {}
        for image in images:
            try:
                keys[image.id] = self.current_preview_key(image)
            except FileNotFoundError:
                continue
        return keys

    def retry_after_seconds(self, preview_set: PreviewSet) -> int | None:
        if preview_set.status != "rendering" or preview_set.error_message != AI_PROVIDER_RETRY_MESSAGE:
            return None
        updated_at = preview_set.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        elapsed = int((datetime.now(UTC) - updated_at).total_seconds())
        return max(OpenAIImageService.RETRY_DELAY_SECONDS - elapsed, 0)

    def _render_error_message(self, exc: Exception) -> str:
        if isinstance(exc, ArtworkRejected):
            return str(exc)
        if isinstance(exc, CleanupUnavailable):
            return "Artwork checks are temporarily unavailable. Please try again later."
        if isinstance(exc, OpenAIImageError):
            return AI_PROVIDER_FAILED_MESSAGE
        return "Preview rendering failed. Please try again."

    def _mark_provider_retry(
        self,
        db: Session,
        preview_set: PreviewSet,
        *,
        slot_index: int,
        retry: OpenAIImageRetry,
    ) -> None:
        payload = {
            "preview_set_id": preview_set.id,
            "slot_index": slot_index,
            "attempt": retry.attempt,
            "max_attempts": retry.max_attempts,
            "retry_after_seconds": retry.delay_seconds,
            "error_type": retry.error_type,
            "status_code": retry.status_code,
            "duration_seconds": retry.duration_seconds,
        }
        self._log_worker_event("preview_provider_retry", level=logging.WARNING, **payload)
        preview_set.status = "rendering"
        preview_set.error_message = AI_PROVIDER_RETRY_MESSAGE
        preview_set.updated_at = datetime.now(UTC)
        metric_event(
            db,
            "preview_provider_retry",
            entity_type="preview_set",
            entity_id=preview_set.id,
            payload=payload,
        )
        db.commit()

    def _clear_provider_retry_notice(self, db: Session, preview_set: PreviewSet) -> None:
        if preview_set.error_message != AI_PROVIDER_RETRY_MESSAGE:
            return
        preview_set.error_message = None
        preview_set.updated_at = datetime.now(UTC)
        db.commit()

    @staticmethod
    def _elapsed_seconds(started_at: float | None) -> float | None:
        if started_at is None:
            return None
        return round(time.perf_counter() - started_at, 3)

    @staticmethod
    def _log_worker_event(event: str, level: int = logging.INFO, **payload: object) -> None:
        logger.log(level, "%s %s", event, json.dumps({"event": event, **payload}, sort_keys=True))

    def _store_preview_slot(self, db: Session, preview_set: PreviewSet, slot_index: int, data: bytes) -> None:
        raw_key = object_key("previews", preview_set.id, f"slot-{slot_index}.jpg")
        watermarked_key = self.watermark_service.preview_key(raw_key)
        self.storage.put_bytes(raw_key, data)
        self.watermark_service.render_to_storage(
            self.storage,
            source_key=raw_key,
            watermarked_key=watermarked_key,
        )
        preview_image = self._preview_image_for_slot(db, preview_set.id, slot_index)
        if preview_image is None:
            preview_image = PreviewImage(
                preview_set=preview_set,
                style_key=preview_set.selected_style,
                slot_index=slot_index,
                image_path=raw_key,
                watermarked_path=watermarked_key,
                render_status=PREVIEW_RENDER_STATUS_READY,
            )
            db.add(preview_image)
        else:
            preview_image.style_key = preview_set.selected_style
            preview_image.image_path = raw_key
            preview_image.watermarked_path = watermarked_key
            preview_image.render_status = PREVIEW_RENDER_STATUS_READY
            preview_image.selected = False
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if self._preview_image_for_slot(db, preview_set.id, slot_index) is None:
                raise

    def _store_preview_slot_partial(
        self,
        db: Session,
        preview_set: PreviewSet,
        slot_index: int,
        partial_index: int,
        data: bytes,
    ) -> None:
        raw_key = object_key("previews", preview_set.id, f"slot-{slot_index}.partial-{partial_index}.jpg")
        watermarked_key = self.watermark_service.preview_key(raw_key)
        self.storage.put_bytes(raw_key, data)
        self.watermark_service.render_to_storage(
            self.storage,
            source_key=raw_key,
            watermarked_key=watermarked_key,
        )
        preview_image = self._preview_image_for_slot(db, preview_set.id, slot_index)
        if preview_image is not None and preview_image.render_status == PREVIEW_RENDER_STATUS_READY:
            return
        if preview_image is None:
            preview_image = PreviewImage(
                preview_set=preview_set,
                style_key=preview_set.selected_style,
                slot_index=slot_index,
                image_path=raw_key,
                watermarked_path=watermarked_key,
                render_status=PREVIEW_RENDER_STATUS_PARTIAL,
            )
            db.add(preview_image)
        else:
            preview_image.style_key = preview_set.selected_style
            preview_image.image_path = raw_key
            preview_image.watermarked_path = watermarked_key
            preview_image.render_status = PREVIEW_RENDER_STATUS_PARTIAL
            preview_image.selected = False
        try:
            db.flush()
            self._log_worker_event(
                "preview_slot_partial_generated",
                preview_set_id=preview_set.id,
                preview_image_id=preview_image.id,
                slot_index=slot_index,
                partial_index=partial_index,
            )
            metric_event(
                db,
                "preview_slot_partial_generated",
                entity_type="preview_image",
                entity_id=preview_image.id,
                payload={
                    "preview_set_id": preview_set.id,
                    "slot_index": slot_index,
                    "partial_index": partial_index,
                },
            )
            db.commit()
        except IntegrityError:
            db.rollback()
            if self._preview_image_for_slot(db, preview_set.id, slot_index) is None:
                raise

    @serialized_entity("dispatch-preview", PreviewSet)
    def _dispatch_remaining_slots_once(self, db: Session, preview_set_id: str, *, trigger: str) -> bool:
        if (
            not settings.openai_preview_first_image_mode
            or settings.run_jobs_inline
            or settings.preview_image_count <= 1
        ):
            return False
        preview_set = db.get(PreviewSet, preview_set_id)
        if preview_set.remaining_slots_dispatched_at is not None:
            return False
        self._log_worker_event(
            "preview_remaining_slots_dispatched",
            preview_set_id=preview_set_id,
            trigger=trigger,
        )
        for next_slot_index in range(1, settings.preview_image_count):
            self._enqueue_preview_slot(preview_set_id, next_slot_index)
        preview_set.remaining_slots_dispatched_at = datetime.now(UTC)
        db.commit()
        return True

    @staticmethod
    def _enqueue_preview_slot(preview_set_id: str, slot_index: int) -> None:
        from app.tasks import render_preview_slot_task

        render_preview_slot_task.delay(preview_set_id, slot_index)

    def select_image(self, db: Session, preview_image_id: str) -> PreviewImage:
        image = db.get(PreviewImage, preview_image_id)
        if image is None:
            raise ValueError("Preview image not found.")
        if image.render_status != PREVIEW_RENDER_STATUS_READY:
            raise ValueError("Preview image is not ready yet.")
        for sibling in image.preview_set.images:
            sibling.selected = sibling.id == image.id
        db.commit()
        metric_event(db, "preview_selected", entity_type="preview_image", entity_id=image.id)
        return image

    @serialized_entity("worker-final", Order)
    def render_final_for_order(self, db: Session, order_id: str) -> FinalRender | None:
        order = db.get(Order, order_id)
        if order is None:
            raise ValueError("Order not found.")
        if order.final_render is not None:
            self.send_final_ready_for_order(db, order)
            return order.final_render
        if self._unpaid_speculative_expired(order):
            self.cleanup_unpaid_speculative_final(db, order.id, force=True)
            return None
        order.render_status = "rendering"
        db.commit()
        try:
            reference_keys = self._final_reference_keys(db, order)
            prompt = self._final_prompt(db, order)
            data = self.image_service.generate_final(
                reference_keys=reference_keys,
                prompt=prompt,
                idempotency_key=f"final:{order.id}",
            )
            final_data, width, height = self._final_jpeg(data)
            if verification_required(order.upload):
                self._verify_artwork(
                    db, order.upload, final_data, stage="final", entity_type="order", entity_id=order.id,
                )
        except Exception as exc:
            order.render_status = "failed"
            db.commit()
            OpsAlertService().send_image_generation_failure(
                db,
                stage="final",
                entity_type="order",
                entity_id=order.id,
                exc=exc,
                context={"payment_status": order.payment_status},
            )
            raise
        db.refresh(order)
        if self._unpaid_speculative_expired(order):
            order.render_status = "not_started"
            order.speculative_render_expires_at = None
            metric_event(db, "final_speculative_discarded", entity_type="order", entity_id=order.id)
            db.commit()
            return None
        key = object_key("finals", order.id, f"{new_id('img')}.jpg")
        self.storage.put_bytes(key, final_data)
        final = FinalRender(order_id=order.id, image_path=key, format="jpeg", width=width, height=height)
        order.render_status = "rendered"
        db.add(final)
        metric_event(
            db,
            "final_generated",
            entity_type="order",
            entity_id=order.id,
            payload={"source": "openai_high_quality"},
        )
        db.commit()
        self.send_final_ready_for_order(db, order)
        from app.services.print_service import PrintService

        PrintService(self.storage).start_ready_paid_prints_for_order(db, order)
        return final

    @staticmethod
    def _final_jpeg(data: bytes) -> tuple[bytes, int, int]:
        with Image.open(io.BytesIO(data)) as image:
            normalized = image.convert("RGB")
            width, height = normalized.size
            output = io.BytesIO()
            normalized.save(output, format="JPEG", quality=94, optimize=True)
        return output.getvalue(), width, height

    def _final_source_key(self, db: Session, order: Order) -> str:
        preview_image = order.preview_image
        if preview_image is None or not preview_image.image_path:
            raise ValueError("Selected preview reference is missing.")
        if preview_image.render_status != PREVIEW_RENDER_STATUS_READY:
            raise ValueError("Selected preview image is not ready yet.")
        source_key = preview_image.image_path
        watermarked_key = (preview_image.watermarked_path or "").strip()
        if source_key == watermarked_key or self._looks_like_watermarked_key(source_key):
            raise ValueError("Final HD must use the selected unwatermarked preview.")
        try:
            self.storage.read_bytes(source_key)
        except FileNotFoundError as exc:
            logger.warning("Selected preview reference missing for order %s: %s", order.id, source_key)
            metric_event(
                db,
                "final_preview_reference_missing",
                entity_type="order",
                entity_id=order.id,
                payload={
                    "preview_image_id": preview_image.id,
                    "preview_image_path": source_key,
                },
            )
            raise FileNotFoundError("Selected preview reference asset is missing.") from exc
        return source_key

    def cleanup_unpaid_speculative_final(self, db: Session, order_id: str, *, force: bool = False) -> Order | None:
        order = db.get(Order, order_id)
        if order is None or order.payment_status == "paid":
            return order
        if not force and not self._unpaid_speculative_expired(order):
            return order

        final = db.scalars(select(FinalRender).where(FinalRender.order_id == order.id)).first()
        if final is not None:
            self.storage.delete(final.image_path)
            self.storage.delete(FinalAssetService(self.storage).gallery_thumbnail_key(order))
            db.delete(final)
            db.flush()
            db.expire(order, ["final_render"])
        order.render_status = "not_started"
        order.speculative_render_expires_at = None
        metric_event(db, "final_speculative_cleaned", entity_type="order", entity_id=order.id)
        db.commit()
        return order

    def _verify_artwork(self, db, upload, data, *, stage, entity_type, entity_id):
        verifier = self.artwork_verifier_factory()
        try:
            verifier.verify(data=data, reference=self.storage.read_bytes(upload.normalized_path), stage=stage)
        finally:
            for metric in verifier.metrics:
                metric_event(
                    db, metric.event_name, entity_type=entity_type, entity_id=entity_id, payload=metric.payload,
                )
            db.commit()

    def send_final_ready_for_order(self, db: Session, order: Order) -> None:
        if order.payment_status != "paid" or order.render_status != "rendered" or order.final_render is None:
            return
        if order.final_render.delivery_email_sent_at is not None:
            return
        self._send_final_ready_email(db, order, order.final_render.image_path)

    def _unpaid_speculative_expired(self, order: Order) -> bool:
        if order.payment_status == "paid":
            return False
        expires_at = order.speculative_render_expires_at
        if expires_at is None:
            return True
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        return expires_at <= datetime.now(UTC)

    def _final_reference_keys(self, db: Session, order: Order) -> list[str]:
        upload = order.upload
        preview_image = order.preview_image
        if upload is None or not upload.normalized_path or not upload.face_crop_path:
            raise ValueError("Upload reference assets are missing.")
        if preview_image is None or not preview_image.image_path:
            raise ValueError("Selected preview reference is missing.")
        if preview_image.render_status != PREVIEW_RENDER_STATUS_READY:
            raise ValueError("Selected preview image is not ready yet.")
        source_key = preview_image.image_path
        watermarked_key = (preview_image.watermarked_path or "").strip()
        if source_key == watermarked_key or self._looks_like_watermarked_key(source_key):
            raise ValueError("Final HD must use the selected unwatermarked preview.")

        try:
            self.storage.read_bytes(source_key)
        except FileNotFoundError as exc:
            logger.warning(
                "Selected preview reference missing for order %s: %s",
                order.id,
                source_key,
            )
            metric_event(
                db,
                "final_preview_reference_missing",
                entity_type="order",
                entity_id=order.id,
                payload={
                    "preview_image_id": preview_image.id,
                    "preview_image_path": source_key,
                },
            )
            raise FileNotFoundError("Selected preview reference asset is missing.") from exc

        for key in (upload.normalized_path, upload.face_crop_path):
            self.storage.read_bytes(key)

        return [source_key, upload.normalized_path, upload.face_crop_path]

    def _final_prompt(self, db: Session, order: Order) -> str:
        preview_image = order.preview_image
        if preview_image is None:
            raise ValueError("Selected preview image is missing.")
        preview_set = preview_image.preview_set
        if preview_set is None:
            raise ValueError("Selected preview set is missing.")

        if preview_set.rendered_prompt:
            metric_event(
                db,
                "final_prompt_snapshot_used",
                entity_type="order",
                entity_id=order.id,
                payload={"preview_set_id": preview_set.id},
            )
            base_prompt = preview_set.rendered_prompt
        else:
            metric_event(
                db,
                "final_prompt_fallback_used",
                entity_type="order",
                entity_id=order.id,
                payload={"preview_set_id": preview_set.id, "style_key": preview_image.style_key},
            )
            base_prompt = self.prompt_builder.build(
                preview_image.style_key,
                presentation=preview_set.presentation,
            )
        return "\n\n".join([base_prompt, HD_FIDELITY_BLOCK])

    @staticmethod
    def _looks_like_watermarked_key(key: str) -> bool:
        normalized_parts = [part.lower() for part in key.replace("\\", "/").split("/")]
        return any("watermark" in part or "share" == part for part in normalized_parts)

    def _send_final_ready_email(self, db: Session, order: Order, final_key: str) -> None:
        if order.user is None:
            metric_event(
                db,
                "final_delivery_email_failed",
                entity_type="order",
                entity_id=order.id,
                payload={"reason": "missing_user"},
            )
            db.commit()
            return
        download_url = self.storage.signed_url(final_key, expires_in=settings.hd_download_link_ttl_seconds)
        order_url = (
            f"{settings.web_base_url}/order-success/{order.id}"
            f"?access_token={create_order_access_token(order.id)}"
        )
        try:
            EmailService().send_final_ready(
                email=order.user.email,
                order_url=order_url,
                download_url=download_url,
            )
        except Exception as exc:
            logger.error("Final-ready email failed: %s", type(exc).__name__)
            metric_event(
                db,
                "final_delivery_email_failed",
                entity_type="order",
                entity_id=order.id,
                payload={"error_type": exc.__class__.__name__},
            )
            db.commit()
            return
        if order.final_render is not None:
            order.final_render.delivery_email_sent_at = datetime.now(UTC)
        metric_event(db, "final_delivery_email_sent", entity_type="order", entity_id=order.id)
        db.commit()
        try:
            SaleNotificationService().send_order_sale(
                db,
                order,
                session={
                    "id": order.stripe_session_id,
                    "payment_status": order.payment_status,
                    "notification_source": "final_delivery_recovery",
                },
            )
        except Exception:
            logger.exception("sale_notification_final_delivery_recovery_failed", extra={"order_id": order.id})
            db.rollback()
