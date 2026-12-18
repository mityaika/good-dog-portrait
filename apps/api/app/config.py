from __future__ import annotations

import os
import secrets
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Only explicit values and defaults are accepted in the review edition."""

    model_config = SettingsConfigDict(extra="ignore")

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings,
    ):
        return (init_settings,)

    app_env: str = "development"
    log_level: str = "INFO"
    public_hostname: str | None = None
    public_site_url: str = "http://localhost:4210"
    public_api_url: str = "http://localhost:8010/api"
    app_name: str = "Good Dog Portrait"
    brand_name: str = "Good Dog Portrait"
    api_base_url: str = "http://localhost:8010"
    web_base_url: str = "http://localhost:4210"
    secret_key: str = Field(default_factory=lambda: secrets.token_urlsafe(32))
    session_cookie_name: str = "dps_session"
    csrf_cookie_name: str = "dps_csrf"
    admin_emails: str = ""
    ops_alert_emails: str = ""
    ops_alert_cooldown_seconds: int = 15 * 60
    mvp_mode: bool = False

    postgres_url: str = Field(
        "sqlite+pysqlite:///./dog_portrait_studio.db",
        validation_alias="POSTGRES_URL",
    )
    redis_url: str = "redis://localhost:6380/0"

    s3_endpoint: str | None = None
    s3_bucket: str = "review-example"
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_region: str = "us-east-1"
    local_storage_root: str = "./storage"

    openai_api_key: str | None = None
    openai_image_model: str = "gpt-image-2"
    openai_preview_image_model: str = "gpt-image-2.6-flare"
    openai_final_image_model: str = "gpt-image-2.6-sunburst"
    openai_image_rollback_model: str = "gpt-image-1"
    openai_vision_model: str = "gpt-4.1-mini"
    openai_artwork_vision_model: str = "gpt-6-luna"
    openai_artwork_parallel_fast: bool = True
    openai_validation_enabled: bool = False
    local_vision_validation_enabled: bool = False
    local_vision_model_path: str = ""
    photo_cleanup_enabled: bool = False
    photo_cleanup_model_path: str = ""
    photo_face_privacy_model_dir: str = ""
    photo_cleanup_timeout_seconds: float = Field(default=50, gt=0, le=50)
    photo_cleanup_max_pixels: int = Field(default=50_000_000, ge=262144, le=50_000_000)
    photo_cleanup_max_reference_bytes: int = Field(default=45_000_000, ge=1024, le=45_000_000)
    photo_validation_cache_ttl_seconds: int = Field(default=0, ge=0, le=3600)
    photo_reference_png_compression_level: int = Field(default=6, ge=0, le=9)
    mock_image_generation: bool = False
    run_jobs_inline: bool = False
    final_render_inline: bool = False
    speculative_final_render_enabled: bool = False
    speculative_final_ttl_seconds: int = 30 * 60
    enable_streaming_previews: bool = True
    openai_preview_quality: Literal["low", "medium", "high", "auto"] = "low"
    openai_preview_partial_images: int = 2
    openai_preview_max_in_flight: int = 2
    openai_preview_first_image_mode: bool = True
    enable_diffusion_sidecar: bool = False

    email_provider: str = "console"
    email_from: str = "noreply@example.com"
    support_email: str = "support@example.com"
    email_api_key: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_use_tls: bool = True
    otp_ttl_seconds: int = 600

    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_hd_price_id: str | None = None
    stripe_print_product_ids: str = ""
    stripe_print_price_ids: str = ""
    checkout_mode: str = "stripe"
    hd_price_label: str = "$9.99"
    hd_download_link_ttl_seconds: int = 7 * 24 * 60 * 60

    print_provider: str = "disabled"
    printful_api_key: str | None = None
    printful_store_id: str | None = None
    printful_webhook_secret: str | None = None
    printful_confirm_orders: bool = False

    max_upload_bytes: int = 12 * 1024 * 1024
    min_image_side_px: int = 512
    preview_image_count: int = 3
    preview_free_rerolls: int = 1
    preview_anonymous_upload_limit: int = 2
    preview_anonymous_daily_limit: int = 6
    preview_account_daily_limit: int = 10
    preview_network_daily_limit: int = 100
    preview_network_minute_limit: int = 10
    quota_trusted_proxy_cidrs: str = ""

    def image_model_for(self, stage: Literal["preview", "final"]) -> str:
        model = self.openai_preview_image_model if stage == "preview" else self.openai_final_image_model
        return model.strip() or self.openai_image_model

    @property
    def admin_email_set(self) -> set[str]:
        return {email.strip().lower() for email in self.admin_emails.split(",") if email.strip()}

    @property
    def ops_alert_recipient_list(self) -> list[str]:
        raw_recipients = self.ops_alert_emails or self.admin_emails
        recipients = [email.strip().lower() for email in raw_recipients.split(",") if email.strip()]
        if recipients:
            return recipients
        if self.support_email and self.support_email != "support@example.com":
            return [self.support_email.strip().lower()]
        return []

    @model_validator(mode="after")
    def validate_production_settings(self) -> Self:
        if self.photo_cleanup_enabled:
            if not self.openai_validation_enabled or not self.openai_api_key:
                raise ValueError("PHOTO_CLEANUP_ENABLED requires OPENAI_VALIDATION_ENABLED and OPENAI_API_KEY")
        if self.app_env != "production":
            return self

        errors: list[str] = []
        weak_secret_values = {"", "REPLACE_ME", "change-me-in-production", "local-dev-change-me"}
        if self.secret_key in weak_secret_values or len(self.secret_key) < 32:
            errors.append("SECRET_KEY must be a unique production secret with at least 32 characters")

        if self.mock_image_generation:
            errors.append("MOCK_IMAGE_GENERATION must be false in production")
        if self.final_render_inline:
            errors.append("FINAL_RENDER_INLINE must be false in production")
        if (self.openai_validation_enabled or not self.mock_image_generation) and not self.openai_api_key:
            errors.append("OPENAI_API_KEY is required when production validation or generation is enabled")
        if self.local_vision_validation_enabled and not self.local_vision_model_path:
            errors.append("LOCAL_VISION_MODEL_PATH is required when LOCAL_VISION_VALIDATION_ENABLED=true")

        if self.email_provider == "console":
            if not self.mvp_mode:
                errors.append("EMAIL_PROVIDER=console cannot deliver OTP email in production unless MVP_MODE=true")
        elif self.email_provider == "smtp":
            if not self.smtp_host:
                errors.append("SMTP_HOST is required when EMAIL_PROVIDER=smtp")
            if not self.email_from or self.email_from == "noreply@example.com":
                errors.append("EMAIL_FROM must be a real sender address in production")
        else:
            errors.append(f"EMAIL_PROVIDER={self.email_provider!r} is not implemented")
        if not self.support_email or self.support_email == "support@example.com":
            errors.append("SUPPORT_EMAIL must be a real customer support address in production")

        if self.checkout_mode != "stripe":
            errors.append("CHECKOUT_MODE must be stripe in production")
        else:
            if not self.stripe_secret_key:
                errors.append("STRIPE_SECRET_KEY is required when CHECKOUT_MODE=stripe")
            if not self.stripe_hd_price_id:
                errors.append("STRIPE_HD_PRICE_ID is required when CHECKOUT_MODE=stripe")
            if not self.stripe_webhook_secret:
                errors.append("STRIPE_WEBHOOK_SECRET is required when CHECKOUT_MODE=stripe")

        if self.print_provider == "printful":
            if not self.printful_api_key:
                errors.append("PRINTFUL_API_KEY is required when PRINT_PROVIDER=printful")
            if not self.printful_webhook_secret:
                errors.append("PRINTFUL_WEBHOOK_SECRET is required when PRINT_PROVIDER=printful")
            if self.checkout_mode == "stripe":
                from app.services.stripe_catalog import parse_stripe_id_map

                try:
                    price_ids = parse_stripe_id_map(
                        self.stripe_print_price_ids,
                        setting_name="STRIPE_PRINT_PRICE_IDS",
                    )
                except ValueError as exc:
                    errors.append(str(exc))
                else:
                    missing_price_ids = [
                        sku
                        for sku in ("poster_8x12", "poster_12x18", "poster_16x24")
                        if not price_ids.get(sku)
                    ]
                    if missing_price_ids:
                        errors.append(
                            "STRIPE_PRINT_PRICE_IDS must configure " + ", ".join(missing_price_ids)
                        )
        elif self.print_provider not in {"disabled", "fake_printful"}:
            errors.append(f"PRINT_PROVIDER={self.print_provider!r} is not implemented")

        if errors:
            raise ValueError("Production configuration is invalid: " + "; ".join(errors))
        return self


@lru_cache
def get_settings() -> Settings:
    # The worker harness runs only on an isolated Compose network. The image
    # provider is patched by the worker fixture before any tasks are consumed.
    if os.environ.get("TEST_PREVIEW_WORKER_RECOVERY") == "1":
        return Settings(
            app_env="test",
            POSTGRES_URL="postgresql+psycopg://recovery:local-test-only@recovery-postgres/recovery",
            redis_url="redis://recovery-redis:6379/0",
            local_storage_root="/srv/recovery-storage",
        )
    if os.environ.get("GDP_UNIT_TESTS") == "1":
        return Settings(
            app_env="test", POSTGRES_URL="sqlite+pysqlite:///:memory:",
            mock_image_generation=True, local_storage_root="./storage",
        )

    origin = "http://127.0.0.1:4210"
    return Settings(
        web_base_url=origin,
        public_site_url=origin,
        public_api_url=f"{origin}/api",
        api_base_url="http://127.0.0.1:8010",
        local_storage_root="./storage",
        redis_url="memory://",
        mock_image_generation=True,
        run_jobs_inline=True,
        final_render_inline=True,
        checkout_mode="dev_stripe",
        print_provider="disabled",
    )


settings = get_settings()
