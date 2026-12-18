from __future__ import annotations

import logging
import smtplib
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import parseaddr
from html import escape

from app.config import settings

logger = logging.getLogger("dog_portrait.email")


class EmailService:
    def send_weekly_report(
        self, *, email: str, subject: str, plain: str, html: str, message_id: str,
    ) -> None:
        if settings.email_provider != "smtp":
            raise RuntimeError("Weekly reports require SMTP delivery")
        message = EmailMessage()
        message["From"] = self._sender_address()
        message["To"] = email
        message["Subject"] = subject
        message["Message-ID"] = f"<weekly-{message_id}@{self._sender_address().domain}>"
        message.set_content(plain)
        message.add_alternative(html, subtype="html")
        self._send_smtp_message(message)

    SUPPORT_TOPIC_LABELS = {
        "order_help": "Order help",
        "upload_requirements": "Upload requirements",
        "hd_delivery": "HD delivery",
        "gallery_access": "Gallery access",
        "checkout_payment": "Checkout or payment",
        "print_shipping": "Prints or shipping",
        "privacy_deletion": "Privacy or deletion",
        "other": "Other",
    }

    def send_otp(self, *, email: str, code: str) -> None:
        if settings.email_provider == "console":
            if settings.app_env == "production" and not settings.mvp_mode:
                raise RuntimeError("Console email provider is disabled in production.")
            logger.info("OTP for %s is %s", email, code)
            return
        if settings.email_provider == "smtp":
            self._send_smtp_otp(email=email, code=code)
            return
        raise RuntimeError(f"Unsupported email provider: {settings.email_provider}")

    def send_final_ready(self, *, email: str, order_url: str, download_url: str) -> None:
        if settings.email_provider == "console":
            if settings.app_env == "production" and not settings.mvp_mode:
                raise RuntimeError("Console email provider is disabled in production.")
            logger.info("Final portrait ready (console delivery)")
            return
        if settings.email_provider == "smtp":
            self._send_smtp_message(
                self._final_ready_message(email=email, order_url=order_url, download_url=download_url)
            )
            return
        raise RuntimeError(f"Unsupported email provider: {settings.email_provider}")

    def send_print_status(
        self,
        *,
        email: str,
        subject: str,
        heading: str,
        message: str,
        order_url: str,
        tracking_url: str | None = None,
    ) -> None:
        if settings.email_provider == "console":
            if settings.app_env == "production" and not settings.mvp_mode:
                raise RuntimeError("Console email provider is disabled in production.")
            logger.info("Print status email for %s: %s", email, subject)
            return
        if settings.email_provider == "smtp":
            self._send_smtp_message(
                self._print_status_message(
                    email=email,
                    subject=subject,
                    heading=heading,
                    message=message,
                    order_url=order_url,
                    tracking_url=tracking_url,
                )
            )
            return
        raise RuntimeError(f"Unsupported email provider: {settings.email_provider}")

    def send_support_request(
        self,
        *,
        email: str,
        topic: str,
        message: str,
        order_id: str | None = None,
        page_url: str | None = None,
    ) -> None:
        if settings.email_provider == "console":
            if settings.app_env == "production" and not settings.mvp_mode:
                raise RuntimeError("Console email provider is disabled in production.")
            logger.info("Support request from %s: %s", email, self._support_topic_label(topic))
            return
        if settings.email_provider == "smtp":
            self._send_smtp_message(
                self._support_request_message(
                    email=email,
                    topic=topic,
                    message=message,
                    order_id=order_id,
                    page_url=page_url,
                )
            )
            return
        raise RuntimeError(f"Unsupported email provider: {settings.email_provider}")

    def send_ops_alert(
        self,
        *,
        recipients: list[str],
        subject: str,
        heading: str,
        message: str,
        details: dict[str, object],
    ) -> None:
        if not recipients:
            raise RuntimeError("At least one ops alert recipient is required.")
        if settings.email_provider == "console":
            if settings.app_env == "production" and not settings.mvp_mode:
                raise RuntimeError("Console email provider is disabled in production.")
            logger.warning("Ops alert for %s: %s", ", ".join(recipients), subject)
            return
        if settings.email_provider == "smtp":
            self._send_smtp_message(
                self._ops_alert_message(
                    recipients=recipients,
                    subject=subject,
                    heading=heading,
                    message=message,
                    details=details,
                )
            )
            return
        raise RuntimeError(f"Unsupported email provider: {settings.email_provider}")

    def send_sale_notification(
        self,
        *,
        recipients: list[str],
        subject: str,
        heading: str,
        message: str,
        details: dict[str, object],
    ) -> None:
        if not recipients:
            raise RuntimeError("At least one sale notification recipient is required.")
        if settings.email_provider == "console":
            if settings.app_env == "production" and not settings.mvp_mode:
                raise RuntimeError("Console email provider is disabled in production.")
            logger.info("Sale notification for %s: %s", ", ".join(recipients), subject)
            return
        if settings.email_provider == "smtp":
            self._send_smtp_message(
                self._sale_notification_message(
                    recipients=recipients,
                    subject=subject,
                    heading=heading,
                    message=message,
                    details=details,
                )
            )
            return
        raise RuntimeError(f"Unsupported email provider: {settings.email_provider}")

    def _send_smtp_otp(self, *, email: str, code: str) -> None:
        if not settings.smtp_host:
            raise RuntimeError("SMTP_HOST is required for SMTP email delivery.")
        message = self._otp_message(email=email, code=code)
        self._send_smtp_message(message)

    def _send_smtp_message(self, message: EmailMessage) -> None:
        if not settings.smtp_host:
            raise RuntimeError("SMTP_HOST is required for SMTP email delivery.")
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
            if settings.smtp_use_tls:
                smtp.starttls()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password or "")
            smtp.send_message(message)

    def _otp_message(self, *, email: str, code: str) -> EmailMessage:
        expires_minutes = max(1, settings.otp_ttl_seconds // 60)
        message = EmailMessage()
        message["From"] = self._sender_address()
        message["To"] = email
        message["Subject"] = f"Your {settings.app_name} gallery sign-in code"
        message["Reply-To"] = settings.support_email
        message.set_content(self._plain_otp_body(code=code, expires_minutes=expires_minutes))
        message.add_alternative(self._html_otp_body(code=code, expires_minutes=expires_minutes), subtype="html")
        return message

    def _final_ready_message(self, *, email: str, order_url: str, download_url: str) -> EmailMessage:
        message = EmailMessage()
        message["From"] = self._sender_address()
        message["To"] = email
        message["Subject"] = "Your HD dog portrait is ready"
        message["Reply-To"] = settings.support_email
        message.set_content(self._plain_final_ready_body(order_url=order_url, download_url=download_url))
        message.add_alternative(
            self._html_final_ready_body(order_url=order_url, download_url=download_url),
            subtype="html",
        )
        return message

    def _print_status_message(
        self,
        *,
        email: str,
        subject: str,
        heading: str,
        message: str,
        order_url: str,
        tracking_url: str | None,
    ) -> EmailMessage:
        email_message = EmailMessage()
        email_message["From"] = self._sender_address()
        email_message["To"] = email
        email_message["Subject"] = subject
        email_message["Reply-To"] = settings.support_email
        email_message.set_content(
            self._plain_print_status_body(message=message, order_url=order_url, tracking_url=tracking_url)
        )
        email_message.add_alternative(
            self._html_print_status_body(
                heading=heading,
                message=message,
                order_url=order_url,
                tracking_url=tracking_url,
            ),
            subtype="html",
        )
        return email_message

    def _ops_alert_message(
        self,
        *,
        recipients: list[str],
        subject: str,
        heading: str,
        message: str,
        details: dict[str, object],
    ) -> EmailMessage:
        email_message = EmailMessage()
        email_message["From"] = self._sender_address()
        email_message["To"] = ", ".join(recipients)
        email_message["Subject"] = subject
        email_message["Reply-To"] = settings.support_email
        email_message.set_content(
            self._plain_ops_alert_body(
                heading=heading,
                message=message,
                details=details,
            )
        )
        email_message.add_alternative(
            self._html_ops_alert_body(
                heading=heading,
                message=message,
                details=details,
            ),
            subtype="html",
        )
        return email_message

    def _sale_notification_message(
        self,
        *,
        recipients: list[str],
        subject: str,
        heading: str,
        message: str,
        details: dict[str, object],
    ) -> EmailMessage:
        return self._ops_alert_message(
            recipients=recipients,
            subject=subject,
            heading=heading,
            message=message,
            details=details,
        )

    def _support_request_message(
        self,
        *,
        email: str,
        topic: str,
        message: str,
        order_id: str | None,
        page_url: str | None,
    ) -> EmailMessage:
        topic_label = self._support_topic_label(topic)
        email_message = EmailMessage()
        email_message["From"] = self._sender_address()
        email_message["To"] = settings.support_email
        email_message["Subject"] = f"Support request: {topic_label}"
        email_message["Reply-To"] = email
        email_message.set_content(
            self._plain_support_request_body(
                email=email,
                topic_label=topic_label,
                message=message,
                order_id=order_id,
                page_url=page_url,
            )
        )
        email_message.add_alternative(
            self._html_support_request_body(
                email=email,
                topic_label=topic_label,
                message=message,
                order_id=order_id,
                page_url=page_url,
            ),
            subtype="html",
        )
        return email_message

    def _sender_address(self) -> Address:
        configured_name, configured_address = parseaddr(settings.email_from)
        address = configured_address or settings.email_from
        local_part, _, domain = address.partition("@")
        return Address(display_name=configured_name or settings.brand_name, username=local_part, domain=domain)

    def _support_topic_label(self, topic: str) -> str:
        return self.SUPPORT_TOPIC_LABELS.get(topic, "Other")

    def _plain_otp_body(self, *, code: str, expires_minutes: int) -> str:
        return "\n".join(
            [
                settings.brand_name,
                "My Gallery sign-in",
                "",
                "Use this code to open My Gallery and access dog portraits purchased with this email at checkout:",
                "",
                f"CODE: {code}",
                "",
                f"This code expires in {expires_minutes} minutes.",
                "If you did not request this code, you can ignore this email.",
            ]
        )

    def _plain_final_ready_body(self, *, order_url: str, download_url: str) -> str:
        return "\n".join(
            [
                settings.brand_name,
                "Your HD portrait is ready.",
                "",
                "Download your portrait:",
                download_url,
                "",
                "You can also open your order page:",
                order_url,
                "",
                (
                    "Need help with your portrait? Each portrait is custom-made and is not refundable once "
                    "production begins, except where required by law. If there is a clear issue with your "
                    "portrait or print order, reply to this email and we will review it for a corrected remake "
                    "or other required remedy."
                ),
            ]
        )

    def _plain_print_status_body(self, *, message: str, order_url: str, tracking_url: str | None) -> str:
        lines = [
            settings.brand_name,
            message,
            "",
            "Open your order:",
            order_url,
        ]
        if tracking_url:
            lines.extend(["", "Track shipment:", tracking_url])
        lines.extend(
            [
                "",
                "Questions or delivery issues? Reply to this email.",
            ]
        )
        return "\n".join(lines)

    def _plain_support_request_body(
        self,
        *,
        email: str,
        topic_label: str,
        message: str,
        order_id: str | None,
        page_url: str | None,
    ) -> str:
        lines = [
            settings.brand_name,
            "Support request",
            "",
            f"Customer email: {email}",
            f"Topic: {topic_label}",
        ]
        if order_id:
            lines.append(f"Order/context: {order_id}")
        if page_url:
            lines.append(f"Page: {page_url}")
        lines.extend(["", "Message:", message])
        return "\n".join(lines)

    def _plain_ops_alert_body(
        self,
        *,
        heading: str,
        message: str,
        details: dict[str, object],
    ) -> str:
        lines = [
            settings.brand_name,
            heading,
            "",
            message,
            "",
            "Details:",
        ]
        for key, value in sorted(details.items()):
            lines.append(f"{key}: {value}")
        return "\n".join(lines)

    def _html_ops_alert_body(
        self,
        *,
        heading: str,
        message: str,
        details: dict[str, object],
    ) -> str:
        safe_heading = escape(heading)
        safe_message = escape(message)
        detail_rows = "\n".join(
            f"""<tr>
                  <td style="padding:7px 10px; color:#b9aea0; border-top:1px solid #332a25;">{escape(str(key))}</td>
                  <td style="padding:7px 10px; color:#f8f1e6; border-top:1px solid #332a25;">{escape(str(value))}</td>
                </tr>"""
            for key, value in sorted(details.items())
        )
        page_style = (
            "margin:0; padding:0; background:#0b0909; color:#f8f1e6; "
            "font-family:Inter,Segoe UI,Arial,sans-serif;"
        )
        wrapper_style = "background:#0b0909; padding:28px 12px;"
        card_style = (
            "max-width:640px; background:#171311; border:1px solid #6f5845; "
            "border-radius:14px; overflow:hidden;"
        )
        brand_style = (
            "font-size:13px; letter-spacing:.12em; text-transform:uppercase; "
            "color:#d6a35a; font-weight:700;"
        )
        return f"""\
<!doctype html>
<html>
  <body style="{page_style}">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{wrapper_style}">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{card_style}">
            <tr>
              <td style="padding:28px 30px 18px; background:#201815;">
                <div style="{brand_style}">
                  {escape(settings.brand_name)}
                </div>
                <h1 style="margin:10px 0 0; color:#f8f1e6; font-size:26px; line-height:1.2; font-weight:750;">
                  {safe_heading}
                </h1>
              </td>
            </tr>
            <tr>
              <td style="padding:28px 30px;">
                <p style="margin:0 0 20px; color:#d7cabc; font-size:16px; line-height:1.55;">
                  {safe_message}
                </p>
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                  {detail_rows}
                </table>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""

    def _html_support_request_body(
        self,
        *,
        email: str,
        topic_label: str,
        message: str,
        order_id: str | None,
        page_url: str | None,
    ) -> str:
        safe_email = escape(email)
        safe_topic = escape(topic_label)
        safe_message = escape(message).replace("\n", "<br>")
        context_rows = ""
        if order_id:
            context_rows += f"""
                <p style="margin:0 0 10px; color:#d7cabc; font-size:14px; line-height:1.5;">
                  <strong style="color:#f8f1e6;">Order/context:</strong> {escape(order_id)}
                </p>"""
        if page_url:
            safe_page_url = escape(page_url, quote=True)
            context_rows += f"""
                <p style="margin:0 0 10px; color:#d7cabc; font-size:14px; line-height:1.5;">
                  <strong style="color:#f8f1e6;">Page:</strong>
                  <a href="{safe_page_url}" style="color:#f1d28c;">{safe_page_url}</a>
                </p>"""
        page_style = (
            "margin:0; padding:0; background:#0b0909; color:#f8f1e6; "
            "font-family:Inter,Segoe UI,Arial,sans-serif;"
        )
        wrapper_style = "background:#0b0909; padding:28px 12px;"
        card_style = (
            "max-width:620px; background:#171311; border:1px solid #6f5845; "
            "border-radius:14px; overflow:hidden;"
        )
        brand_style = (
            "font-size:13px; letter-spacing:.12em; text-transform:uppercase; "
            "color:#d6a35a; font-weight:700;"
        )
        return f"""\
<!doctype html>
<html>
  <body style="{page_style}">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{wrapper_style}">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{card_style}">
            <tr>
              <td style="padding:28px 30px 18px; background:#201815;">
                <div style="{brand_style}">
                  {escape(settings.brand_name)}
                </div>
                <h1 style="margin:10px 0 0; color:#f8f1e6; font-size:26px; line-height:1.2; font-weight:750;">
                  Support request
                </h1>
              </td>
            </tr>
            <tr>
              <td style="padding:28px 30px;">
                <p style="margin:0 0 10px; color:#d7cabc; font-size:14px; line-height:1.5;">
                  <strong style="color:#f8f1e6;">Customer email:</strong> {safe_email}
                </p>
                <p style="margin:0 0 10px; color:#d7cabc; font-size:14px; line-height:1.5;">
                  <strong style="color:#f8f1e6;">Topic:</strong> {safe_topic}
                </p>
                {context_rows}
                <div style="height:1px; background:#332a25; margin:20px 0 18px;"></div>
                <p style="margin:0; color:#f8f1e6; font-size:16px; line-height:1.6;">
                  {safe_message}
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""

    def _html_otp_body(self, *, code: str, expires_minutes: int) -> str:
        safe_code = escape(code)
        page_style = (
            "margin:0; padding:0; background:#0b0909; color:#f8f1e6; "
            "font-family:Inter,Segoe UI,Arial,sans-serif;"
        )
        wrapper_style = "background:#0b0909; padding:28px 12px;"
        card_style = (
            "max-width:560px; background:#171311; border:1px solid #6f5845; "
            "border-radius:14px; overflow:hidden;"
        )
        brand_style = (
            "font-size:13px; letter-spacing:.12em; text-transform:uppercase; "
            "color:#d6a35a; font-weight:700;"
        )
        code_box_style = (
            "margin:0 0 20px; padding:20px 18px; background:#0f0c0b; "
            "border:1px solid #caa04c; border-radius:10px; text-align:center;"
        )
        label_style = (
            "color:#b9aea0; font-size:12px; letter-spacing:.14em; "
            "text-transform:uppercase; margin-bottom:10px;"
        )
        code_style = (
            "color:#f1d28c; font-size:38px; line-height:1; font-weight:800; "
            "letter-spacing:.20em; font-family:SFMono-Regular,Consolas,Monaco,monospace;"
        )
        return f"""\
<!doctype html>
<html>
  <body style="{page_style}">
    <div style="display:none; max-height:0; overflow:hidden; opacity:0;">
      Your {escape(settings.app_name)} gallery code is {safe_code}. It expires in {expires_minutes} minutes.
    </div>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{wrapper_style}">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{card_style}">
            <tr>
              <td style="padding:28px 30px 18px; background:#201815;">
                <div style="{brand_style}">
                  {escape(settings.brand_name)}
                </div>
                <h1 style="margin:10px 0 0; color:#f8f1e6; font-size:26px; line-height:1.2; font-weight:750;">
                  Your gallery sign-in code
                </h1>
              </td>
            </tr>
            <tr>
              <td style="padding:28px 30px 8px;">
                <p style="margin:0 0 18px; color:#d7cabc; font-size:16px; line-height:1.55;">
                  Enter this code to open My Gallery and access dog portraits purchased with this email at checkout.
                </p>
                <div style="{code_box_style}">
                  <div style="{label_style}">
                    Verification code
                  </div>
                  <div style="{code_style}">
                    {safe_code}
                  </div>
                </div>
                <p style="margin:0; color:#b9aea0; font-size:14px; line-height:1.6;">
                  This code expires in <strong style="color:#f8f1e6;">{expires_minutes} minutes</strong>.
                  If you did not request it, you can ignore this email.
                </p>
              </td>
            </tr>
            <tr>
              <td style="padding:22px 30px 28px;">
                <div style="height:1px; background:#332a25; margin-bottom:18px;"></div>
                <p style="margin:0; color:#8f8378; font-size:12px; line-height:1.5;">
                  Sent by {escape(settings.brand_name)} for secure gallery sign-in.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""

    def _html_final_ready_body(self, *, order_url: str, download_url: str) -> str:
        safe_order_url = escape(order_url, quote=True)
        safe_download_url = escape(download_url, quote=True)
        page_style = (
            "margin:0; padding:0; background:#0b0909; color:#f8f1e6; "
            "font-family:Inter,Segoe UI,Arial,sans-serif;"
        )
        wrapper_style = "background:#0b0909; padding:28px 12px;"
        card_style = (
            "max-width:560px; background:#171311; border:1px solid #6f5845; "
            "border-radius:14px; overflow:hidden;"
        )
        button_style = (
            "display:inline-block; padding:14px 20px; background:#d6a94d; color:#0b0909; "
            "font-weight:800; text-decoration:none; border-radius:10px;"
        )
        return f"""\
<!doctype html>
<html>
  <body style="{page_style}">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{wrapper_style}">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{card_style}">
            <tr>
              <td style="padding:28px 30px 18px; background:#201815;">
                <div style="font-size:13px; letter-spacing:.12em; text-transform:uppercase;
                  color:#d6a35a; font-weight:700;">
                  {escape(settings.brand_name)}
                </div>
                <h1 style="margin:10px 0 0; color:#f8f1e6; font-size:26px; line-height:1.2; font-weight:750;">
                  Your HD portrait is ready
                </h1>
              </td>
            </tr>
            <tr>
              <td style="padding:28px 30px;">
                <p style="margin:0 0 20px; color:#d7cabc; font-size:16px; line-height:1.55;">
                  Your unlocked dog portrait is ready to download.
                </p>
                <p style="margin:0 0 22px;">
                  <a href="{safe_download_url}" style="{button_style}">Download HD portrait</a>
                </p>
                <p style="margin:0 0 18px; color:#b9aea0; font-size:14px; line-height:1.6;">
                  You can also open your order page:
                  <a href="{safe_order_url}" style="color:#f1d28c;">{safe_order_url}</a>
                </p>
                <div style="height:1px; background:#332a25; margin:20px 0 18px;"></div>
                <p style="margin:0; color:#8f8378; font-size:13px; line-height:1.5;">
                  Need help with your portrait? Each portrait is custom-made and is not refundable once production
                  begins, except where required by law. If there is a clear issue with your portrait or print order,
                  reply to this email and we will review it for a corrected remake or other required remedy.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""

    def _html_print_status_body(
        self,
        *,
        heading: str,
        message: str,
        order_url: str,
        tracking_url: str | None,
    ) -> str:
        safe_heading = escape(heading)
        safe_message = escape(message)
        safe_order_url = escape(order_url, quote=True)
        safe_tracking_url = escape(tracking_url or "", quote=True)
        page_style = (
            "margin:0; padding:0; background:#0b0909; color:#f8f1e6; "
            "font-family:Inter,Segoe UI,Arial,sans-serif;"
        )
        wrapper_style = "background:#0b0909; padding:28px 12px;"
        card_style = (
            "max-width:560px; background:#171311; border:1px solid #6f5845; "
            "border-radius:14px; overflow:hidden;"
        )
        button_style = (
            "display:inline-block; padding:14px 20px; background:#d6a94d; color:#0b0909; "
            "font-weight:800; text-decoration:none; border-radius:10px;"
        )
        tracking_block = (
            f"""<p style="margin:0 0 18px;">
                  <a href="{safe_tracking_url}" style="{button_style}">Track shipment</a>
                </p>"""
            if tracking_url
            else ""
        )
        return f"""\
<!doctype html>
<html>
  <body style="{page_style}">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{wrapper_style}">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="{card_style}">
            <tr>
              <td style="padding:28px 30px 18px; background:#201815;">
                <div style="font-size:13px; letter-spacing:.12em; text-transform:uppercase;
                  color:#d6a35a; font-weight:700;">
                  {escape(settings.brand_name)}
                </div>
                <h1 style="margin:10px 0 0; color:#f8f1e6; font-size:26px; line-height:1.2; font-weight:750;">
                  {safe_heading}
                </h1>
              </td>
            </tr>
            <tr>
              <td style="padding:28px 30px;">
                <p style="margin:0 0 20px; color:#d7cabc; font-size:16px; line-height:1.55;">
                  {safe_message}
                </p>
                {tracking_block}
                <p style="margin:0 0 18px; color:#b9aea0; font-size:14px; line-height:1.6;">
                  Order page:
                  <a href="{safe_order_url}" style="color:#f1d28c;">{safe_order_url}</a>
                </p>
                <div style="height:1px; background:#332a25; margin:20px 0 18px;"></div>
                <p style="margin:0; color:#8f8378; font-size:13px; line-height:1.5;">
                  Questions or delivery issues? Reply to this email.
                </p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""
