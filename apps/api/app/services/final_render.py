from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Order
from app.observability import metric_event
from app.services.preview import PreviewService
from app.services.serialization import serialized_entity
from app.tasks import cleanup_unpaid_speculative_final_task, render_final_task

ACTIVE_RENDER_STATUSES = {"queued", "rendering"}
PAID_RENDER_STALE_AFTER = timedelta(minutes=15)


class FinalRenderDispatcher:
    def start_for_checkout(self, db: Session, order: Order) -> None:
        if order.payment_status == "paid":
            self.start_for_paid_order(db, order)
            return
        self.start_speculative_for_order(db, order)

    @serialized_entity("dispatch-final", Order)
    def start_for_paid_order(self, db: Session, order: Order) -> None:
        if order.payment_status != "paid":
            return
        if order.final_render is not None:
            PreviewService().send_final_ready_for_order(db, order)
            return
        if settings.final_render_inline:
            if order.render_status == "rendering" and not self._paid_render_needs_recovery(order):
                return
            if order.speculative_render_expires_at is not None:
                order.speculative_render_expires_at = None
                db.commit()
            PreviewService().render_final_for_order(db, order.id)
            return
        if order.render_status in ACTIVE_RENDER_STATUSES and not self._paid_render_needs_recovery(order):
            return
        if order.render_status in ACTIVE_RENDER_STATUSES:
            metric_event(
                db,
                "final_render_requeued_stale",
                entity_type="order",
                entity_id=order.id,
                payload={"render_status": order.render_status},
            )

        order.render_status = "dispatching"
        order.speculative_render_expires_at = None
        db.commit()
        try:
            render_final_task.delay(order.id)
        except Exception:
            db.execute(update(Order).where(Order.id == order.id, Order.render_status == "dispatching")
                       .values(render_status="not_started"))
            db.commit()
            raise
        db.execute(update(Order).where(Order.id == order.id, Order.render_status == "dispatching")
                   .values(render_status="queued"))
        db.commit()

    @serialized_entity("dispatch-final", Order)
    def start_speculative_for_order(self, db: Session, order: Order) -> None:
        if not settings.speculative_final_render_enabled:
            return
        if order.payment_status == "paid" or order.product_type not in {"digital", "print_package"}:
            return
        if order.final_render is not None or order.render_status in ACTIVE_RENDER_STATUSES:
            return
        if settings.final_render_inline:
            return
        order.render_status = "dispatching"
        order.speculative_render_expires_at = datetime.now(UTC) + timedelta(
            seconds=settings.speculative_final_ttl_seconds
        )
        db.commit()
        try:
            render_final_task.delay(order.id)
        except Exception:
            db.execute(update(Order).where(Order.id == order.id, Order.render_status == "dispatching")
                       .values(render_status="not_started", speculative_render_expires_at=None))
            db.commit()
            raise
        db.execute(update(Order).where(Order.id == order.id, Order.render_status == "dispatching")
                   .values(render_status="queued"))
        db.commit()
        cleanup_unpaid_speculative_final_task.apply_async(
            args=[order.id],
            countdown=settings.speculative_final_ttl_seconds,
        )

    @staticmethod
    def _paid_render_needs_recovery(order: Order) -> bool:
        updated_at = order.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        return updated_at <= datetime.now(UTC) - PAID_RENDER_STALE_AFTER
