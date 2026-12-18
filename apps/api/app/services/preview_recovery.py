"""Restore interrupted preview deliveries while the deployment has stopped every worker.

Uses the locked Kombu Redis transport to atomically move the original delivery,
preserving task identity and avoiding the normal one-hour visibility wait.
Never run concurrently with workers; the deployment script enforces that boundary.
"""
from __future__ import annotations

import base64
import json

from app.config import settings
from app.database import SessionLocal
from app.models import PreviewSet
from app.services.openai_limiter import OpenAIPreviewConcurrencyLimiter

RECOVERY_SET = "preview:deployment_recovery"


def preview_job(message: dict) -> tuple[str, int | None] | None:
    task = message.get("headers", {}).get("task")
    if task not in {"render_preview_slot", "render_previews"}:
        return None
    if message.get("content-type") != "application/json":
        raise ValueError("Preview recovery requires JSON task messages")
    body = message["body"]
    if message.get("properties", {}).get("body_encoding") == "base64":
        body = base64.b64decode(body, validate=True)
    args, kwargs, _ = json.loads(body)
    if kwargs or len(args) != (2 if task == "render_preview_slot" else 1):
        raise ValueError("Unexpected preview task arguments")
    preview_id = args[0]
    slot = args[1] if task == "render_preview_slot" else None
    if not isinstance(preview_id, str) or not preview_id.startswith("ps_"):
        raise ValueError("Invalid preview identifier")
    if task == "render_preview_slot" and (type(slot) is not int or not 0 <= slot < settings.preview_image_count):
        raise ValueError("Invalid preview slot")
    return preview_id, slot


def recover_preview_deliveries(celery_app, session_factory=SessionLocal) -> dict[str, int]:
    # Additional safeguard. The caller must also establish that the single Compose
    # worker is stopped; a missing ping alone is not proof that a worker is dead.
    if celery_app.control.ping(timeout=2):
        raise RuntimeError("Stop all workers before recovering preview deliveries")
    recovered = repaired = 0
    affected = set()
    with celery_app.connection() as connection:
        if connection.transport.driver_type != "redis":
            raise RuntimeError("Preview recovery requires the Redis broker")
        with connection.channel() as channel:
            deliveries = []
            for tag, raw in channel.client.hgetall(channel.unacked_key).items():
                job = preview_job(json.loads(raw)[0])
                if job:
                    deliveries.append((tag, job))
            affected = {value.decode() for value in channel.client.smembers(RECOVERY_SET)}
            affected.update(job[0] for _, job in deliveries)
            if affected:
                # Survive an interruption of recovery itself, including the gap
                # between restoring a parent and repairing its sibling dispatch.
                channel.client.sadd(RECOVERY_SET, *affected)
            for tag, (preview_id, _) in deliveries:
                channel.qos.restore_by_tag(tag)
                affected.add(preview_id)
                recovered += 1

            # A worker can die between marking sibling dispatch and publishing all
            # siblings. Reconcile only sets with an interrupted delivery, and only
            # missing slots. Existing ready/rejected slots and queued tasks stay put.
            queued = set()
            queue = celery_app.conf.task_default_queue
            for priority in channel.priority_steps:
                for raw in channel.client.lrange(channel._q_for_pri(queue, priority), 0, -1):
                    job = preview_job(json.loads(raw))
                    if job:
                        queued.add(job)
            with session_factory() as db:
                for preview_id in affected:
                    preview = db.get(PreviewSet, preview_id)
                    if (preview is None or preview.status not in {"queued", "rendering"}
                            or (preview_id, None) in queued):
                        continue
                    if settings.openai_preview_first_image_mode and preview.remaining_slots_dispatched_at is None:
                        continue  # The restored first-slot task will dispatch siblings.
                    settled = set(preview.failed_slot_indexes) | {
                        image.slot_index for image in preview.images if image.render_status == "ready"
                    }
                    for slot in range(settings.preview_image_count):
                        if slot not in settled and (preview_id, slot) not in queued:
                            celery_app.send_task("render_preview_slot", args=[preview_id, slot])
                            queued.add((preview_id, slot))
                            repaired += 1
            # No worker is alive, so remaining preview semaphore entries are stale.
            channel.client.delete(OpenAIPreviewConcurrencyLimiter.KEY)
            if affected:
                channel.client.srem(RECOVERY_SET, *affected)
    return {"restored_deliveries": recovered, "repaired_sibling_deliveries": repaired}


if __name__ == "__main__":
    from app.tasks import celery_app

    print(json.dumps(recover_preview_deliveries(celery_app)))
