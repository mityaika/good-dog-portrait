from __future__ import annotations

import io
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.orders import _order_out, _refresh_order_state
from app.database import get_db
from app.models import Order, User
from app.schemas import GalleryItem
from app.security import current_user_required
from app.services.final_assets import FinalAssetService
from app.services.final_render import ACTIVE_RENDER_STATUSES, FinalRenderDispatcher
from app.services.preview import PreviewService
from app.services.storage import StorageService
from app.services.styles import title_for_style

router = APIRouter(prefix="/gallery", tags=["gallery"])


def _gallery_order_rank(order: Order) -> tuple[int, object]:
    if order.payment_status == "paid" and order.render_status == "rendered":
        return (5, order.created_at)
    if order.payment_status == "paid" and order.render_status in ACTIVE_RENDER_STATUSES:
        return (4, order.created_at)
    if order.payment_status == "paid":
        return (3, order.created_at)
    if order.payment_status == "pending":
        return (2, order.created_at)
    if order.payment_status == "failed":
        return (1, order.created_at)
    return (0, order.created_at)


def _dedupe_gallery_orders(orders: list[Order]) -> list[Order]:
    best_by_preview_image: dict[str, Order] = {}
    for order in orders:
        current = best_by_preview_image.get(order.preview_image_id)
        if current is None or _gallery_order_rank(order) > _gallery_order_rank(current):
            best_by_preview_image[order.preview_image_id] = order
    return sorted(best_by_preview_image.values(), key=lambda order: order.created_at, reverse=True)


@router.get("", response_model=list[GalleryItem])
def gallery(
    db: Session = Depends(get_db),
    user: User = Depends(current_user_required),
) -> list[GalleryItem]:
    storage = StorageService()
    preview_service = PreviewService(storage=storage)
    final_asset_service = FinalAssetService(storage)
    orders = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc())).all()
    refreshed_orders: list[Order] = []
    items: list[GalleryItem] = []
    for order in orders:
        order = _refresh_order_state(db, order)
        if order.payment_status == "paid" and order.render_status in ACTIVE_RENDER_STATUSES:
            FinalRenderDispatcher().start_for_paid_order(db, order)
            db.refresh(order)
        refreshed_orders.append(order)
    visible_orders = _dedupe_gallery_orders(refreshed_orders)
    current_keys = preview_service.current_preview_keys([order.preview_image for order in visible_orders])
    for order in visible_orders:
        thumbnail_url = None
        image_kind = "pending"
        can_complete_payment = order.payment_status == "pending" and bool(order.checkout_url)
        can_resume_render = (
            order.payment_status == "paid"
            and order.final_render is None
            and order.render_status not in {"queued", "rendering", "rendered"}
        )
        if order.payment_status == "paid" and order.render_status == "rendered":
            thumbnail_key = final_asset_service.ensure_gallery_thumbnail(order)
            if thumbnail_key:
                thumbnail_url = storage.signed_url(thumbnail_key)
                image_kind = "final_thumbnail"
            else:
                image_kind = "support_needed"
        elif order.payment_status == "paid" and order.render_status == "failed":
            image_kind = "pending"
        elif order.payment_status == "failed":
            image_kind = "payment_failed"
        items.append(
            GalleryItem(
                order=_order_out(order),
                preview_image_url=storage.signed_url(
                    current_keys.get(order.preview_image.id, order.preview_image.watermarked_path)
                ),
                gallery_thumbnail_url=thumbnail_url,
                gallery_image_kind=image_kind,
                style_key=order.preview_image.style_key,
                style_name=title_for_style(order.preview_image.style_key),
                can_complete_payment=can_complete_payment,
                can_retry_payment=order.payment_status == "failed",
                can_resume_render=can_resume_render,
                can_remove=order.payment_status == "failed"
                or (order.payment_status != "paid" and order.render_status == "not_started"),
            )
        )
    return items


@router.get("/downloads.zip")
def download_gallery_finals_zip(
    db: Session = Depends(get_db),
    user: User = Depends(current_user_required),
) -> Response:
    storage = StorageService()
    final_asset_service = FinalAssetService(storage)
    orders = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc())).all()

    output = io.BytesIO()
    included = 0
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for order in _dedupe_gallery_orders(orders):
            order = _refresh_order_state(db, order)
            final_key = final_asset_service.available_final_key(order)
            if final_key is None or order.final_render is None:
                continue
            try:
                data = storage.read_bytes(final_key)
            except FileNotFoundError:
                continue
            included += 1
            archive.writestr(_final_download_filename(order, included), data)

    if included == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No rendered portraits available")

    return Response(
        content=output.getvalue(),
        media_type="application/zip",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": 'attachment; filename="dog-portrait-gallery.zip"',
        },
    )


def _final_download_filename(order: Order, index: int) -> str:
    style = order.preview_image.style_key.replace("_", "-")
    extension = _final_download_extension(order.final_render.format if order.final_render else "jpeg")
    return f"{index:02d}-{style}-{order.id}.{extension}"


def _final_download_extension(format_name: str) -> str:
    normalized = format_name.lower()
    if normalized == "jpeg":
        return "jpg"
    if normalized in {"jpg", "png", "webp"}:
        return normalized
    return "jpg"
