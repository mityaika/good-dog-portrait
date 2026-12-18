"""Set TEST_POSTGRES_URL to a disposable PostgreSQL database (never production)."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app.api.routes import previews
from app.config import settings
from app.models import Base, PreviewQuota, PreviewReservation, PreviewSet, User, WebhookEvent, utcnow
from app.schemas import PreviewRequest
from app.services.preview_quota import PreviewQuotas
from app.services.webhook_receipts import WebhookBusy, WebhookReceipts
from test_preview_quotas import NOW, reserve, upload

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"), reason="Requires isolated PostgreSQL"
)


@pytest.fixture
def pg_engine():
    url = os.environ["TEST_POSTGRES_URL"]
    target = make_url(url)
    if target.host != "127.0.0.1" or target.database != "gdp_test" or target.query:
        pytest.fail("Use a disposable gdp_test database on 127.0.0.1 without connection options.")
    schema = f"audit_{uuid4().hex}"
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema}"},
        pool_size=12,
        max_overflow=12,
    )
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_migration_preserves_unknown_history_and_round_trips(pg_engine):
    config = Config(str(Path("apps/api/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("apps/api/alembic").resolve()))
    with pg_engine.connect() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0010_streaming_partial_previews")
        conn.execute(
            text(
                "INSERT INTO webhooks (id, provider, event_id, payload, processed_at) VALUES ('legacy', 'stripe', 'evt_legacy', '{}', now())"
            )
        )
        conn.commit()
        command.upgrade(config, "head")
        row = conn.execute(
            text(
                "SELECT state, processed_at, received_at FROM webhooks WHERE id='legacy'"
            )
        ).one()
        assert row.state == "legacy" and row.processed_at is None and row.received_at
        conn.commit()
        command.downgrade(config, "0010_streaming_partial_previews")
        command.upgrade(config, "head")
    with sessionmaker(bind=pg_engine)() as db:
        claim = WebhookReceipts().claim(db, "stripe", {"id": "evt_legacy"})
        WebhookReceipts().complete(db, claim)
        assert db.scalar(select(WebhookEvent)).state == "completed"


@pytest.mark.parametrize("starting_revision", [
    "0011_preview_slot_failures", "0011_webhooks_and_quotas",
    "0012_test_browser", "0012_merge_audit_preview_heads",
])
def test_merge_migration_upgrades_either_branch_without_losing_history(pg_engine, starting_revision):
    config = Config(str(Path("apps/api/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("apps/api/alembic").resolve()))
    with pg_engine.connect() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, starting_revision)
        conn.execute(text("INSERT INTO uploads (id, source_path, validation_status, validation_payload, created_at) "
                          "VALUES ('upload', 'original.png', 'accepted', '{}', now())"))
        conn.execute(text("INSERT INTO preview_sets (id, upload_id, selected_style, status, created_at, updated_at) "
                          "VALUES ('preview', 'upload', 'rococo_gold', 'failed', now(), now())"))
        if starting_revision in {"0011_preview_slot_failures", "0012_test_browser"}:
            conn.execute(text("UPDATE preview_sets SET failed_slot_indexes='[1]' WHERE id='preview'"))
            conn.execute(text("INSERT INTO webhooks (id, provider, event_id, payload, processed_at) "
                              "VALUES ('event', 'stripe', 'evt_before_merge', '{}', now())"))
        else:
            conn.execute(text("UPDATE uploads SET browser_id='original-browser' WHERE id='upload'"))
            conn.execute(text("INSERT INTO preview_quotas (key, used) VALUES ('upload:upload', 2)"))
            conn.execute(text("INSERT INTO webhooks (id, provider, event_id, payload, state, received_at) "
                              "VALUES ('event', 'stripe', 'evt_before_merge', '{}', 'failed', now())"))
        if starting_revision == "0012_test_browser":
            conn.execute(text("UPDATE uploads SET is_test=true WHERE id='upload'"))
            conn.execute(text("UPDATE preview_sets SET is_test=true WHERE id='preview'"))
        conn.commit()
        command.upgrade(config, "head")
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalars().all() == [
            "0014_preview_request_identity"
        ]
        failed_slots = conn.execute(text("SELECT failed_slot_indexes FROM preview_sets WHERE id='preview'")).scalar()
        event = conn.execute(text("SELECT state, processed_at, received_at FROM webhooks WHERE id='event'")).one()
        assert event.processed_at is None and event.received_at
        assert conn.execute(text("SELECT is_test FROM uploads WHERE id='upload'")).scalar() == (
            starting_revision == "0012_test_browser"
        )
        assert conn.execute(text("SELECT is_test FROM preview_sets WHERE id='preview'")).scalar() == (
            starting_revision == "0012_test_browser"
        )
        if starting_revision in {"0011_preview_slot_failures", "0012_test_browser"}:
            assert failed_slots == [1] and event.state == "legacy"
        else:
            assert failed_slots == [] and event.state == "failed"
            assert conn.execute(text("SELECT browser_id FROM uploads WHERE id='upload'")).scalar() == "original-browser"
            assert conn.execute(text("SELECT used FROM preview_quotas WHERE key='upload:upload'")).scalar() == 2


def test_request_identity_upgrade_accepts_previous_release_reservations(pg_engine):
    config = Config(str(Path("apps/api/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("apps/api/alembic").resolve()))
    # The previous release doesn't know about either request column. Its writes
    # must still work during rolling replacement and application-only rollback.
    old_insert = text(
        "INSERT INTO preview_reservations (id, upload_id, browser_id, day, counter_keys, state, created_at) "
        "VALUES (:id, 'upload', 'browser', '2026-10-28', '[\"upload:upload\"]', 'reserved', now())"
    )
    with pg_engine.connect() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "0013_merge_audit_test_browser")
        conn.execute(text("INSERT INTO uploads (id, source_path, validation_status, validation_payload, created_at) "
                          "VALUES ('upload', 'original.png', 'accepted', '{}', now())"))
        conn.execute(old_insert, {"id": "before"})
        conn.commit()
        command.upgrade(config, "head")
        conn.execute(old_insert, {"id": "after"})
        rows = conn.execute(text(
            "SELECT id, state, counter_keys, request_key, request_fingerprint FROM preview_reservations ORDER BY id"
        )).all()
        assert rows == [(name, "reserved", ["upload:upload"], None, None) for name in ("after", "before")]
        conn.commit()
        command.downgrade(config, "0013_merge_audit_test_browser")
        assert conn.execute(text("SELECT id FROM preview_reservations ORDER BY id")).scalars().all() == [
            "after", "before"
        ]


@pytest.mark.parametrize("broker_accepts", [True, False])
def test_concurrent_retries_charge_and_dispatch_one_preview_request(pg_engine, monkeypatch, broker_accepts):
    config = Config(str(Path("apps/api/alembic.ini").resolve()))
    config.set_main_option("script_location", str(Path("apps/api/alembic").resolve()))
    with pg_engine.connect() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")
    sessions = sessionmaker(bind=pg_engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "run_jobs_inline", False)
    monkeypatch.setattr(settings, "openai_preview_first_image_mode", True)
    calls = []

    def dispatch(preview_set_id, slot):
        calls.append((preview_set_id, slot))
        if not broker_accepts:
            raise RuntimeError("broker offline")

    monkeypatch.setattr(previews.render_preview_slot_task, "delay", dispatch)
    with sessions() as db:
        payload = PreviewRequest(upload_id=upload(db), style="renaissance_noble", request_id=uuid4().hex)
    start = Barrier(8, timeout=15)

    def submit(_):
        request = Request({"type": "http", "client": ("192.0.2.1", 1234), "headers": []})
        with sessions() as db:
            start.wait()
            try:
                return previews.create_previews(payload, request, db, None, "browser").preview_set_id
            except HTTPException as exc:
                return exc.status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(submit, range(8)))
    with sessions() as db:
        preview = db.scalars(select(PreviewSet)).one()
        reservation = db.scalars(select(PreviewReservation)).one()
        assert reservation.preview_set_id == preview.id
        assert calls == [(preview.id, 0)]
        if broker_accepts:
            assert results == [preview.id] * 8
            assert reservation.state == "published" and preview.status == "queued"
        else:
            assert sorted(results) == [410] * 7 + [503]
            assert reservation.state == "released" and preview.status == "failed"
        assert len(reservation.counter_keys) == 4
        assert all(db.get(PreviewQuota, key).used == int(broker_accepts) for key in reservation.counter_keys)


@pytest.mark.parametrize(
    "scope,expected", [("upload", 2), ("browser", 6), ("account", 10), ("network", 4)]
)
def test_concurrent_admissions_do_not_overspend(
    pg_engine, monkeypatch, scope, expected
):
    Base.metadata.create_all(pg_engine)
    sessions = sessionmaker(bind=pg_engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "preview_network_minute_limit", 100)
    monkeypatch.setattr(
        settings, "preview_network_daily_limit", 4 if scope == "network" else 100
    )
    with sessions() as db:
        user = User(email="concurrent@example.com")
        db.add(user)
        db.commit()
        user_id = user.id if scope == "account" else None
        uploads = [
            upload(db, f"browser-{i}" if scope == "network" else "browser")
            for i in range(20)
        ]

    def start(i):
        with sessions() as db:
            try:
                reserve(
                    db,
                    uploads[0] if scope == "upload" else uploads[i],
                    user=user_id,
                    browser=f"browser-{i}" if scope == "network" else "browser",
                )
                return True
            except HTTPException:
                db.rollback()
                return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sum(pool.map(start, range(20))) == expected


def test_concurrent_verification_counts_browser_usage_once(pg_engine, monkeypatch):
    Base.metadata.create_all(pg_engine)
    sessions = sessionmaker(bind=pg_engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "preview_network_minute_limit", 100)
    with sessions() as db:
        user = User(email="verify@example.com")
        db.add(user)
        db.commit()
        user_id = user.id
        uid = upload(db)
        reserve(db, uid)
        reserve(db, uid)

    def associate(_):
        with sessions() as db:
            PreviewQuotas().associate(db, "browser", user_id, now=NOW)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(associate, range(8)))
    with sessions() as db:
        assert db.get(PreviewQuota, f"account:{user_id}:{NOW.date()}").used == 2


def test_concurrent_webhook_claims_have_one_winner(pg_engine):
    Base.metadata.create_all(pg_engine)
    sessions = sessionmaker(bind=pg_engine)
    event = {"id": "evt_concurrent", "type": "test"}

    def claim(_):
        with sessions() as db:
            try:
                return WebhookReceipts().claim(db, "stripe", event)
            except WebhookBusy:
                return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(claim, range(8)))
    assert len([x for x in claims if x]) == 1
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(WebhookEvent)) == 1
        row = db.scalar(select(WebhookEvent))
        row.lease_until = utcnow() - timedelta(minutes=10)
        db.commit()
        assert WebhookReceipts().claim(db, "stripe", event)


def test_competing_dispatches_and_workers_render_once(pg_engine, monkeypatch):
    import io
    from PIL import Image
    from app.models import FinalRender, Order
    from app.services.final_render import FinalRenderDispatcher
    from app.services.preview import PreviewService
    from app.services.print_service import PrintService
    from test_final_render_dispatch import _paid_order

    Base.metadata.create_all(pg_engine)
    sessions = sessionmaker(bind=pg_engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "final_render_inline", False)
    calls = []
    monkeypatch.setattr(
        "app.services.final_render.render_final_task.delay",
        lambda oid: calls.append(oid),
    )
    with sessions() as db:
        order_id = _paid_order(db).id

    def dispatch(_):
        with sessions() as db:
            FinalRenderDispatcher().start_for_paid_order(db, db.get(Order, order_id))

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(dispatch, range(8)))
    assert calls == [order_id]
    rendered = []
    output = io.BytesIO()
    Image.new("RGB", (2, 2)).save(output, "JPEG")

    class Images:
        def generate_final(self, **kw):
            rendered.append(order_id)
            return output.getvalue()

    class Storage:
        def put_bytes(self, *a):
            pass

    monkeypatch.setattr(PreviewService, "_final_reference_keys", lambda *a: ["dummy"])
    monkeypatch.setattr(PreviewService, "_final_prompt", lambda *a: "dummy")
    monkeypatch.setattr(PreviewService, "send_final_ready_for_order", lambda *a: None)
    monkeypatch.setattr(
        PrintService, "start_ready_paid_prints_for_order", lambda *a: None
    )

    def render(_):
        with sessions() as db:
            PreviewService(
                storage=Storage(), image_service=Images()
            ).render_final_for_order(db, order_id)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(render, range(8)))
    assert rendered == [order_id]
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(FinalRender)) == 1


def test_competing_print_workers_submit_once(pg_engine, monkeypatch):
    from app.models import PrintOrder
    from app.services.print_service import PrintService
    from test_final_render_dispatch import _paid_order
    from types import SimpleNamespace

    Base.metadata.create_all(pg_engine)
    sessions = sessionmaker(bind=pg_engine, expire_on_commit=False)
    with sessions() as db:
        order = _paid_order(db)
        po = PrintOrder(
            order=order,
            provider="printful",
            sku="poster_8x12",
            payment_status="paid",
            recipient_json={"email": "guest@example.com"},
        )
        db.add(po)
        db.commit()
        print_id = po.id
    submitted = []

    class Provider:
        def create_order(self, **kw):
            submitted.append(kw["external_id"])
            return {"id": 42, "status": "draft"}

    monkeypatch.setattr(PrintService, "_parent_final_ready", lambda *a: True)
    monkeypatch.setattr(PrintService, "_print_source_key", lambda *a: "dummy")
    monkeypatch.setattr(PrintService, "_print_source_bytes", lambda *a: b"dummy")
    monkeypatch.setattr(PrintService, "_provider_recipient", lambda *a: {})
    monkeypatch.setattr(PrintService, "_provider_client", lambda *a: Provider())
    monkeypatch.setattr(
        PrintService, "apply_default_shipping_rate_if_needed", lambda *a: None
    )
    monkeypatch.setattr(
        PrintService, "_send_print_status_email_if_needed", lambda *a: None
    )

    def fulfill(_):
        service = PrintService(storage=SimpleNamespace(put_bytes=lambda *a: None))
        service.prepress = SimpleNamespace(render=lambda *a: b"dummy")
        with sessions() as db:
            service.fulfill_paid_print_order(db, print_id)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(fulfill, range(8)))
    assert submitted == [print_id]


@pytest.mark.parametrize("failed_slots", [[], [1], [1, 2]])
def test_concurrent_preview_settlement_preserves_failures_and_deduplicates_slots(
    pg_engine, monkeypatch, tmp_path, failed_slots
):
    from collections import Counter
    from threading import Barrier

    from app.models import PreviewImage, PreviewSet
    from app.services.openai_image import OpenAIImageError
    from app.services.preview import PreviewService
    from app.services.storage import StorageService
    from test_preview_async import _accepted_upload, _jpeg_bytes, _store_reference_assets

    Base.metadata.create_all(pg_engine)
    sessions = sessionmaker(bind=pg_engine, expire_on_commit=False)
    storage = StorageService(str(tmp_path))
    _store_reference_assets(storage)
    monkeypatch.setattr(settings, "openai_preview_first_image_mode", False)
    monkeypatch.setattr(settings, "preview_image_count", 3)
    monkeypatch.setattr("app.services.preview.OpsAlertService.send_image_generation_failure", lambda *a, **kw: None)
    with sessions() as db:
        preview = PreviewSet(upload=_accepted_upload(db), selected_style="rococo_gold", status="queued")
        db.add(preview)
        db.commit()
        preview_id = preview.id
    barrier = Barrier(3, timeout=15)
    generated = []
    image = _jpeg_bytes(size=(512, 768))
    errors = []
    render_error_message = PreviewService._render_error_message

    def record_error(self, error):
        errors.append(repr(error))
        return render_error_message(self, error)

    monkeypatch.setattr(PreviewService, "_render_error_message", record_error)

    class Images:
        def generate_preview_slot(self, *, slot_index, **kwargs):
            generated.append(slot_index)
            barrier.wait()
            if slot_index in failed_slots:
                raise OpenAIImageError("simulated rejected slot")
            return image

    def render(slot):
        with sessions() as db:
            PreviewService(storage=storage, image_service=Images()).render_preview_slot(
                db, preview_id, slot_index=slot,
            )

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(render, [0, 1, 2, 0]))
    assert Counter(generated) == {0: 1, 1: 1, 2: 1}
    with sessions() as db:
        preview = db.get(PreviewSet, preview_id)
        assert preview.failed_slot_indexes == failed_slots, errors
        assert preview.status == ("failed" if failed_slots else "ready")
        ready_slots = set(db.scalars(select(PreviewImage.slot_index).where(PreviewImage.preview_set_id == preview_id)))
        assert ready_slots == {0, 1, 2} - set(failed_slots)
