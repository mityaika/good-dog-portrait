from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from app.config import settings
from app.database import get_db
from app.main import app
from app.models import PreviewQuota, PreviewReservation, Upload, User
from app.services.preview_quota import BROWSER_COOKIE, PreviewQuotas, network_identity
from test_checkout_routes import _session_factory

NOW = datetime(2026, 9, 24, 23, 59, 0, tzinfo=UTC)


def upload(db, browser="browser"):
    row = Upload(
        browser_id=browser,
        source_path="test.jpg",
        normalized_path="test.jpg",
        face_crop_path="test.jpg",
        validation_status="accepted",
        validation_payload={},
    )
    db.add(row)
    db.commit()
    return row.id


def reserve(
    db, upload_id, *, browser="browser", user=None, ip="hashed-network", now=NOW
):
    return PreviewQuotas().reserve(
        db,
        upload_id=upload_id,
        browser_id=browser,
        user_id=user,
        network_id=ip,
        now=now,
    )


def test_upload_browser_and_verified_daily_limits(monkeypatch):
    monkeypatch.setattr(settings, "preview_network_minute_limit", 100)
    with _session_factory()() as db:
        ids = [upload(db) for _ in range(5)]
        reserve(db, ids[0])
        reserve(db, ids[0])
        with pytest.raises(HTTPException) as error:
            reserve(db, ids[0])
        assert error.value.detail["code"] == "verification_required"
        db.rollback()
        for uid in ids[1:]:
            reserve(db, uid)
        with pytest.raises(HTTPException) as error:
            reserve(db, ids[1])
        assert error.value.detail["resets_at"] == "2026-09-25T00:00:00+00:00"
        db.rollback()
        user = User(email="verified@example.com")
        db.add(user)
        db.commit()
        PreviewQuotas().associate(db, "browser", user.id, now=NOW)
        PreviewQuotas().associate(
            db, "browser", user.id, now=NOW
        )  # No double transfer.
        for _ in range(4):
            reserve(db, ids[0], user=user.id)
        with pytest.raises(HTTPException) as error:
            reserve(db, ids[0], user=user.id)
        assert error.value.status_code == 429
        db.rollback()
        assert reserve(db, ids[0], user=user.id, now=NOW + timedelta(minutes=1))
        assert reserve(db, upload(db), now=NOW + timedelta(minutes=1))


def test_release_restores_all_counters_including_transferred_usage():
    with _session_factory()() as db:
        uid = upload(db)
        reservation = reserve(db, uid)
        user = User(email="verified@example.com")
        db.add(user)
        db.commit()
        PreviewQuotas().associate(db, "browser", user.id, now=NOW)
        PreviewQuotas().release(db, reservation.id)
        PreviewQuotas().release(db, reservation.id)
        assert all(row.used == 0 for row in db.scalars(select(PreviewQuota)))


def test_network_rate_and_day_resets(monkeypatch):
    monkeypatch.setattr(settings, "preview_network_minute_limit", 1)
    monkeypatch.setattr(settings, "preview_network_daily_limit", 2)
    with _session_factory()() as db:
        reserve(db, upload(db))
        with pytest.raises(HTTPException) as error:
            reserve(db, upload(db))
        assert error.value.detail["code"] == "network_rate_limit"
        db.rollback()
        # The next minute crosses UTC midnight: both windows reset.
        reserve(db, upload(db), now=NOW + timedelta(minutes=1))
        reserve(db, upload(db), now=NOW + timedelta(minutes=2))
        with pytest.raises(HTTPException) as error:
            reserve(db, upload(db), now=NOW + timedelta(minutes=3))
        assert error.value.detail["code"] == "network_daily_limit"
        db.rollback()


def test_network_identity_ignores_spoofed_forwarding(monkeypatch):
    def request(peer, headers):
        return Request(
            {
                "type": "http",
                "client": (peer, 123),
                "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
            }
        )

    monkeypatch.setattr(settings, "quota_trusted_proxy_cidrs", "127.0.0.1/32")
    baseline = network_identity(request("203.0.113.1", {}))
    assert (
        network_identity(
            request(
                "203.0.113.1",
                {
                    "x-forwarded-for": "1.2.3.4",
                    "cf-connecting-ip": "1.2.3.4",
                    "x-gdp-client-ip": "1.2.3.4",
                },
            )
        )
        == baseline
    )
    assert (
        network_identity(request("127.0.0.1", {"x-gdp-client-ip": "203.0.113.1"}))
        == baseline
    )
    assert "203.0.113.1" not in baseline


def test_initial_reroll_and_style_change_share_quota_and_browser_binding(monkeypatch):
    monkeypatch.setattr(settings, "run_jobs_inline", False)
    monkeypatch.setattr(
        "app.api.routes.previews.render_preview_slot_task.delay", lambda *a: None
    )
    with _session_factory()() as db:
        uid = upload(db, browser=None)
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app)
            initial = client.post(
                "/api/previews", json={"upload_id": uid, "style": "renaissance_noble"}
            )
            assert initial.status_code == 200
            assert BROWSER_COOKIE in client.cookies
            assert "HttpOnly" in initial.headers["set-cookie"]
            reroll = client.post(
                f"/api/previews/{initial.json()['preview_set_id']}/reroll"
            )
            assert reroll.status_code == 200
            assert reroll.json()["quota"]["upload_remaining"] == 0
            chained = client.post(
                f"/api/previews/{reroll.json()['preview_set_id']}/reroll"
            )
            assert chained.status_code == 401
            changed = client.post(
                "/api/previews", json={"upload_id": uid, "style": "renaissance_noble"}
            )
            assert changed.status_code == 401
            client.cookies.clear()
            assert (
                client.post(
                    "/api/previews",
                    json={"upload_id": uid, "style": "renaissance_noble"},
                ).status_code
                == 403
            )
        finally:
            app.dependency_overrides.clear()


def test_broker_failure_releases_admission_and_database_failure_fails_closed(
    monkeypatch,
):
    monkeypatch.setattr(settings, "run_jobs_inline", False)

    def unavailable(*a, **kw):
        raise RuntimeError("dummy-private-provider-error")

    monkeypatch.setattr(
        "app.api.routes.previews.render_preview_slot_task.delay", unavailable
    )
    with _session_factory()() as db:
        uid = upload(db, browser=None)
        app.dependency_overrides[get_db] = lambda: db
        try:
            result = TestClient(app).post(
                "/api/previews", json={"upload_id": uid, "style": "renaissance_noble"}
            )
            assert result.status_code == 503
            assert "dummy-private" not in result.text
            assert all(row.used == 0 for row in db.scalars(select(PreviewQuota)))
            assert db.scalar(select(PreviewReservation)).state == "released"
            monkeypatch.setattr(PreviewQuotas, "reserve", unavailable)
            assert (
                TestClient(app)
                .post(
                    "/api/previews",
                    json={"upload_id": uid, "style": "renaissance_noble"},
                )
                .status_code
                == 503
            )
        finally:
            app.dependency_overrides.clear()
