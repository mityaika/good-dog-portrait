from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Order, User
from app.observability import metric_event
from app.schemas import CheckoutResponse, FinalRenderOut, OrderOut, PrintOptionOut, PrintOrderOut
from app.security import current_user_optional, current_user_required, require_csrf, verify_order_access_token
from app.services.billing import BillingService
from app.services.final_assets import FinalAssetService
from app.services.final_render import FinalRenderDispatcher
from app.services.print_catalog import get_print_option
from app.services.print_service import PrintService
from app.services.storage import StorageService

router = APIRouter(prefix="/orders", tags=["orders"])
logger = logging.getLogger(__name__)


def _authorize_order_access(
    db: Session,
    order: Order,
    *,
    user: User | None,
    session_id: str | None = None,
    access_token: str | None = None,
) -> Order:
    if user is not None and order.user_id == user.id:
        return order
    token_matches = verify_order_access_token(order.id, access_token)
    if not token_matches:
        if user is not None:
            raise HTTPException(status_code=404, detail="Order not found")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return order


def _order_out(order: Order) -> OrderOut:
    final = None
    final_asset_service = FinalAssetService()
    final_key = final_asset_service.available_final_key(order)
    storage = StorageService()
    if final_key is not None and order.final_render is not None:
        final = FinalRenderOut(
            image_url=storage.signed_url(final_key),
            format=order.final_render.format,
            width=order.final_render.width,
            height=order.final_render.height,
        )
    preview_image_url = None
    if order.preview_image is not None and order.preview_image.watermarked_path:
        preview_image_url = storage.signed_url(order.preview_image.watermarked_path)
    print_service = PrintService()
    return OrderOut(
        id=order.id,
        product_type=order.product_type,
        payment_status=order.payment_status,
        render_status=order.render_status,
        checkout_url=order.checkout_url,
        created_at=order.created_at,
        preview_image_url=preview_image_url,
        final_render=final,
        print_options=[
            PrintOptionOut(
                sku=option.sku,
                title=option.title,
                size_label=option.size_label,
                retail_price_label=print_service.format_amount_label(option.retail_amount_cents),
                charged_price_label=print_service.format_amount_label(option.charged_amount_cents),
                hd_credit_label=print_service.format_amount_label(option.hd_credit_amount_cents),
            )
            for option in print_service.visible_options_for_order(order)
        ],
        print_orders=[
            _print_order_out(print_order)
            for print_order in sorted(order.print_orders, key=lambda item: item.created_at, reverse=True)
        ],
    )


def _print_order_out(print_order) -> PrintOrderOut:
    try:
        option = get_print_option(print_order.sku)
        title = option.title
        size_label = option.size_label
    except ValueError:
        title = "Printed poster"
        size_label = print_order.sku
    tracking = print_order.tracking_json or {}
    storage = StorageService()
    return PrintOrderOut(
        id=print_order.id,
        sku=print_order.sku,
        title=title,
        size_label=size_label,
        payment_status=print_order.payment_status,
        status=print_order.status,
        retail_price_label=PrintService.format_amount_label(print_order.retail_amount_cents),
        charged_price_label=PrintService.format_amount_label(print_order.charged_amount_cents),
        shipping_price_label=PrintService.format_amount_label(print_order.shipping_rate_cents)
        if print_order.shipping_rate_cents
        else None,
        shipping_method_name=print_order.shipping_method_name,
        shipping_delivery_label=(print_order.shipping_eta_json or {}).get("delivery_label"),
        print_proof_url=storage.signed_url(print_order.print_asset_path) if print_order.print_asset_path else None,
        created_at=print_order.created_at,
        provider_error_message=print_order.provider_error_message,
        tracking_url=tracking.get("url"),
        tracking_number=tracking.get("number"),
    )


def _refresh_order_state(
    db: Session,
    order: Order,
    *,
    session_id: str | None = None,
    ensure_paid_render: bool = False,
) -> Order:
    if order.payment_status == "pending":
        try:
            order = BillingService().reconcile_stripe_checkout_session(db, order=order, session_id=session_id)
        except Exception:
            logger.warning("stripe_checkout_reconcile_failed", extra={"order_id": order.id}, exc_info=True)
    if ensure_paid_render and order.payment_status == "paid":
        FinalRenderDispatcher().start_for_paid_order(db, order)
    if order.print_orders:
        try:
            PrintService().recover_duplicate_external_id_failures(db, order)
        except Exception:
            logger.warning("print_order_recovery_failed", extra={"order_id": order.id}, exc_info=True)
    return order


