from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base
from app.security import parse_session_token
from app.services.auth import AuthService


def test_otp_flow_creates_user_and_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as db:
        service = AuthService()
        code = service.start(db, "PERSON@example.com")
        user, session_token, csrf_token = service.verify(db, "person@example.com", code)
        assert user.email == "person@example.com"
        assert parse_session_token(session_token) == user.id
        assert csrf_token


def test_otp_rejects_wrong_code() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as db:
        service = AuthService()
        service.start(db, "person@example.com")
        try:
            service.verify(db, "person@example.com", "000000")
        except ValueError as exc:
            assert "Invalid code" in str(exc)
        else:
            raise AssertionError("wrong OTP must fail")


def test_otp_repeat_request_handles_sqlite_naive_datetimes() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    service = AuthService()

    with Session() as db:
        service.start(db, "person@example.com")

    with Session() as db:
        assert len(service.start(db, "person@example.com")) == 6


def test_otp_rate_limit_handles_sqlite_naive_datetimes() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    service = AuthService()

    for _index in range(5):
        with Session() as db:
            service.start(db, "person@example.com")

    with Session() as db:
        try:
            service.start(db, "person@example.com")
        except ValueError as exc:
            assert "Too many codes" in str(exc)
        else:
            raise AssertionError("sixth OTP in five minutes must be rate-limited")
