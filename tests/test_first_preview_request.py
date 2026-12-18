from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.routes import previews
from app.config import settings
from app.database import get_db
from app.main import app
from app.models import PreviewQuota, PreviewReservation, PreviewSet
from app.security import sign_value
from app.services.preview import PreviewService
from app.services.preview_quota import BROWSER_COOKIE, PreviewQuotas
from test_checkout_routes import _session_factory
from test_preview_quotas import upload


@pytest.fixture
def request_api(monkeypatch):
    factory = _session_factory()
    calls = []
    monkeypatch.setattr(settings, "run_jobs_inline", False)
    monkeypatch.setattr(previews, "render_preview_slot_task", SimpleNamespace(delay=lambda *args: calls.append(args)))

    def session():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = session
    client = TestClient(app)
    # Establish the signed browser identity before concurrent requests, as upload does.
    browser = 'a' * 48
    client.cookies.set(BROWSER_COOKIE, f"{browser}.{sign_value(f'browser:{browser}')}")
    with factory() as db:
        upload_id = upload(db, browser)
    payload = {"upload_id": upload_id, "style": "renaissance_noble", "request_id": "first-preview-request-01"}
    try:
        yield client, factory, payload, calls
    finally:
        app.dependency_overrides.clear()


def test_repeated_and_concurrent_submissions_reserve_and_dispatch_once(request_api):
    client, factory, payload, calls = request_api
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post('/api/previews', json=payload), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json()['preview_set_id'] == responses[1].json()['preview_set_id']
    dispatched = len(calls)
    assert client.post('/api/previews', json=payload).status_code == 200
    assert len(calls) == dispatched
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(PreviewSet)) == 1
        assert db.scalar(select(func.count()).select_from(PreviewReservation)) == 1
        assert all(row.used == 1 for row in db.scalars(select(PreviewQuota)))


def test_lost_response_can_be_found_only_by_original_browser_and_payload_is_bound(request_api):
    client, _, payload, _ = request_api
    created = client.post('/api/previews', json=payload).json()
    path = f"/api/previews/requests/{payload['request_id']}"
    assert client.get(path).json()['preview_set_id'] == created['preview_set_id']
    assert client.post('/api/previews', json={**payload, 'style': 'rococo_gold'}).status_code == 409
    assert TestClient(app).get(path).status_code == 404


def test_failed_queue_admission_keeps_identity_and_does_not_replay(request_api, monkeypatch):
    client, factory, payload, calls = request_api

    def fail(*args):
        raise RuntimeError('broker unavailable')

    monkeypatch.setattr(previews, 'render_preview_slot_task', SimpleNamespace(delay=fail))
    assert client.post('/api/previews', json=payload).status_code == 503
    assert client.get(f"/api/previews/requests/{payload['request_id']}").status_code == 410
    assert client.post('/api/previews', json=payload).status_code == 410
    assert calls == []
    with factory() as db:
        assert all(row.used == 0 for row in db.scalars(select(PreviewQuota)))
        assert db.scalar(select(PreviewSet)).status == 'failed'


def test_lost_queue_acknowledgement_keeps_started_work_and_its_charge(request_api, monkeypatch):
    client, factory, payload, calls = request_api

    def start_then_lose_ack(preview_id, slot):
        calls.append((preview_id, slot))
        with factory() as worker:
            worker.get(PreviewSet, preview_id).status = "rendering"
            worker.commit()
        raise RuntimeError("lost acknowledgement")

    monkeypatch.setattr(previews, "render_preview_slot_task", SimpleNamespace(delay=start_then_lose_ack))
    assert client.post("/api/previews", json=payload).status_code == 503
    recovered = client.get(f"/api/previews/requests/{payload['request_id']}").json()
    assert recovered["status"] == "rendering"
    assert client.post("/api/previews", json=payload).json()["preview_set_id"] == recovered["preview_set_id"]
    assert calls == [(recovered["preview_set_id"], 0)]
    with factory() as db:
        assert db.scalars(select(PreviewReservation)).one().state == "published"
        assert all(row.used == 1 for row in db.scalars(select(PreviewQuota)))


def test_worker_respects_refund_between_first_read_and_row_lock(request_api, monkeypatch):
    client, factory, payload, _ = request_api
    preview_id = client.post("/api/previews", json=payload).json()["preview_set_id"]
    with factory() as db:
        reservation = db.scalars(select(PreviewReservation)).one()
        reservation.state = "reserved"
        db.commit()
        service = PreviewService()
        prepare = service._prepare_preview_set_for_rendering

        def settle_before_lock(worker, preview):
            assert preview.status == "queued"
            with factory() as other:
                PreviewQuotas().release(other, reservation.id)
            prepare(worker, preview)

        monkeypatch.setattr(service, "_prepare_preview_set_for_rendering", settle_before_lock)
        monkeypatch.setattr(service.image_service, "generate_preview_slot", lambda **kw: pytest.fail("refunded job"))
        recovered = service.render_preview_slot(db, preview_id, 0)
        assert recovered.status == "failed"
        assert all(row.used == 0 for row in db.scalars(select(PreviewQuota)))


def test_unfinished_admission_stays_uncertain_without_spending_again(request_api):
    client, factory, payload, calls = request_api
    client.post('/api/previews', json=payload)
    with factory() as db:
        reservation = db.scalar(select(PreviewReservation))
        reservation.preview_set_id = None
        db.commit()
    before = len(calls)
    assert client.get(f"/api/previews/requests/{payload['request_id']}").status_code == 409
    assert client.post('/api/previews', json=payload).status_code == 409
    assert len(calls) == before
