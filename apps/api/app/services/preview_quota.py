from __future__ import annotations

import hashlib
import ipaddress
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request, Response
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.config import settings
from app.models import PreviewQuota, PreviewReservation, PreviewSet, Upload
from app.security import constant_time_equal, sign_value

BROWSER_COOKIE = "gdp_browser"


def browser_identity(request: Request, response: Response) -> str:
    cookie = request.cookies.get(BROWSER_COOKIE, "")
    try:
        identity, signature = cookie.split(".")
        if len(identity) == 48 and constant_time_equal(signature, sign_value(f"browser:{identity}")):
            return identity
    except (ValueError, TypeError):
        pass
    identity = secrets.token_hex(24)
    response.set_cookie(
        BROWSER_COOKIE,
        f"{identity}.{sign_value(f'browser:{identity}')}",
        httponly=True,
        secure=settings.app_env == "production",
        samesite="lax",
        max_age=31536000,
    )
    return identity


def network_identity(request: Request) -> str:
    # Uvicorn proxy-header rewriting MUST be disabled. Only an explicitly trusted
    # ingress peer may set the header that nginx overwrites from its real-IP result.
    raw_peer = request.client.host if request.client else "unknown"
    try:
        peer = ipaddress.ip_address(raw_peer)
        trusted = any(
            peer in ipaddress.ip_network(cidr.strip())
            for cidr in settings.quota_trusted_proxy_cidrs.split(",")
            if cidr.strip()
        )
        value = request.headers.get("x-gdp-client-ip", "") if trusted else str(peer)
        address = str(ipaddress.ip_address(value))
    except ValueError:
        if settings.app_env == "production":
            raise HTTPException(
                503, detail={"code": "quota_unavailable", "message": "Please try again shortly."}
            ) from None
        address = raw_peer  # TestClient and local Unix-socket development.
    return sign_value(f"quota-ip:{address}")


