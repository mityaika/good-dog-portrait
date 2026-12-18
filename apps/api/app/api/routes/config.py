from __future__ import annotations

from fastapi import APIRouter

from app.config import settings
from app.schemas import PrintOptionOut, PublicConfigOut
from app.services.print_catalog import visible_print_options
from app.services.print_service import PrintService, print_checkout_enabled

router = APIRouter(prefix="/config", tags=["config"])


@router.get("/public", response_model=PublicConfigOut)
def public_config() -> PublicConfigOut:
    print_package_options: list[PrintOptionOut] = []
    if print_checkout_enabled(settings):
        print_package_options = [
            PrintOptionOut(
                sku=option.sku,
                title=option.title,
                size_label=option.size_label,
                retail_price_label=PrintService.format_amount_label(option.retail_amount_cents),
                charged_price_label=PrintService.format_amount_label(option.retail_amount_cents),
                hd_credit_label=PrintService.format_amount_label(0),
            )
            for option in visible_print_options()
        ]
    return PublicConfigOut(
        max_upload_bytes=settings.max_upload_bytes,
        photo_cleanup_enabled=settings.photo_cleanup_enabled,
        face_privacy_available=settings.photo_cleanup_enabled and bool(settings.photo_face_privacy_model_dir),
        support_email=settings.support_email,
        hd_price_label=settings.hd_price_label,
        app_name=settings.app_name,
        brand_name=settings.brand_name,
        public_site_url=settings.public_site_url,
        public_api_url=settings.public_api_url,
        print_package_options=print_package_options,
    )
