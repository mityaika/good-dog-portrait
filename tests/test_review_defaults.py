"""Guard the review edition against inherited network and credential settings."""

from app.config import get_settings


def test_demo_isolated_from_machine_configuration(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GDP_UNIT_TESTS", raising=False)
    monkeypatch.delenv("TEST_PREVIEW_WORKER_RECOVERY", raising=False)
    (tmp_path / ".env").write_text("STRIPE_SECRET_KEY=example\nS3_ENDPOINT=https://example.invalid\n")
    for name in (
        "OPENAI_API_KEY", "SECRET_KEY", "EMAIL_API_KEY", "SMTP_PASSWORD", "PRINTFUL_API_KEY",
        "POSTGRES_URL", "REDIS_URL", "STRIPE_WEBHOOK_SECRET", "WEB_BASE_URL", "S3_ACCESS_KEY",
    ):
        monkeypatch.setenv(name, "example")
    demo = get_settings.__wrapped__()
    assert not any((
        demo.openai_api_key, demo.stripe_secret_key, demo.printful_api_key, demo.smtp_password,
        demo.email_api_key, demo.stripe_webhook_secret, demo.s3_endpoint, demo.s3_access_key,
    ))
    assert demo.web_base_url == "http://127.0.0.1:4210"
    assert demo.postgres_url.startswith("sqlite") and demo.redis_url == "memory://"
    assert demo.mock_image_generation and demo.run_jobs_inline and demo.final_render_inline
    assert demo.checkout_mode == "dev_stripe" and demo.print_provider == "disabled"
    assert demo.email_provider == "console"
    assert demo.secret_key != "example" and demo.secret_key != get_settings.__wrapped__().secret_key
