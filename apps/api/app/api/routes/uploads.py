from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Upload, User
from app.observability import metric_event
from app.schemas import UploadResponse, ValidationResult
from app.security import current_user_optional
from app.services.cleanup_types import CleanupRejected, CleanupUnavailable
from app.services.dog_validation import DogValidationService
from app.services.image_prep import ImagePrepService
from app.services.preview_quota import browser_identity
from app.services.reference_preparation import REFERENCE_POLICY, ReferencePreparationService
from app.services.storage import StorageService, extension_for_content_type, object_key
from app.test_traffic import test_request

router = APIRouter(prefix="/uploads", tags=["uploads"])


def _record_rejection(db: Session, upload: Upload, validation: ValidationResult) -> None:
    # Free-form model reasons may reproduce text in the customer's photo.
    payload = validation.model_dump(exclude={"reasons"})
    payload["reason_count"] = len(validation.reasons)
    metric_event(db, "upload_rejected", entity_type="upload", entity_id=upload.id, payload=payload)


@router.post("/dog-photo", response_model=UploadResponse)
async def upload_dog_photo(
    file: UploadFile = File(...),
    mask_human_faces: bool = Form(False),
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
    browser_id: str = Depends(browser_identity),
) -> UploadResponse:
    if settings.photo_cleanup_enabled:
        return await _prepared_upload(file, db, user, browser_id=browser_id, mask_human_faces=mask_human_faces)
    if mask_human_faces:
        raise HTTPException(status_code=503, detail={"validation": {
            "allowed": False, "reasons": ["Local face masking is unavailable. Please try again later."],
        }})
    data = await file.read(settings.max_upload_bytes + 1)
    validator = DogValidationService()
    validation = await validator.validate(content_type=file.content_type, data=data)
    upload = Upload(
        user_id=user.id if user else None,
        browser_id=browser_id,
        is_test=test_request.get(),
        source_path="pending",
        validation_status="accepted" if validation.allowed else "rejected",
        validation_payload=validation.model_dump(),
    )
    db.add(upload)
    db.flush()
    for validation_metric in validator.metrics:
        metric_event(
            db,
            validation_metric.event_name,
            entity_type="upload",
            entity_id=upload.id,
            payload=validation_metric.payload,
        )
    ext = extension_for_content_type(file.content_type)
    source_key = object_key("uploads", upload.id, f"original.{ext}")
    storage = StorageService()
    if len(data) <= settings.max_upload_bytes:
        storage.put_bytes(source_key, data)
        upload.source_path = source_key

    normalized_key = None
    face_key = None
    if validation.allowed:
        normalized_key, face_key = ImagePrepService(storage).prepare(upload_id=upload.id, data=data)
        upload.normalized_path = normalized_key
        upload.face_crop_path = face_key
    else:
        _record_rejection(db, upload, validation)
    metric_event(db, "upload_started", entity_type="upload", entity_id=upload.id)
    db.commit()
    if not validation.allowed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"upload_id": upload.id, "validation": validation.model_dump()},
        )
    return UploadResponse(
        upload_id=upload.id,
        validation=validation,
        normalized_asset_id=normalized_key,
        face_crop_asset_id=face_key,
        prepared_thumbnail_url=storage.signed_url(normalized_key) if normalized_key else None,
    )


async def _prepared_upload(
    file: UploadFile, db: Session, user: User | None, *, browser_id: str, mask_human_faces: bool = False,
) -> UploadResponse:
    deadline = time.monotonic() + settings.photo_cleanup_timeout_seconds
    service = ReferencePreparationService()
    prepared = None
    data = None
    thumbnail_url = None
    error_status = 422
    validation = ValidationResult(allowed=False, quality_score=0)
    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            data = await file.read(settings.max_upload_bytes + 1)
            prepared = await service.prepare(
                data=data, content_type=file.content_type, deadline=deadline, mask_human_faces=mask_human_faces,
            )
            validation = prepared.validation
    except CleanupRejected as exc:
        validation.reasons = [str(exc)]
    except (CleanupUnavailable, TimeoutError) as exc:
        error_status = 503
        validation.reasons = [str(exc) or "Photo processing timed out. Please try again later."]

    upload = Upload(
        user_id=user.id if user else None,
        browser_id=browser_id,
        is_test=test_request.get(),
        source_path="pending",
        validation_status="rejected",
        validation_payload=validation.model_dump(),
    )
    db.add(upload)
    db.flush()
    for metric in service.metrics:
        metric_event(db, metric.event_name, entity_type="upload", entity_id=upload.id, payload=metric.payload)
    thumbnail_key = None
    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            storage = StorageService()
            # Never persist the truncated prefix of an oversized upload as an original.
            if data is not None and len(data) <= settings.max_upload_bytes:
                source_key = object_key(
                    "uploads", upload.id, f"original.{extension_for_content_type(file.content_type)}"
                )
                await asyncio.to_thread(storage.put_bytes, source_key, data)
                upload.source_path = source_key
            if prepared is not None:
                reference_key = object_key("uploads", upload.id, "normalized.png")
                face_key = object_key("uploads", upload.id, "face-crop.png")
                thumbnail_key = object_key("uploads", upload.id, "thumbnail.jpg")
                for key, content in (
                    (reference_key, prepared.reference),
                    (face_key, prepared.face),
                    (thumbnail_key, prepared.thumbnail),
                ):
                    await asyncio.to_thread(storage.put_bytes, key, content)
                thumbnail_url = await asyncio.to_thread(storage.signed_url, thumbnail_key, expires_in=900)
                # Mark accepted only after all assets exist and the deadline still holds.
                if time.monotonic() >= deadline:
                    raise TimeoutError
                upload.normalized_path = reference_key
                upload.face_crop_path = face_key
                upload.validation_status = "accepted"
                upload.validation_payload = {
                    **validation.model_dump(),
                    "reference_policy": REFERENCE_POLICY,
                    "face_privacy_requested": prepared.face_privacy_requested,
                    "faces_masked": prepared.faces_masked,
                    "cleanup": {
                        "method": prepared.method,
                        "width": prepared.width,
                        "height": prepared.height,
                    },
                }
    except Exception:
        error_status = 503
        validation = ValidationResult(
            allowed=False,
            quality_score=0,
            reasons=["Photo processing is unavailable. Please try again later."],
        )
        upload.validation_status = "rejected"
        upload.normalized_path = upload.face_crop_path = None
        upload.validation_payload = validation.model_dump()
    if upload.validation_status != "accepted":
        _record_rejection(db, upload, validation)
    metric_event(db, "upload_started", entity_type="upload", entity_id=upload.id)
    db.commit()
    if upload.validation_status != "accepted":
        raise HTTPException(
            status_code=error_status, detail={"upload_id": upload.id, "validation": validation.model_dump()}
        )
    return UploadResponse(
        upload_id=upload.id,
        validation=validation,
        normalized_asset_id=upload.normalized_path,
        face_crop_asset_id=upload.face_crop_path,
        cleanup_method=prepared.method,
        prepared_thumbnail_url=thumbnail_url,
        faces_masked=prepared.faces_masked,
        face_privacy_requested=prepared.face_privacy_requested,
    )
