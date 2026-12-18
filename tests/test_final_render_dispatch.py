from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.services.final_render as final_render
from app.models import Base, Order, PreviewImage, PreviewSet, Upload, User
from app.services.final_render import FinalRenderDispatcher


def _session_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _paid_order(db) -> Order:
    user = User(email="person@example.com")
    upload = Upload(
        source_path="uploads/original.jpg",
        normalized_path="uploads/normalized.jpg",
        face_crop_path="uploads/face-crop.jpg",
        validation_status="accepted",
        validation_payload={},
    )
    preview_set = PreviewSet(upload=upload, selected_style="renaissance_noble", presentation="neutral")
    preview_image = PreviewImage(
        preview_set=preview_set,
        style_key="renaissance_noble",
        slot_index=0,
        image_path="previews/source.jpg",
        watermarked_path="previews/watermarked.jpg",
        selected=True,
    )
    order = Order(
        user=user,
        upload=upload,
        preview_image=preview_image,
        product_type="digital",
        payment_status="paid",
        render_status="not_started",
    )
    db.add_all([user, upload, preview_set, preview_image, order])
    db.commit()
    return order


def test_paid_final_render_is_queued_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    queued_order_ids: list[str] = []

    monkeypatch.setattr(final_render.settings, "final_render_inline", False)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda order_id: queued_order_ids.append(order_id)),
    )

    with Session() as db:
        order = _paid_order(db)
        FinalRenderDispatcher().start_for_paid_order(db, order)

        assert queued_order_ids == [order.id]
        assert db.get(Order, order.id).render_status == "queued"


def test_checkout_starts_speculative_final_render_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    queued_order_ids: list[str] = []
    cleanup_calls: list[dict] = []

    monkeypatch.setattr(final_render.settings, "speculative_final_render_enabled", True)
    monkeypatch.setattr(final_render.settings, "speculative_final_ttl_seconds", 1800)
    monkeypatch.setattr(final_render.settings, "final_render_inline", False)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda order_id: queued_order_ids.append(order_id)),
    )
    monkeypatch.setattr(
        final_render,
        "cleanup_unpaid_speculative_final_task",
        SimpleNamespace(apply_async=lambda **kwargs: cleanup_calls.append(kwargs)),
    )

    with Session() as db:
        order = _paid_order(db)
        order.payment_status = "pending"
        db.commit()

        FinalRenderDispatcher().start_for_checkout(db, order)

        reloaded = db.get(Order, order.id)
        assert queued_order_ids == [order.id]
        assert cleanup_calls == [{"args": [order.id], "countdown": 1800}]
        assert reloaded.render_status == "queued"
        assert reloaded.speculative_render_expires_at is not None
        assert reloaded.speculative_render_expires_at.replace(tzinfo=UTC) > datetime.now(UTC)


def test_checkout_does_not_start_speculative_final_render_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    queued_order_ids: list[str] = []

    monkeypatch.setattr(final_render.settings, "speculative_final_render_enabled", False)
    monkeypatch.setattr(final_render.settings, "final_render_inline", False)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda order_id: queued_order_ids.append(order_id)),
    )

    with Session() as db:
        order = _paid_order(db)
        order.payment_status = "pending"
        db.commit()

        FinalRenderDispatcher().start_for_checkout(db, order)

        reloaded = db.get(Order, order.id)
        assert queued_order_ids == []
        assert reloaded.render_status == "not_started"
        assert reloaded.speculative_render_expires_at is None


def test_inline_checkout_defers_final_render_until_payment(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()

    class InlinePreviewService:
        def render_final_for_order(self, db, order_id: str) -> None:
            pytest.fail(f"unpaid checkout should not render inline final for {order_id}")

    monkeypatch.setattr(final_render.settings, "speculative_final_render_enabled", True)
    monkeypatch.setattr(final_render.settings, "final_render_inline", True)
    monkeypatch.setattr(final_render, "PreviewService", InlinePreviewService)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda _order_id: pytest.fail("inline checkout should not queue speculative final")),
    )
    monkeypatch.setattr(
        final_render,
        "cleanup_unpaid_speculative_final_task",
        SimpleNamespace(apply_async=lambda **_kwargs: pytest.fail("no speculative final should need cleanup")),
    )

    with Session() as db:
        order = _paid_order(db)
        order.payment_status = "pending"
        db.commit()

        FinalRenderDispatcher().start_for_checkout(db, order)

        reloaded = db.get(Order, order.id)
        assert reloaded.render_status == "not_started"
        assert reloaded.speculative_render_expires_at is None


