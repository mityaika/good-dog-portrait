from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from urllib.parse import urlparse

from fastapi import Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import User


def sign_value(value: str) -> str:
    digest = hmac.new(settings.secret_key.encode(), value.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def constant_time_equal(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def create_session_token(user_id: str, ttl_seconds: int = 60 * 60 * 24 * 30) -> str:
    expires = int(time.time()) + ttl_seconds
    payload = f"account-v2.{user_id}.{expires}"
    return f"{payload}.{sign_value(payload)}"


def parse_session_token(token: str | None) -> str | None:
    if not token:
        return None
    try:
        version, user_id, expires_raw, signature = token.split(".")
        if version != "account-v2":
            return None
        payload = f"{version}.{user_id}.{expires_raw}"
        if int(expires_raw) < int(time.time()):
            return None
        if not constant_time_equal(signature, sign_value(payload)):
            return None
        return user_id
    except (ValueError, TypeError):
        return None


def create_csrf_token() -> str:
    return secrets.token_urlsafe(24)


def create_order_access_token(order_id: str, ttl_seconds: int = 60 * 60 * 24 * 30) -> str:
    expires = int(time.time()) + ttl_seconds
    payload = f"{order_id}.{expires}"
    return f"{expires}.{sign_value(f'order-access:{payload}')}"


def verify_order_access_token(order_id: str, token: str | None) -> bool:
    if not isinstance(token, str) or not token:
        return False
    try:
        expires_raw, signature = token.rsplit(".", 1)
        if int(expires_raw) < int(time.time()):
            return False
        payload = f"{order_id}.{expires_raw}"
        return constant_time_equal(signature, sign_value(f"order-access:{payload}"))
    except (ValueError, TypeError):
        return False


def issue_auth_cookies(response: Response, user_id: str) -> str:
    session_token = create_session_token(user_id)
    csrf_token = create_csrf_token()
    secure = settings.app_env == "production"
    response.set_cookie(
        settings.session_cookie_name,
        session_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    response.set_cookie(
        settings.csrf_cookie_name,
        csrf_token,
        httponly=False,
        secure=secure,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    return csrf_token


def current_user_optional(
    db: Session = Depends(get_db),
    session_cookie: str | None = Cookie(default=None, alias=settings.session_cookie_name),
) -> User | None:
    user_id = parse_session_token(session_cookie)
    if not user_id:
        return None
    return db.get(User, user_id)


def current_user_required(user: User | None = Depends(current_user_optional)) -> User:
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return user


def current_admin_required(user: User = Depends(current_user_required)) -> User:
    if user.email.lower() not in settings.admin_email_set:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


def require_csrf(
    request: Request,
    csrf_cookie: str | None = Cookie(default=None, alias=settings.csrf_cookie_name),
) -> None:
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origin = request.headers.get("origin") or request.headers.get("referer")
    if origin and _is_trusted_request_origin(origin):
        return
    header = request.headers.get("x-csrf-token")
    if not header:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")
    if csrf_cookie and not constant_time_equal(csrf_cookie, header):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token")


def _is_trusted_request_origin(origin: str) -> bool:
    header_origin = _origin_from_url(origin)
    if not header_origin:
        return False
    allowed = {
        _origin_from_url(settings.web_base_url),
        _origin_from_url(settings.api_base_url),
    }
    return header_origin in allowed


def _origin_from_url(value: str) -> str | None:
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
