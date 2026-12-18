from __future__ import annotations

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

PetPresentation = Literal["neutral", "female", "male"]
SupportTopic = Literal[
    "order_help",
    "upload_requirements",
    "hd_delivery",
    "gallery_access",
    "checkout_payment",
    "print_shipping",
    "privacy_deletion",
    "other",
]


class ValidationResult(BaseModel):
    allowed: bool
    dog_count: int = 0
    human_count: int = 0
    quality_score: int = Field(ge=0, le=100)
    face_visible: bool = False
    reasons: list[str] = Field(default_factory=list)


class UploadResponse(BaseModel):
    upload_id: str
    validation: ValidationResult
    normalized_asset_id: str | None = None
    face_crop_asset_id: str | None = None
    cleanup_method: Literal["none", "crop", "mask"] = "none"
    prepared_thumbnail_url: str | None = None
    faces_masked: int = 0
    face_privacy_requested: bool = False


class StyleOut(BaseModel):
    key: str
    name: str
    description: str


class PrintOptionOut(BaseModel):
    sku: str
    title: str
    size_label: str
    retail_price_label: str
    charged_price_label: str
    hd_credit_label: str


class PublicConfigOut(BaseModel):
    max_upload_bytes: int
    photo_cleanup_enabled: bool = False
    face_privacy_available: bool = False
    support_email: EmailStr
    hd_price_label: str
    app_name: str
    brand_name: str
    public_site_url: str
    public_api_url: str
    print_package_options: list[PrintOptionOut] = Field(default_factory=list)


class SupportRequestIn(BaseModel):
    email: EmailStr
    topic: SupportTopic
    message: str = Field(min_length=10, max_length=2000)
    order_id: str | None = Field(default=None, max_length=255)
    page_url: str | None = Field(default=None, max_length=2048)

    @field_validator("message")
    @classmethod
    def strip_message(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 10:
            raise ValueError("Support message must be at least 10 characters.")
        return stripped

    @field_validator("order_id", "page_url")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if not value:
            return None
        stripped = value.strip()
        return stripped or None


class SupportRequestOut(BaseModel):
    status: Literal["sent"]


class PreviewRequest(BaseModel):
    request_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9-]{16,64}$")
    upload_id: str
    style: str
    presentation: PetPresentation = "neutral"


class PreviewImageOut(BaseModel):
    id: str
    style_key: str
    slot_index: int
    image_url: str
    selected: bool
    render_status: Literal["partial", "ready"] = "ready"


class PreviewShareOut(BaseModel):
    share_id: str
    preview_image_id: str
    share_url: str
    image_url: str


class PublicPreviewShareOut(PreviewShareOut):
    title: str
    description: str


class PreviewResponse(BaseModel):
    quota: dict | None = None
    preview_set_id: str
    status: str
    presentation: PetPresentation = "neutral"
    expected_image_count: int = 3
    failed_slot_indexes: list[int] = Field(default_factory=list)
    error_message: str | None = None
    retry_after_seconds: int | None = None
    images: list[PreviewImageOut] = Field(default_factory=list)


class AuthStartRequest(BaseModel):
    email: EmailStr


class AuthStartResponse(BaseModel):
    status: str
    dev_code: str | None = None


class AuthVerifyRequest(BaseModel):
    email: EmailStr
    code: str = Field(min_length=6, max_length=6)


class AuthVerifyResponse(BaseModel):
    user_id: str
    email: EmailStr
    csrf_token: str


class CheckoutRequest(BaseModel):
    preview_image_id: str


class PrintAddressIn(BaseModel):
    line1: str = Field(min_length=1, max_length=255)
    line2: str = Field(default="", max_length=255)
    city: str = Field(min_length=1, max_length=128)
    state: str = Field(min_length=1, max_length=64)
    postal_code: str = Field(min_length=1, max_length=32)
    country: str = Field(default="US", min_length=2, max_length=2)


class PrintRecipientIn(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=160)
    phone: str = Field(default="", max_length=64)
    address: PrintAddressIn


class PrintShippingRateSelection(BaseModel):
    id: str


class PrintCheckoutRequest(BaseModel):
    order_id: str | None = None
    preview_image_id: str | None = None
    sku: str
    recipient: PrintRecipientIn | None = None
    shipping_rate: PrintShippingRateSelection | None = None
    session_id: str | None = None
    access_token: str | None = None

    @model_validator(mode="after")
    def validate_checkout_target(self) -> Self:
        if bool(self.order_id) == bool(self.preview_image_id):
            raise ValueError("Provide exactly one of order_id or preview_image_id.")
        return self


class PrintShippingRatesRequest(BaseModel):
    order_id: str | None = None
    preview_image_id: str | None = None
    sku: str
    recipient: PrintRecipientIn
    session_id: str | None = None
    access_token: str | None = None

    @model_validator(mode="after")
    def validate_rate_target(self) -> Self:
        if bool(self.order_id) == bool(self.preview_image_id):
            raise ValueError("Provide exactly one of order_id or preview_image_id.")
        return self


class PrintShippingRateOut(BaseModel):
    id: str
    name: str
    rate_cents: int
    rate_label: str
    currency: str
    min_delivery_date: str | None = None
    max_delivery_date: str | None = None
    min_delivery_days: int | None = None
    max_delivery_days: int | None = None
    delivery_label: str
    display_label: str


class PrintShippingRatesResponse(BaseModel):
    rates: list[PrintShippingRateOut]


class PrintOrderOut(BaseModel):
    id: str
    sku: str
    title: str
    size_label: str
    payment_status: str
    status: str
    retail_price_label: str
    charged_price_label: str
    shipping_price_label: str | None = None
    shipping_method_name: str | None = None
    shipping_delivery_label: str | None = None
    print_proof_url: str | None = None
    created_at: datetime
    provider_error_message: str | None = None
    tracking_url: str | None = None
    tracking_number: str | None = None


class CheckoutResponse(BaseModel):
    order_id: str
    checkout_url: str
    payment_status: str
    print_order_id: str | None = None


class FinalRenderOut(BaseModel):
    image_url: str
    format: str
    width: int
    height: int


class OrderOut(BaseModel):
    id: str
    product_type: str
    payment_status: str
    render_status: str
    checkout_url: str | None = None
    created_at: datetime
    preview_image_url: str | None = None
    final_render: FinalRenderOut | None = None
    print_options: list[PrintOptionOut] = Field(default_factory=list)
    print_orders: list[PrintOrderOut] = Field(default_factory=list)


class GalleryItem(BaseModel):
    order: OrderOut
    preview_image_url: str
    gallery_thumbnail_url: str | None = None
    gallery_image_kind: str
    style_key: str
    style_name: str
    can_complete_payment: bool = False
    can_retry_payment: bool = False
    can_resume_render: bool = False
    can_remove: bool = False