def test_final_render_inline_is_explicit_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    rendered_order_ids: list[str] = []

    class InlinePreviewService:
        def render_final_for_order(self, db, order_id: str) -> None:
            rendered_order_ids.append(order_id)
            order = db.get(Order, order_id)
            order.render_status = "rendered"
            db.commit()

    monkeypatch.setattr(final_render.settings, "final_render_inline", True)
    monkeypatch.setattr(final_render, "PreviewService", InlinePreviewService)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda _order_id: pytest.fail("final render should not be queued in inline mode")),
    )

    with Session() as db:
        order = _paid_order(db)
        FinalRenderDispatcher().start_for_paid_order(db, order)

        assert rendered_order_ids == [order.id]
        assert db.get(Order, order.id).render_status == "rendered"


def test_inline_paid_final_render_bypasses_queued_speculative_task(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    rendered_order_ids: list[str] = []

    class InlinePreviewService:
        def render_final_for_order(self, db, order_id: str) -> None:
            rendered_order_ids.append(order_id)
            order = db.get(Order, order_id)
            order.render_status = "rendered"
            order.speculative_render_expires_at = None
            db.commit()

    monkeypatch.setattr(final_render.settings, "final_render_inline", True)
    monkeypatch.setattr(final_render, "PreviewService", InlinePreviewService)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda _order_id: pytest.fail("final render should not be queued in inline mode")),
    )

    with Session() as db:
        order = _paid_order(db)
        order.render_status = "queued"
        order.speculative_render_expires_at = datetime.now(UTC) + timedelta(minutes=30)
        db.commit()

        FinalRenderDispatcher().start_for_paid_order(db, order)

        reloaded = db.get(Order, order.id)
        assert rendered_order_ids == [order.id]
        assert reloaded.render_status == "rendered"
        assert reloaded.speculative_render_expires_at is None


def test_inline_paid_final_render_does_not_duplicate_recent_active_render(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()

    class InlinePreviewService:
        def render_final_for_order(self, db, order_id: str) -> None:
            pytest.fail(f"active final render should not be duplicated for {order_id}")

    monkeypatch.setattr(final_render.settings, "final_render_inline", True)
    monkeypatch.setattr(final_render, "PreviewService", InlinePreviewService)

    with Session() as db:
        order = _paid_order(db)
        order.render_status = "rendering"
        order.updated_at = datetime.now(UTC)
        db.commit()

        FinalRenderDispatcher().start_for_paid_order(db, order)

        assert db.get(Order, order.id).render_status == "rendering"


def test_paid_final_render_is_not_requeued_while_recently_active(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    queued_order_ids: list[str] = []

    monkeypatch.setattr(final_render.settings, "final_render_inline", False)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda order_id: queued_order_ids.append(order_id)),
    )

    with Session() as db:
        order = _paid_order(db)
        order.render_status = "rendering"
        order.updated_at = datetime.now(UTC)
        db.commit()

        FinalRenderDispatcher().start_for_paid_order(db, order)

        assert queued_order_ids == []
        assert db.get(Order, order.id).render_status == "rendering"


def test_paid_final_render_is_requeued_when_active_render_is_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    Session = _session_factory()
    queued_order_ids: list[str] = []
    metric_events: list[dict[str, object]] = []

    monkeypatch.setattr(final_render.settings, "final_render_inline", False)
    monkeypatch.setattr(
        final_render,
        "render_final_task",
        SimpleNamespace(delay=lambda order_id: queued_order_ids.append(order_id)),
    )
    monkeypatch.setattr(
        final_render,
        "metric_event",
        lambda _db, event_name, **kwargs: metric_events.append({"event_name": event_name, **kwargs}),
    )

    with Session() as db:
        order = _paid_order(db)
        order.render_status = "rendering"
        order.updated_at = datetime.now(UTC) - final_render.PAID_RENDER_STALE_AFTER - timedelta(seconds=1)
        db.commit()

        FinalRenderDispatcher().start_for_paid_order(db, order)

        reloaded = db.get(Order, order.id)
        assert queued_order_ids == [order.id]
        assert reloaded.render_status == "queued"
        assert reloaded.speculative_render_expires_at is None

    assert metric_events == [
        {
            "event_name": "final_render_requeued_stale",
            "entity_type": "order",
            "entity_id": order.id,
            "payload": {"render_status": "rendering"},
        }
    ]


def test_celery_requeues_lost_worker_tasks() -> None:
    assert final_render.render_final_task.name == "render_final"
    assert final_render.cleanup_unpaid_speculative_final_task.name == "cleanup_unpaid_speculative_final"
    assert final_render.render_final_task.app.conf.task_acks_late is True
    assert final_render.render_final_task.app.conf.task_reject_on_worker_lost is True
    assert final_render.render_final_task.app.conf.worker_prefetch_multiplier == 1
