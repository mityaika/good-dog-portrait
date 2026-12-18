from __future__ import annotations

from app.services.email import EmailService


def test_weekly_report_sends_multipart_to_one_recipient(monkeypatch):
    monkeypatch.setattr("app.services.email.settings.email_provider", "smtp")
    monkeypatch.setattr("app.services.email.settings.email_from", "reports@example.com")
    sent = []
    service = EmailService()
    monkeypatch.setattr(service, "_send_smtp_message", sent.append)
    service.send_weekly_report(email="owner@example.com", subject="Weekly report", plain="Report text",
                               html="<p>Report text</p>", message_id="2026-10-15-test")
    assert len(sent) == 1
    assert sent[0]["To"] == "owner@example.com"
    assert sent[0]["Message-ID"] == "<weekly-2026-10-15-test@example.com>"
    assert _part_text(sent[0], "text/plain").strip() == "Report text"
    assert _part_text(sent[0], "text/html").strip() == "<p>Report text</p>"


def _part_text(message, content_type: str) -> str:
    for part in message.walk():
        if part.get_content_type() == content_type:
            return part.get_content()
    raise AssertionError(f"Missing {content_type} part")


def test_otp_email_uses_branded_sender_and_subject(monkeypatch) -> None:
    monkeypatch.setattr("app.services.email.settings.email_from", "auth@portrait.example.com")
    monkeypatch.setattr("app.services.email.settings.support_email", "support@portrait.example.com")

    message = EmailService()._otp_message(email="person@example.com", code="241863")

    assert message["From"] == "Good Dog Portrait <auth@portrait.example.com>"
    assert message["Reply-To"] == "support@portrait.example.com"
    assert message["Subject"] == "Your Good Dog Portrait gallery sign-in code"
    assert message["To"] == "person@example.com"


def test_otp_email_contains_visible_code_in_text_and_html(monkeypatch) -> None:
    monkeypatch.setattr("app.services.email.settings.email_from", "auth@portrait.example.com")
    monkeypatch.setattr("app.services.email.settings.otp_ttl_seconds", 600)

    message = EmailService()._otp_message(email="person@example.com", code="241863")
    text = _part_text(message, "text/plain")
    html = _part_text(message, "text/html")

    assert "CODE: 241863" in text
    assert "open My Gallery" in text
    assert "purchased with this email at checkout" in text
    assert "This code expires in 10 minutes." in text
    assert "Verification code" in html
    assert "241863" in html
    assert "Your gallery sign-in code" in html
    assert "open My Gallery" in html
    assert "purchased with this email at checkout" in html
    assert "continue creating your dog portrait" not in html
    assert "continue creating your dog portrait" not in text
    assert "font-size:38px" in html
    assert "Good Dog Portrait" in html


def test_final_ready_email_contains_download_and_reply_guidance(monkeypatch) -> None:
    monkeypatch.setattr("app.services.email.settings.email_from", "auth@portrait.example.com")
    monkeypatch.setattr("app.services.email.settings.support_email", "support@portrait.example.com")

    message = EmailService()._final_ready_message(
        email="person@example.com",
        order_url="https://portrait.example.com/order-success/ord_123",
        download_url="https://portrait.example.com/api/files/finals/ord_123/image.jpg?signature=abc",
    )
    text = _part_text(message, "text/plain")
    html = _part_text(message, "text/html")

    assert message["Subject"] == "Your HD dog portrait is ready"
    assert message["Reply-To"] == "support@portrait.example.com"
    assert "https://portrait.example.com/order-success/ord_123" in text
    assert "https://portrait.example.com/api/files/finals/ord_123/image.jpg?signature=abc" in text
    assert "not refundable once production begins, except where required by law" in text
    assert "corrected remake or other required remedy" in text
    assert "money back" not in text.lower()
    assert "guarantee" not in text.lower()
    assert "support@portrait.example.com" not in text
    assert "Download HD portrait" in html
    assert "not refundable once production" in html
    assert "begins, except where required by law" in html
    assert "corrected remake or other required remedy" in html
    assert "money back" not in html.lower()
    assert "guarantee" not in html.lower()
    assert "support@portrait.example.com" not in html


