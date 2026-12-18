from __future__ import annotations

import hashlib
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.observability import metric_event
from app.schemas import SupportRequestIn, SupportRequestOut
from app.services.email import EmailService

logger = logging.getLogger("dog_portrait.support")

router = APIRouter(prefix="/support", tags=["support"])

SENSITIVE_QUERY_PARAMS = {"session_id", "access_token", "token", "signature"}


class SupportRateLimitExceeded(ValueError):
    pass


class SupportRequestRateLimiter:
    EMAIL_LIMIT = 3
    IP_LIMIT = 12
    TTL_SECONDS = 60 * 60

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        client=None,
        email_limit: int | None = None,
        ip_limit: int | None = None,
        ttl_seconds: int | None = None,
    ) -> None:
        self.redis_url = redis_url or settings.redis_url
        self._client = client
        self.email_limit = email_limit if email_limit is not None else self.EMAIL_LIMIT
        self.ip_limit = ip_limit if ip_limit is not None else self.IP_LIMIT
        self.ttl_seconds = ttl_seconds if ttl_seconds is not None else self.TTL_SECONDS

    def check(self, *, email: str, ip_address: str | None) -> bool:
        try:
            client = self._redis_client()
            self._check_key(client, "email", email.lower().strip(), self.email_limit)
            if ip_address:
                self._check_key(client, "ip", ip_address.strip(), self.ip_limit)
        except SupportRateLimitExceeded:
            raise
        except Exception:
            logger.warning("support_rate_limiter_unavailable", exc_info=True)
            return False
        return True

    def _check_key(self, client, scope: str, value: str, limit: int) -> None:
        key = f"support:requests:{scope}:{self._hash_value(value)}"
        count = int(client.incr(key))
        if count == 1:
            client.expire(key, self.ttl_seconds)
        if count > limit:
            raise SupportRateLimitExceeded("Too many support requests. Wait a bit and try again.")

    def _redis_client(self):
        if self._client is None:
            import redis

            self._client = redis.Redis.from_url(self.redis_url)
        return self._client

    @staticmethod
    def _hash_value(value: str) -> str:
        return hashlib.sha256(f"{settings.secret_key}:{value}".encode()).hexdigest()


@router.post("/requests", response_model=SupportRequestOut)
def create_support_request(
    payload: SupportRequestIn,
    request: Request,
    db: Session = Depends(get_db),
) -> SupportRequestOut:
    normalized_email = str(payload.email).lower().strip()
    sanitized_page_url = sanitize_support_page_url(payload.page_url)
    metadata = {
        "topic": payload.topic,
        "email_domain": normalized_email.split("@")[-1],
        "has_order_context": bool(payload.order_id),
        "page_path": support_page_path(sanitized_page_url),
    }
    try:
        rate_limit_available = SupportRequestRateLimiter().check(
            email=normalized_email,
            ip_address=support_client_ip(request),
        )
    except SupportRateLimitExceeded as exc:
        metric_event(
            db,
            "support_request_rate_limited",
            payload={**metadata, "rate_limited": True, "rate_limit_available": True},
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc

    try:
        EmailService().send_support_request(
            email=normalized_email,
            topic=payload.topic,
            message=payload.message.strip(),
            order_id=(payload.order_id or "").strip() or None,
            page_url=sanitized_page_url,
        )
    except Exception as exc:
        metric_event(
            db,
            "support_request_delivery_failed",
            payload={**metadata, "rate_limited": False, "rate_limit_available": rate_limit_available},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Support request could not be sent. Try again in a few minutes.",
        ) from exc

    metric_event(
        db,
        "support_request_sent",
        payload={**metadata, "rate_limited": False, "rate_limit_available": rate_limit_available},
    )
    db.commit()
    return SupportRequestOut(status="sent")


def support_client_ip(request: Request) -> str | None:
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        return forwarded_for.split(",", 1)[0].strip() or None
    return request.client.host if request.client else None


def sanitize_support_page_url(page_url: str | None) -> str | None:
    if not page_url:
        return None
    parsed = urlsplit(page_url.strip())
    safe_query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if key.lower() not in SENSITIVE_QUERY_PARAMS
        ]
    )
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, safe_query, parsed.fragment))


def support_page_path(page_url: str | None) -> str | None:
    if not page_url:
        return None
    parsed = urlsplit(page_url)
    return parsed.path or None