@router.get("", response_model=list[OrderOut])
def list_orders(
    db: Session = Depends(get_db),
    user: User = Depends(current_user_required),
) -> list[OrderOut]:
    orders = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc())).all()
    return [_order_out(_refresh_order_state(db, order)) for order in orders]


@router.get("/{order_id}", response_model=OrderOut)
def get_order(
    order_id: str,
    session_id: str | None = Query(default=None),
    access_token: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
) -> OrderOut:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    order = _authorize_order_access(db, order, user=user, session_id=session_id, access_token=access_token)
    order = _refresh_order_state(db, order, session_id=session_id, ensure_paid_render=True)
    return _order_out(order)


@router.get("/{order_id}/final/share-file")
def get_final_share_file(
    order_id: str,
    session_id: str | None = Query(default=None),
    access_token: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user_optional),
) -> Response:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    order = _authorize_order_access(db, order, user=user, session_id=session_id, access_token=access_token)
    order = _refresh_order_state(db, order, session_id=session_id, ensure_paid_render=True)

    final_asset_service = FinalAssetService()
    final_key = final_asset_service.available_final_key(order)
    if final_key is None or order.final_render is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Final image not available")

    try:
        data = StorageService().read_bytes(final_key)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Final image not available") from exc

    extension = _final_file_extension(order.final_render.format)
    return Response(
        content=data,
        media_type=_final_media_type(order.final_render.format),
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'inline; filename="dog-portrait-{order.id}.{extension}"',
        },
    )


def _final_media_type(format_name: str) -> str:
    normalized = format_name.lower()
    if normalized in {"jpg", "jpeg"}:
        return "image/jpeg"
    if normalized == "png":
        return "image/png"
    if normalized == "webp":
        return "image/webp"
    return "application/octet-stream"


def _final_file_extension(format_name: str) -> str:
    normalized = format_name.lower()
    if normalized == "jpeg":
        return "jpg"
    if normalized in {"jpg", "png", "webp"}:
        return normalized
    return "jpg"


@router.post("/{order_id}/retry-checkout", response_model=CheckoutResponse)
def retry_failed_order_checkout(
    order_id: str,
    _csrf: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    user: User = Depends(current_user_required),
) -> CheckoutResponse:
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if order.payment_status != "failed":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only failed payments can be retried.")
    try:
        retry_order = BillingService().create_hd_checkout(
            db,
            preview_image_id=order.preview_image_id,
            user_id=user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    FinalRenderDispatcher().start_for_checkout(db, retry_order)
    return CheckoutResponse(
        order_id=retry_order.id,
        checkout_url=retry_order.checkout_url or "",
        payment_status=retry_order.payment_status,
    )


@router.post("/{order_id}/resume-render", response_model=OrderOut)
def resume_paid_order_render(
    order_id: str,
    _csrf: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    user: User = Depends(current_user_required),
) -> OrderOut:
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if order.payment_status != "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only paid orders can resume rendering.")
    if order.final_render is not None:
        return _order_out(order)
    if order.render_status in {"queued", "rendering"}:
        return _order_out(order)
    FinalRenderDispatcher().start_for_paid_order(db, order)
    db.refresh(order)
    return _order_out(order)


@router.delete("/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_failed_order_from_gallery(
    order_id: str,
    _csrf: None = Depends(require_csrf),
    db: Session = Depends(get_db),
    user: User = Depends(current_user_required),
) -> Response:
    order = db.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    if order.payment_status == "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Paid orders cannot be removed.")
    if order.payment_status != "failed" and order.render_status != "not_started":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only failed or inactive unpaid orders can be removed.",
        )
    order = BillingService().expire_open_checkout_session(db, order=order)
    if order.payment_status == "paid":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This order has already been paid.")
    db.delete(order)
    metric_event(db, "incomplete_order_removed", entity_type="order", entity_id=order.id)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