def test_support_request_email_uses_customer_reply_to_and_context(monkeypatch) -> None:
    monkeypatch.setattr("app.services.email.settings.email_from", "help@portrait.example.com")
    monkeypatch.setattr("app.services.email.settings.support_email", "support@portrait.example.com")

    message = EmailService()._support_request_message(
        email="person@example.com",
        topic="checkout_payment",
        message="Stripe says my payment finished but the portrait is still pending.",
        order_id="ord_456",
        page_url="https://portrait.example.com/order-success/ord_456",
    )
    text = _part_text(message, "text/plain")
    html = _part_text(message, "text/html")

    assert message["From"] == "Good Dog Portrait <help@portrait.example.com>"
    assert message["To"] == "support@portrait.example.com"
    assert message["Reply-To"] == "person@example.com"
    assert message["Subject"] == "Support request: Checkout or payment"
    assert "Customer email: person@example.com" in text
    assert "Topic: Checkout or payment" in text
    assert "Order/context: ord_456" in text
    assert "Stripe says my payment finished" in text
    assert "https://portrait.example.com/order-success/ord_456" in html


def test_ops_alert_email_contains_provider_context(monkeypatch) -> None:
    monkeypatch.setattr("app.services.email.settings.email_from", "alerts@portrait.example.com")
    monkeypatch.setattr("app.services.email.settings.support_email", "support@portrait.example.com")

    message = EmailService()._ops_alert_message(
        recipients=["ops@portrait.example.com"],
        subject="[Good Dog Portrait] Image generation failed: billing_hard_limit_reached",
        heading="Image generation failure",
        message="OpenAI image generation failed for a customer-facing render.",
        details={
            "entity_id": "ps_123",
            "provider_error_code": "billing_hard_limit_reached",
            "provider_error_message": "Billing hard limit has been reached.",
            "stage": "preview",
        },
    )
    text = _part_text(message, "text/plain")
    html = _part_text(message, "text/html")

    assert message["To"] == "ops@portrait.example.com"
    assert message["Reply-To"] == "support@portrait.example.com"
    assert message["Subject"] == "[Good Dog Portrait] Image generation failed: billing_hard_limit_reached"
    assert "Image generation failure" in text
    assert "provider_error_code: billing_hard_limit_reached" in text
    assert "Billing hard limit has been reached." in text
    assert "billing_hard_limit_reached" in html


def test_sale_notification_email_contains_sale_details(monkeypatch) -> None:
    monkeypatch.setattr("app.services.email.settings.email_from", "alerts@portrait.example.com")
    monkeypatch.setattr("app.services.email.settings.support_email", "support@portrait.example.com")

    message = EmailService()._sale_notification_message(
        recipients=["owner@portrait.example.com"],
        subject="[Good Dog Portrait] New sale: HD digital - $9.99",
        heading="New sale",
        message="A checkout was successfully completed.",
        details={
            "amount_label": "$9.99",
            "customer_email": "buyer@example.com",
            "order_id": "ord_123",
            "product_type": "digital_hd",
            "stripe_session_id": "cs_test_123",
            "style_key": "renaissance_noble",
        },
    )
    text = _part_text(message, "text/plain")
    html = _part_text(message, "text/html")

    assert message["To"] == "owner@portrait.example.com"
    assert message["Reply-To"] == "support@portrait.example.com"
    assert message["Subject"] == "[Good Dog Portrait] New sale: HD digital - $9.99"
    assert "New sale" in text
    assert "A checkout was successfully completed." in text
    assert "amount_label: $9.99" in text
    assert "customer_email: buyer@example.com" in text
    assert "product_type: digital_hd" in text
    assert "access_token" not in text
    assert "source_path" not in text
    assert "New sale" in html
    assert "buyer@example.com" in html
