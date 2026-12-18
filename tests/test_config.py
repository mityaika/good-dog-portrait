from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


def test_production_rejects_development_only_settings() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            app_env="production",
            secret_key="local-dev-change-me",
            mock_image_generation=True,
            final_render_inline=True,
            openai_api_key=None,
            openai_validation_enabled=True,
            email_provider="console",
            support_email="support@example.com",
            stripe_secret_key=None,
            stripe_hd_price_id=None,
            stripe_webhook_secret=None,
        )

    message = str(exc_info.value)
    assert "SECRET_KEY must be a unique production secret" in message
    assert "FINAL_RENDER_INLINE must be false in production" in message
    assert "EMAIL_PROVIDER=console cannot deliver OTP email" in message
    assert "SUPPORT_EMAIL must be a real customer support address" in message
    assert "STRIPE_SECRET_KEY is required when CHECKOUT_MODE=stripe" in message


def test_production_accepts_configured_smtp_and_stripe() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        secret_key="x" * 40,
        mock_image_generation=False,
        openai_api_key="sk-test",
        openai_validation_enabled=True,
        email_provider="smtp",
        email_from="noreply@portrait.example.com",
        support_email="support@portrait.example.com",
        smtp_host="smtp.portrait.example.com",
        checkout_mode="stripe",
        stripe_secret_key="sk_live_test",
        stripe_hd_price_id="price_live_test",
        stripe_webhook_secret="whsec_test",
    )

    assert settings.email_provider == "smtp"
    assert settings.smtp_host == "smtp.portrait.example.com"


def test_production_printful_requires_all_print_package_price_ids() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            app_env="production",
            secret_key="x" * 40,
            mock_image_generation=False,
            openai_api_key="sk-test",
            openai_validation_enabled=True,
            email_provider="smtp",
            email_from="noreply@portrait.example.com",
            support_email="support@portrait.example.com",
            smtp_host="smtp.portrait.example.com",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_live_test",
            stripe_webhook_secret="whsec_test",
            print_provider="printful",
            printful_api_key="printful-test",
            printful_webhook_secret="printful-webhook-test",
            stripe_print_price_ids="poster_12x18=price_12x18",
        )

    message = str(exc_info.value)
    assert "poster_8x12" in message
    assert "poster_16x24" in message


def test_production_printful_accepts_all_print_package_price_ids() -> None:
    settings = Settings(
        _env_file=None,
        app_env="production",
        secret_key="x" * 40,
        mock_image_generation=False,
        openai_api_key="sk-test",
        openai_validation_enabled=True,
        email_provider="smtp",
        email_from="noreply@portrait.example.com",
        support_email="support@portrait.example.com",
        smtp_host="smtp.portrait.example.com",
        checkout_mode="stripe",
        stripe_secret_key="sk_live_test",
        stripe_hd_price_id="price_live_test",
        stripe_webhook_secret="whsec_test",
        print_provider="printful",
        printful_api_key="printful-test",
        printful_webhook_secret="printful-webhook-test",
        stripe_print_price_ids=(
            "poster_8x12=price_8x12,"
            "poster_12x18=price_12x18,"
            "poster_16x24=price_16x24"
        ),
    )

    assert settings.stripe_print_price_ids.endswith("poster_16x24=price_16x24")


def test_ops_alert_recipients_prefer_specific_alert_list_then_admins() -> None:
    settings = Settings(
        _env_file=None,
        ops_alert_emails="alerts@example.com, owner@example.com",
        admin_emails="admin@example.com",
        support_email="support@portrait.example.com",
    )

    assert settings.ops_alert_recipient_list == ["alerts@example.com", "owner@example.com"]

    fallback = Settings(
        _env_file=None,
        ops_alert_emails="",
        admin_emails="admin@example.com",
        support_email="support@portrait.example.com",
    )

    assert fallback.ops_alert_recipient_list == ["admin@example.com"]


def test_production_rejects_local_vision_without_model_path() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            app_env="production",
            secret_key="x" * 40,
            mock_image_generation=False,
            openai_api_key="sk-test",
            openai_validation_enabled=True,
            local_vision_validation_enabled=True,
            local_vision_model_path="",
            email_provider="smtp",
            email_from="noreply@portrait.example.com",
            support_email="support@portrait.example.com",
            smtp_host="smtp.portrait.example.com",
            checkout_mode="stripe",
            stripe_secret_key="sk_live_test",
            stripe_hd_price_id="price_live_test",
            stripe_webhook_secret="whsec_test",
        )

    assert "LOCAL_VISION_MODEL_PATH is required" in str(exc_info.value)


def test_production_rejects_free_checkout_even_in_mvp_mode() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            app_env="production",
            secret_key="x" * 40,
            mvp_mode=True,
            mock_image_generation=False,
            openai_api_key="sk-test",
            openai_validation_enabled=True,
            email_provider="console",
            email_from="noreply@example.com",
            support_email="support@portrait.example.com",
            checkout_mode="free",
            stripe_secret_key=None,
            stripe_hd_price_id=None,
            stripe_webhook_secret=None,
        )

    assert "CHECKOUT_MODE must be stripe in production" in str(exc_info.value)
