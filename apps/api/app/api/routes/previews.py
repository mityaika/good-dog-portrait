from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import PreviewReservation, PreviewSet, User
from app.schemas import PreviewRequest, PreviewResponse, PreviewShareOut
from app.security import current_user_optional
from app.services.openai_image import OpenAIImageError
from app.services.preview import PreviewService
from app.services.preview_quota import PreviewQuotas, browser_identity, network_identity
from app.services.serialization import serialized
from app.services.share import PreviewShareService
from app.services.storage import StorageService
from app.tasks import render_preview_slot_task

router = APIRouter(prefix="/previews", tags=["previews"])


def _response(preview_set: PreviewSet) -> PreviewResponse:
    storage = StorageService()
    preview_service = PreviewService()
    images = sorted(
        (image for image in preview_set.images if image.slot_index not in preview_set.failed_slot_indexes),
        key=lambda item: item.slot_index,
    )
    current_keys = preview_service.current_preview_keys(images)
    return PreviewResponse(
        preview_set_id=preview_set.id,
        status=preview_set.status,
        presentation=preview_set.presentation,
        expected_image_count=settings.preview_image_count,
        failed_slot_indexes=preview_set.failed_slot_indexes,
        error_message=preview_set.error_message,
        retry_after_seconds=preview_service.retry_after_seconds(preview_set),
        images=[
            {
                "id": image.id,
                "style_key": image.style_key,
                "slot_index": image.slot_index,
                "image_url": storage.signed_url(current_keys.get(image.id, image.watermarked_path)),
                "selected": image.selected,
                "render_status": image.render_status,
            }
            for image in images
        ],
    )


def _initial_preview_slots() -> range:
    if settings.openai_preview_first_image_mode:
        return range(min(settings.preview_image_count, 1))
    return range(settings.preview_image_count)


def _generate(
    request: PreviewRequest, http_request: Request, db: Session, user: User | None, browser_id: str,
    *, is_test: bool = False, request_key: str | None = None, request_fingerprint: str | None = None,
):
    quotas = PreviewQuotas()
    reservation = None
    published = False
    try:
        reservation = quotas.reserve(
            db,
            upload_id=request.upload_id,
            browser_id=browser_id,
            user_id=user.id if user else None,
            network_id=network_identity(http_request),
            request_key=request_key,
            request_fingerprint=request_fingerprint,
        )
        preview_set = PreviewService().create_preview_set(
            db,
            upload_id=request.upload_id,
            is_test=is_test,
            style_key=request.style,
            presentation=request.presentation,
            render_inline=False,
        )
        reservation.preview_set_id = preview_set.id
        db.commit()
        if settings.run_jobs_inline:
            published = True  # Starting local work consumes the set, even if its provider fails.
            PreviewService().render_previews(db, preview_set.id)
        else:
            for slot_index in _initial_preview_slots():
                render_preview_slot_task.delay(preview_set.id, slot_index)
                published = True
        reservation.state = "published"
        db.commit()
    except Exception as exc:
        db.rollback()
        if reservation is not None:
            try:
                if not published:
                    quotas.release(db, reservation.id)
                else:
                    reservation.state = "published"
                    db.commit()
            except Exception:
                # A DB outage must not admit more work. Uncertain reservations
                # remain charged until the documented manual reconciliation.
                db.rollback()
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, ValueError):
            raise HTTPException(400, detail=str(exc)) from exc
        if isinstance(exc, OpenAIImageError):
            raise HTTPException(502, detail="Image generation is temporarily unavailable.") from exc
        raise HTTPException(
            503, detail={"code": "quota_unavailable", "message": "Unable to start previews. Please try again shortly."}
        ) from exc
    db.refresh(preview_set)
    response = _response(preview_set)
    response.quota = quotas.snapshot(db, request.upload_id, browser_id, user.id if user else None)
    return response


