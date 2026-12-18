from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import EmailOTP, User, utcnow
from app.security import create_csrf_token, create_session_token, sign_value
from app.services.email import EmailService


class AuthService:
    def __init__(self, email_service: EmailService | None = None) -> None:
        self.email_service = email_service or EmailService()

    def start(self, db: Session, email: str) -> str:
        normalized = email.lower().strip()
        recent = db.scalars(
            select(EmailOTP).where(EmailOTP.email == normalized).order_by(EmailOTP.created_at.desc()).limit(5)
        ).all()
        now = utcnow()
        if len([otp for otp in recent if (now - self._aware_utc(otp.created_at)).total_seconds() < 300]) >= 5:
            raise ValueError("Too many codes requested. Wait a few minutes and try again.")
        code = f"{secrets.randbelow(1_000_000):06d}"
        db.add(
            EmailOTP(
                email=normalized,
                code_hash=self._hash_code(normalized, code),
                expires_at=datetime.now(UTC) + timedelta(seconds=settings.otp_ttl_seconds),
            )
        )
        db.commit()
        self.email_service.send_otp(email=normalized, code=code)
        return code

    def verify(self, db: Session, email: str, code: str) -> tuple[User, str, str]:
        normalized = email.lower().strip()
        otp = db.scalars(
            select(EmailOTP)
            .where(EmailOTP.email == normalized, EmailOTP.consumed_at.is_(None))
            .order_by(EmailOTP.created_at.desc())
            .limit(1)
        ).first()
        if not otp:
            raise ValueError("No active code found.")
        expires_at = self._aware_utc(otp.expires_at)
        if expires_at < datetime.now(UTC):
            raise ValueError("Code expired.")
        otp.attempts += 1
        if otp.attempts > 5:
            raise ValueError("Too many attempts.")
        if not secrets.compare_digest(otp.code_hash, self._hash_code(normalized, code)):
            db.commit()
            raise ValueError("Invalid code.")
        otp.consumed_at = datetime.now(UTC)
        user = self.get_or_create_user(db, normalized, mark_login=True)
        db.commit()
        return user, create_session_token(user.id), create_csrf_token()

    @staticmethod
    def normalize_email(email: str) -> str:
        return email.lower().strip()

    @classmethod
    def get_or_create_user(cls, db: Session, email: str, *, mark_login: bool = False) -> User:
        normalized = cls.normalize_email(email)
        user = db.scalars(select(User).where(User.email == normalized)).first()
        if user is None:
            user = User(email=normalized)
            db.add(user)
            db.flush()
        if mark_login:
            user.last_login_at = datetime.now(UTC)
        return user

    def _hash_code(self, email: str, code: str) -> str:
        salt = sign_value(email)
        return hashlib.sha256(f"{salt}:{code}".encode()).hexdigest()

    def _aware_utc(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
