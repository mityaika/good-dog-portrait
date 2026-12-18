from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.routes.support as support_routes
from app.models import AuditLog, Base
from app.schemas import SupportRequestIn


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _request(ip: str = "203.0.113.4"):
    return SimpleNamespace(headers={}, client=SimpleNamespace(host=ip))


def test_support_request_sends_email_and_logs_safe_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict] = []

    class FakeRateLimiter:
        def check(self, *, email: str, ip_address: str | None) -> bool:
            assert email == "person@example.com"
            assert ip_address == "203.0.113.4"
            return True

    class FakeEmailService:
        def send_support_request(self, **kwargs) -> None:
            sent.append(kwargs)

    monkeypatch.setattr(support_routes, "SupportRequestRateLimiter", FakeRateLimiter)
    monkeypatch.setattr(support_routes, "EmailService", FakeEmailService)

    Session = _session_factory()
    with Session() as db:
        response = support_routes.create_support_request(
            SupportRequestIn(
                email="PERSON@example.com",
                topic="order_help",
                message="The HD file rendered with a visible issue.",
                order_id="ord_123",
                page_url="https://portrait.example.com/order-success/ord_123?session_id=secret&tab=print",
            ),
            request=_request(),
            db=db,
        )
        audit = db.scalars(select(AuditLog).where(AuditLog.event_name == "support_request_sent")).one()

    assert response.status == "sent"
    assert sent == [
        {
            "email": "person@example.com",
            "topic": "order_help",
            "message": "The HD file rendered with a visible issue.",
            "order_id": "ord_123",
            "page_url": "https://portrait.example.com/order-success/ord_123?tab=print",
        }
    ]
    assert audit.payload == {
        "topic": "order_help",
        "email_domain": "example.com",
        "has_order_context": True,
        "page_path": "/order-success/ord_123",
        "rate_limited": False,
        "rate_limit_available": True,
    }
    assert "visible issue" not in str(audit.payload)


def test_support_page_url_sanitizer_strips_sensitive_query_params() -> None:
    sanitized = support_routes.sanitize_support_page_url(
        "https://portrait.example.com/order-success/ord_123"
        "?session_id=cs_test&access_token=secret&token=return&signature=sig&keep=1#done"
    )

    assert sanitized == "https://portrait.example.com/order-success/ord_123?keep=1#done"


def test_support_request_schema_rejects_invalid_payloads() -> None:
    with pytest.raises(ValidationError):
        SupportRequestIn(email="not-an-email", topic="other", message="A valid long enough message.")

    with pytest.raises(ValidationError):
        SupportRequestIn(email="person@example.com", topic="not_a_topic", message="A valid long enough message.")

    with pytest.raises(ValidationError):
        SupportRequestIn(email="person@example.com", topic="other", message="too short")


def test_support_rate_limiter_limits_email_and_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(support_routes.settings, "secret_key", "test-secret")

    class FakeRedis:
        def __init__(self) -> None:
            self.counts: dict[str, int] = {}

        def incr(self, key: str) -> int:
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key]

        def expire(self, _key: str, _ttl: int) -> None:
            return None

    limiter = support_routes.SupportRequestRateLimiter(
        client=FakeRedis(),
        email_limit=2,
        ip_limit=10,
        ttl_seconds=3600,
    )

    limiter.check(email="person@example.com", ip_address="203.0.113.4")
    limiter.check(email="person@example.com", ip_address="203.0.113.4")
    with pytest.raises(support_routes.SupportRateLimitExceeded):
        limiter.check(email="person@example.com", ip_address="203.0.113.4")


def test_support_route_returns_429_when_rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeRateLimiter:
        def check(self, *, email: str, ip_address: str | None) -> bool:
            raise support_routes.SupportRateLimitExceeded("Too many support requests. Wait a bit and try again.")

    monkeypatch.setattr(support_routes, "SupportRequestRateLimiter", FakeRateLimiter)

    Session = _session_factory()
    with Session() as db:
        with pytest.raises(Exception) as exc_info:
            support_routes.create_support_request(
                SupportRequestIn(
                    email="person@example.com",
                    topic="other",
                    message="I need help with something else.",
                ),
                request=_request(),
                db=db,
            )
        audit = db.scalars(select(AuditLog).where(AuditLog.event_name == "support_request_rate_limited")).one()

    assert exc_info.value.status_code == 429
    assert audit.payload["rate_limited"] is True