class PreviewQuotas:
    @staticmethod
    def _browser_lock(db, browser_id):
        if db.get_bind().dialect.name == "postgresql":
            key = int.from_bytes(
                hashlib.sha256(f"quota-browser:{browser_id}".encode()).digest()[:8], "big", signed=True
            )
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})

    @staticmethod
    def _clock(now=None):
        return (now or datetime.now(UTC)).astimezone(UTC)

    @staticmethod
    def _lock(db: Session, keys: list[str]) -> dict[str, PreviewQuota]:
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        rows = {}
        # Consistent order prevents deadlocks across verification and admission.
        for key in sorted(set(keys)):
            initial = 0
            if key.startswith("upload:"):
                initial = (
                    db.scalar(select(func.count()).select_from(PreviewSet).where(PreviewSet.upload_id == key[7:])) or 0
                )
            db.execute(
                insert(PreviewQuota).values(key=key, used=initial).on_conflict_do_nothing(index_elements=["key"])
            )
            rows[key] = db.scalar(
                select(PreviewQuota)
                .where(PreviewQuota.key == key)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        return rows

    @staticmethod
    def _transfer(db, browser_id, user_id, day, account_counter):
        rows = db.scalars(
            select(PreviewReservation)
            .where(
                PreviewReservation.browser_id == browser_id,
                PreviewReservation.day == day,
                PreviewReservation.user_id.is_(None),
                PreviewReservation.state != "released",
            )
            .with_for_update()
        ).all()
        for row in rows:
            row.user_id = user_id
            row.counter_keys = [*row.counter_keys, account_counter.key]
        account_counter.used += len(rows)

    def associate(self, db: Session, browser_id: str, user_id: str, *, now=None):
        self._browser_lock(db, browser_id)
        day = self._clock(now).date().isoformat()
        account = f"account:{user_id}:{day}"
        counters = self._lock(db, [f"browser:{browser_id}:{day}", account])
        self._transfer(db, browser_id, user_id, day, counters[account])
        db.commit()

    def reserve(
        self, db: Session, *, upload_id: str, browser_id: str, user_id: str | None, network_id: str, now=None,
        request_key: str | None = None, request_fingerprint: str | None = None,
    ) -> PreviewReservation:
        now = self._clock(now)
        self._browser_lock(db, browser_id)
        day = now.date().isoformat()
        reset = (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat()
        upload_key, browser_key = f"upload:{upload_id}", f"browser:{browser_id}:{day}"
        account_key = f"account:{user_id}:{day}" if user_id else None
        ip_day = f"network:{network_id}:{day}"
        ip_minute = f"minute:{network_id}:{now.strftime('%Y-%m-%dT%H:%M')}"
        keys = [upload_key, browser_key, ip_day, ip_minute] + ([account_key] if account_key else [])
        counters = self._lock(db, keys)
        upload = db.get(Upload, upload_id, populate_existing=True)
        if upload is None or upload.validation_status != "accepted":
            raise HTTPException(400, detail="Accepted upload required.")
        if upload.browser_id and upload.browser_id != browser_id and (not user_id or upload.user_id != user_id):
            raise HTTPException(
                403, detail="This upload belongs to another browser. Verify its account or upload again."
            )
        if upload.user_id and upload.user_id != user_id and upload.browser_id != browser_id:
            raise HTTPException(403, detail="Verify the account that owns this upload.")
        if not upload.browser_id:
            upload.browser_id = browser_id  # Legacy uploads retain their existing set count.
        if account_key:
            self._transfer(db, browser_id, user_id, day, counters[account_key])
        checks = [
            (ip_day, settings.preview_network_daily_limit, "network_daily_limit", reset, 429),
            (
                ip_minute,
                settings.preview_network_minute_limit,
                "network_rate_limit",
                (now.replace(second=0, microsecond=0) + timedelta(minutes=1)).isoformat(),
                429,
            ),
        ]
        if account_key:
            checks.append((account_key, settings.preview_account_daily_limit, "daily_limit", reset, 429))
        else:
            checks += [
                (upload_key, settings.preview_anonymous_upload_limit, "verification_required", None, 401),
                (browser_key, settings.preview_anonymous_daily_limit, "verification_required", reset, 401),
            ]
        for key, limit, code, resets_at, status in checks:
            if counters[key].used >= limit:
                raise HTTPException(
                    status,
                    detail={
                        "code": code,
                        "message": "Verify your email for more previews."
                        if status == 401
                        else "Preview allowance reached. Please try after the reset.",
                        "limit": limit,
                        "resets_at": resets_at,
                    },
                )
        for row in counters.values():
            row.used += 1
        reservation = PreviewReservation(
            upload_id=upload_id, browser_id=browser_id, user_id=user_id, day=day, counter_keys=keys, state="reserved",
            request_key=request_key, request_fingerprint=request_fingerprint,
        )
        db.add(reservation)
        db.commit()
        return reservation

    def release(self, db: Session, reservation_id: str):
        db.rollback()
        reservation = db.get(PreviewReservation, reservation_id, populate_existing=True)
        self._browser_lock(db, reservation.browser_id)
        db.refresh(reservation)
        # Lock browser/account first in the same order as admission/verification.
        counters = self._lock(db, reservation.counter_keys)
        db.refresh(reservation)
        if reservation.state != "reserved":
            db.rollback()
            return
        if reservation.preview_set_id:
            # A broker can accept a task and then lose the acknowledgement.
            # Serialize with the worker's first state change before refunding.
            preview = db.get(PreviewSet, reservation.preview_set_id, with_for_update=True, populate_existing=True)
            if preview.status != "queued":
                reservation.state = "published"
                db.commit()
                return
            # Settle the failed set and return its allowance in one transaction.
            preview.status = "failed"
            preview.error_message = "We couldn't create your preview. Please try again."
        # Verification may have added an account counter while locks were acquired.
        for key in reservation.counter_keys:
            row = counters.get(key) or self._lock(db, [key])[key]
            row.used = max(0, row.used - 1)
        reservation.state = "released"
        db.commit()

    def snapshot(self, db, upload_id, browser_id, user_id, *, now=None):
        now = self._clock(now)
        day = now.date().isoformat()
        key = f"account:{user_id}:{day}" if user_id else f"browser:{browser_id}:{day}"
        row = db.get(PreviewQuota, key)
        upload_row = db.get(PreviewQuota, f"upload:{upload_id}")
        limit = settings.preview_account_daily_limit if user_id else settings.preview_anonymous_daily_limit
        return {
            "verified": bool(user_id),
            "daily_limit": limit,
            "daily_remaining": max(0, limit - (row.used if row else 0)),
            "upload_remaining": None
            if user_id
            else max(0, settings.preview_anonymous_upload_limit - (upload_row.used if upload_row else 0)),
            "resets_at": (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat(),
        }
