from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.ids import new_id


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    uploads: Mapped[list[Upload]] = relationship(back_populates="user")
    orders: Mapped[list[Order]] = relationship(back_populates="user")


class EmailOTP(Base):
    __tablename__ = "email_otps"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("otp"))
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("upl"))
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    browser_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    source_path: Mapped[str] = mapped_column(String(512), nullable=False)
    normalized_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    face_crop_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    validation_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    retention_delete_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User | None] = relationship(back_populates="uploads")
    preview_sets: Mapped[list[PreviewSet]] = relationship(back_populates="upload")
    orders: Mapped[list[Order]] = relationship(back_populates="upload")


class PreviewSet(Base):
    __tablename__ = "preview_sets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("ps"))
    upload_id: Mapped[str] = mapped_column(ForeignKey("uploads.id"), nullable=False)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    selected_style: Mapped[str] = mapped_column(String(64), nullable=False)
    presentation: Mapped[str] = mapped_column(String(16), nullable=False, default="neutral", server_default="neutral")
    status: Mapped[str] = mapped_column(String(32), default="queued")
    rendered_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    reroll_count: Mapped[int] = mapped_column(Integer, default=0)
    remaining_slots_dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_slot_indexes: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    upload: Mapped[Upload] = relationship(back_populates="preview_sets")
    images: Mapped[list[PreviewImage]] = relationship(back_populates="preview_set")


class PreviewImage(Base):
    __tablename__ = "preview_images"
    __table_args__ = (UniqueConstraint("preview_set_id", "slot_index", name="uq_preview_images_set_slot"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("pi"))
    preview_set_id: Mapped[str] = mapped_column(ForeignKey("preview_sets.id"), nullable=False)
    style_key: Mapped[str] = mapped_column(String(64), nullable=False)
    slot_index: Mapped[int] = mapped_column(Integer, nullable=False)
    image_path: Mapped[str] = mapped_column(String(512), nullable=False)
    watermarked_path: Mapped[str] = mapped_column(String(512), nullable=False)
    render_status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready", server_default="ready")
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    preview_set: Mapped[PreviewSet] = relationship(back_populates="images")
    orders: Mapped[list[Order]] = relationship(back_populates="preview_image")
    shares: Mapped[list[PreviewShare]] = relationship(back_populates="preview_image")


class PreviewShare(Base):
    __tablename__ = "preview_shares"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("shr"))
    preview_image_id: Mapped[str] = mapped_column(ForeignKey("preview_images.id"), nullable=False, unique=True)
    slug: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    preview_image: Mapped[PreviewImage] = relationship(back_populates="shares")


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("ord"))
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    upload_id: Mapped[str] = mapped_column(ForeignKey("uploads.id"), nullable=False)
    preview_image_id: Mapped[str] = mapped_column(ForeignKey("preview_images.id"), nullable=False)
    product_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payment_status: Mapped[str] = mapped_column(String(32), default="pending")
    render_status: Mapped[str] = mapped_column(String(32), default="not_started")
    stripe_session_id: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    customer_email: Mapped[str | None] = mapped_column(String(320), index=True, nullable=True)
    checkout_return_token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    checkout_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    speculative_render_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped[User | None] = relationship(back_populates="orders")
    upload: Mapped[Upload] = relationship(back_populates="orders")
    preview_image: Mapped[PreviewImage] = relationship(back_populates="orders")
    final_render: Mapped[FinalRender | None] = relationship(back_populates="order", uselist=False)
    print_orders: Mapped[list[PrintOrder]] = relationship(back_populates="order")


class FinalRender(Base):
    __tablename__ = "final_renders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("fr"))
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), unique=True, nullable=False)
    image_path: Mapped[str] = mapped_column(String(512), nullable=False)
    format: Mapped[str] = mapped_column(String(16), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    delivery_email_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    order: Mapped[Order] = relationship(back_populates="final_render")


class PrintOrder(Base):
    __tablename__ = "print_orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("po"))
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sku: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_variant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_store_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    stripe_session_id: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)
    payment_status: Mapped[str] = mapped_column(String(32), default="pending")
    status: Mapped[str] = mapped_column(String(32), default="checkout_pending")
    retail_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    hd_credit_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    charged_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    shipping_country: Mapped[str | None] = mapped_column(String(8), nullable=True)
    shipping_method: Mapped[str | None] = mapped_column(String(64), nullable=True)
    shipping_method_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    shipping_rate_cents: Mapped[int] = mapped_column(Integer, default=0)
    shipping_rate_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    shipping_eta_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    shipping_rate_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    recipient_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    print_asset_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    provider_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    tracking_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    checkout_return_token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    checkout_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    shipping_address_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    order: Mapped[Order] = relationship(back_populates="print_orders")


class WebhookEvent(Base):
    __tablename__ = "webhooks"
    __table_args__ = (UniqueConstraint("provider", "event_id", name="uq_webhooks_provider_event_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("wh"))
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="received", server_default="received")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    claim_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PreviewQuota(Base):
    __tablename__ = "preview_quotas"
    # All keys are server-generated namespaces; IPs are HMACs, never raw addresses.
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class PreviewReservation(Base):
    __tablename__ = "preview_reservations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("qr"))
    request_key: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    preview_set_id: Mapped[str | None] = mapped_column(ForeignKey("preview_sets.id"), nullable=True, unique=True)
    upload_id: Mapped[str] = mapped_column(ForeignKey("uploads.id"), nullable=False, index=True)
    browser_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    day: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    counter_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="reserved")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: new_id("aud"))
    event_name: Mapped[str] = mapped_column(String(128), nullable=False)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