@router.post("", response_model=PreviewResponse)
def create_previews(
    request: PreviewRequest,
    http_request: Request,
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
    browser_id: str = Depends(browser_identity),
) -> PreviewResponse:
    if not request.request_id:
        return _generate(request, http_request, db, user, browser_id)
    key = _request_key(browser_id, request.request_id)
    fingerprint = hashlib.sha256(request.model_dump_json(exclude={"request_id"}).encode()).hexdigest()
    # The existing pinned advisory lock spans service commits and queue publication.
    # A retry can only observe or return the original reservation, never reserve twice.
    with serialized(db, f"preview-request:{key}") as locked:
        existing = locked.scalar(select(PreviewReservation).where(PreviewReservation.request_key == key))
        if existing:
            if existing.request_fingerprint != fingerprint:
                raise HTTPException(409, detail={"code": "request_conflict"})
            return _reserved_response(locked, existing, user)
        return _generate(request, http_request, locked, user, browser_id,
                         request_key=key, request_fingerprint=fingerprint)


def _request_key(browser_id: str, request_id: str) -> str:
    return hashlib.sha256(f"{browser_id}:{request_id}".encode()).hexdigest()


def _reserved_response(db: Session, reservation: PreviewReservation, user: User | None) -> PreviewResponse:
    if reservation.state == "released":
        raise HTTPException(410, detail={"code": "request_failed"})
    if not reservation.preview_set_id:
        # An interrupted admission is deliberately fail-closed, including after a crash.
        raise HTTPException(409, detail={"code": "request_pending"})
    preview_set = db.get(PreviewSet, reservation.preview_set_id)
    response = _response(preview_set)
    response.quota = PreviewQuotas().snapshot(db, reservation.upload_id, reservation.browser_id,
                                              user.id if user else None)
    return response


@router.get("/requests/{request_id}", response_model=PreviewResponse)
def preview_request_status(
    request_id: str, db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional), browser_id: str = Depends(browser_identity),
) -> PreviewResponse:
    reservation = db.scalar(select(PreviewReservation).where(
        PreviewReservation.request_key == _request_key(browser_id, request_id)))
    if not reservation:
        raise HTTPException(404, detail={"code": "request_not_found"})
    return _reserved_response(db, reservation, user)


@router.post("/{preview_set_id}/reroll", response_model=PreviewResponse)
def reroll_previews(
    preview_set_id: str,
    http_request: Request,
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
    browser_id: str = Depends(browser_identity),
) -> PreviewResponse:
    old_set = db.get(PreviewSet, preview_set_id)
    if old_set is None:
        raise HTTPException(404, detail="Preview set not found")
    return _generate(
        PreviewRequest(upload_id=old_set.upload_id, style=old_set.selected_style, presentation=old_set.presentation),
        http_request,
        db,
        user,
        browser_id,
        is_test=old_set.is_test,
    )


@router.post("/images/{preview_image_id}/select")
def select_preview_image(preview_image_id: str, db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        image = PreviewService().select_image(db, preview_image_id)
    except ValueError as exc:
        status_code = status.HTTP_400_BAD_REQUEST if "not ready" in str(exc).lower() else status.HTTP_404_NOT_FOUND
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return {"preview_image_id": image.id, "status": "selected"}


@router.post("/images/{preview_image_id}/share", response_model=PreviewShareOut)
def share_preview_image(preview_image_id: str, db: Session = Depends(get_db)) -> PreviewShareOut:
    service = PreviewShareService()
    try:
        share = service.create_for_preview(db, preview_image_id)
    except ValueError as exc:
        status_code = status.HTTP_400_BAD_REQUEST if "not ready" in str(exc).lower() else status.HTTP_404_NOT_FOUND
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    return PreviewShareOut(
        share_id=share.id,
        preview_image_id=share.preview_image_id,
        share_url=service.share_url(share),
        image_url=service.image_url(share),
    )


@router.get("/{preview_set_id}", response_model=PreviewResponse)
def get_preview_set(
    preview_set_id: str,
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
    browser_id: str = Depends(browser_identity),
) -> PreviewResponse:
    preview_set = db.get(PreviewSet, preview_set_id)
    if preview_set is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Preview set not found")
    response = _response(preview_set)
    response.quota = PreviewQuotas().snapshot(db, preview_set.upload_id, browser_id, user.id if user else None)
    return response
