from __future__ import annotations

from celery import Celery

from app.config import settings
from app.database import SessionLocal
from app.services.preview import PreviewService
from app.services.print_service import PrintService

celery_app = Celery("dog_portrait", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
)


@celery_app.task(name="render_previews")
def render_previews_task(preview_set_id: str) -> str:
    with SessionLocal() as db:
        PreviewService().render_previews(db, preview_set_id)
    return preview_set_id


@celery_app.task(name="render_preview_slot")
def render_preview_slot_task(preview_set_id: str, slot_index: int) -> str:
    with SessionLocal() as db:
        PreviewService().render_preview_slot(db, preview_set_id, slot_index)
    return preview_set_id


@celery_app.task(name="render_final")
def render_final_task(order_id: str) -> str:
    with SessionLocal() as db:
        PreviewService().render_final_for_order(db, order_id)
    return order_id


@celery_app.task(name="cleanup_unpaid_speculative_final")
def cleanup_unpaid_speculative_final_task(order_id: str) -> str:
    with SessionLocal() as db:
        PreviewService().cleanup_unpaid_speculative_final(db, order_id)
    return order_id


@celery_app.task(name="submit_print_order")
def submit_print_order_task(print_order_id: str) -> str:
    with SessionLocal() as db:
        PrintService().fulfill_paid_print_order(db, print_order_id)
    return print_order_id
