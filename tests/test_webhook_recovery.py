from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.database import get_db
from app.main import app
from app.models import Order, PrintOrder, WebhookEvent, utcnow
from app.services.final_render import FinalRenderDispatcher
from app.services.print_service import PrintService
from app.services.webhook_receipts import WebhookBusy, WebhookReceipts, event_key
from test_checkout_routes import _preview_fixture, _session_factory


def test_receipts_reclaim_failures_abandoned_and_legacy_but_not_active_or_completed():
    with _session_factory()() as db:
        service = WebhookReceipts()
        event = {"id": "evt_one", "type": "example"}
        claim = service.claim(db, "stripe", event)
        with pytest.raises(WebhookBusy):
            service.claim(db, "stripe", event)
        service.fail(db, claim, RuntimeError("dummy-credential"))
        row = db.scalar(select(WebhookEvent))
        assert row.state == "failed" and row.processed_at is None
        assert row.error_code == "processing_error"
        second = service.claim(db, "stripe", event)
        assert second != claim
        row.lease_until = utcnow() - timedelta(seconds=1)
        db.commit()
        third = service.claim(db, "stripe", event)
        assert third != second
        with pytest.raises(WebhookBusy):
            service.complete(db, second)
        service.complete(db, third)
        assert service.claim(db, "stripe", event) is None
        db.refresh(row)
        assert row.attempts == 3 and row.processed_at
        row.state = "legacy"
        row.processed_at = None
        db.commit()
        assert service.claim(db, "stripe", event)


def test_printful_canonical_identity_ignores_delivery_attempts():
    event = {
        "type": "package_shipped",
        "created": 123,
        "store": 42,
        "data": {"order": {"id": 7}, "shipment": {"id": 8}},
        "retries": 0,
    }
    assert event_key("printful", event) == event_key(
        "printful", {**event, "retries": 2}
    )
    for key, value in [
        ("type", "order_updated"),
        ("created", 124),
        ("store", 43),
        ("data", {"order": {"id": 9}}),
    ]:
        assert event_key("printful", event) != event_key(
            "printful", {**event, key: value}
        )


def test_printful_distinct_shipments_redeliver_and_duplicate_noops(monkeypatch):
    monkeypatch.setattr(settings, "printful_webhook_secret", None)
    monkeypatch.setattr(settings, "print_provider", "disabled")
    monkeypatch.setattr(
        PrintService, "_send_print_status_email_if_needed", lambda *a: None
    )
    with _session_factory()() as db:
        preview = _preview_fixture(db)
        order = Order(
            product_type="digital",
            upload=preview.preview_set.upload,
            preview_image=preview,
        )
        prints = [
            PrintOrder(
                order=order,
                provider="printful",
                provider_order_id=str(i),
                sku="poster_8x12",
                payment_status="paid",
                status="submitted",
            )
            for i in (1, 2)
        ]
        db.add_all(prints)
        db.commit()
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app)
            for i, po in enumerate(prints, 1):
                event = {
                    "type": "package_shipped",
                    "created": 123,
                    "store": 1,
                    "retries": 0,
                    "data": {
                        "order": {"id": i, "status": "fulfilled"},
                        "shipment": {
                            "id": i * 10,
                            "tracking_number": f"track-{i}",
                            "tracking_url": f"https://carrier.example/{i}",
                        },
                    },
                }
                if i == 2:
                    original = PrintService.sync_printful_event

                    def fail(*a):
                        raise RuntimeError("simulated database failure")

                    monkeypatch.setattr(PrintService, "sync_printful_event", fail)
                    assert (
                        client.post("/api/webhooks/printful", json=event).status_code
                        == 503
                    )
                    monkeypatch.setattr(PrintService, "sync_printful_event", original)
                assert client.post("/api/webhooks/printful", json=event).json() == {
                    "status": "processed"
                }
                assert client.post(
                    "/api/webhooks/printful", json={**event, "retries": 1}
                ).json() == {"status": "duplicate"}
                db.refresh(po)
                assert po.status == "shipped"
                assert po.tracking_json["number"] == f"track-{i}"
        finally:
            app.dependency_overrides.clear()


def test_final_dispatch_publication_failure_is_immediately_retryable(monkeypatch):
    monkeypatch.setattr(settings, "final_render_inline", False)
    with _session_factory()() as db:
        preview = _preview_fixture(db)
        order = Order(
            product_type="digital",
            upload=preview.preview_set.upload,
            preview_image=preview,
            payment_status="paid",
        )
        db.add(order)
        db.commit()

        def fail(*a):
            raise RuntimeError("broker unavailable")

        monkeypatch.setattr("app.services.final_render.render_final_task.delay", fail)
        with pytest.raises(RuntimeError):
            FinalRenderDispatcher().start_for_paid_order(db, order)
        assert order.render_status == "not_started"
        calls = []
        monkeypatch.setattr(
            "app.services.final_render.render_final_task.delay",
            lambda oid: calls.append(oid),
        )
        FinalRenderDispatcher().start_for_paid_order(db, order)
        FinalRenderDispatcher().start_for_paid_order(db, order)
        assert calls == [order.id]


def test_abandoned_dispatch_is_not_mistaken_for_published_work(monkeypatch):
    monkeypatch.setattr(settings, "final_render_inline", False)
    calls = []
    monkeypatch.setattr("app.services.final_render.render_final_task.delay", lambda oid: calls.append(oid))
    with _session_factory()() as db:
        preview = _preview_fixture(db)
        order = Order(product_type="digital", upload=preview.preview_set.upload, preview_image=preview,
                      payment_status="paid", render_status="dispatching")
        db.add(order)
        db.commit()
        FinalRenderDispatcher().start_for_paid_order(db, order)
        assert calls == [order.id]
        assert order.render_status == "queued"
