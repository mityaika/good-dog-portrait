"""Opt-in local integration test. Requires dedicated disposable Redis/PostgreSQL.

Run with the isolated compose.preview-recovery.yml test stack.
Never point these tests at a shared or production database/broker.
"""
from __future__ import annotations

import io
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest
import redis
from PIL import Image
from sqlalchemy.engine import make_url

from app.config import settings
from app.database import SessionLocal, engine
from app.models import Base, PreviewSet, Upload
from app.services.openai_limiter import OpenAIPreviewConcurrencyLimiter
from app.services.preview import PreviewService
from app.services.preview_recovery import recover_preview_deliveries
from app.services.reference_preparation import REFERENCE_POLICY
from app.services.storage import StorageService
from app.tasks import celery_app, render_preview_slot_task

pytestmark = pytest.mark.skipif(os.environ.get("TEST_PREVIEW_WORKER_RECOVERY") != "1",
                                reason="requires isolated Redis/PostgreSQL and Linux worker processes")


def wait_for(predicate, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for local worker test state")


@pytest.fixture
def harness(tmp_path):
    assert settings.app_env == "test" and not settings.openai_api_key
    assert settings.redis_url.startswith("redis://recovery-redis:")
    database = make_url(settings.postgres_url)
    assert database.host == "recovery-postgres" and database.database == "recovery"
    assert not settings.s3_access_key and not settings.s3_secret_key
    Base.metadata.create_all(engine)
    client = redis.Redis.from_url(settings.redis_url)
    # This host exists only in the isolated test Compose network.
    client.flushdb()
    workers = []
    logs = []

    def start():
        env = {**os.environ, "PYTHONPATH": f"{Path(__file__).parent}:{Path(__file__).parents[2] / 'apps/api'}"}
        log = (tmp_path / f"worker-{len(workers)}.log").open("w")
        logs.append(log)
        process = subprocess.Popen([
            "celery", "-A", "preview_worker_fixture:celery_app", "worker", "--concurrency=1",
            "--loglevel=INFO", "--without-gossip", "--without-mingle", "--without-heartbeat",
        ], env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        workers.append(process)
        wait_for(lambda: celery_app.control.ping(timeout=0.2))
        return process

    def create():
        output = io.BytesIO()
        Image.new("RGB", (900, 1200), (60, 40, 30)).save(output, format="PNG")
        path = "test/reference.png"
        StorageService().put_bytes(path, output.getvalue())
        with SessionLocal() as db:
            upload = Upload(source_path=path, normalized_path=path, face_crop_path=path,
                            validation_status="accepted", validation_payload={"reference_policy": REFERENCE_POLICY})
            db.add(upload)
            db.commit()
            return PreviewService().create_preview_set(db, upload_id=upload.id, style_key="rococo_gold",
                                                       render_inline=False).id

    def state(preview_id):
        with SessionLocal() as db:
            preview = db.get(PreviewSet, preview_id)
            return preview.status, [(image.slot_index, image.selected, image.render_status) for image in preview.images]

    yield client, start, create, state
    for process in workers:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
    for log in logs:
        log.close()


@pytest.mark.parametrize("slot,reject", [(0, False), (1, False), (0, True)])
def test_killed_worker_recovers_original_job_and_keeps_completed_slots(harness, slot, reject):
    client, start, create, state = harness
    preview_id = create()
    key = f"{preview_id}:{slot}"
    client.set(f"test:hold:{key}", "1")
    worker = start()
    render_preview_slot_task.delay(preview_id, 0)
    wait_for(lambda: client.exists(f"test:started:{key}"))
    with pytest.raises(RuntimeError, match="Stop all workers"):
        recover_preview_deliveries(celery_app)
    if slot == 1:
        with SessionLocal() as db:
            image = db.get(PreviewSet, preview_id).images[0]
            PreviewService().select_image(db, image.id)
    os.killpg(worker.pid, signal.SIGKILL)
    worker.wait(timeout=10)
    assert client.hlen("unacked") == 1
    assert client.zcard(OpenAIPreviewConcurrencyLimiter.KEY) == 1
    result = recover_preview_deliveries(celery_app)
    assert result["restored_deliveries"] == 1
    assert client.zcard(OpenAIPreviewConcurrencyLimiter.KEY) == 0
    assert recover_preview_deliveries(celery_app)["restored_deliveries"] == 0
    client.delete(f"test:hold:{key}")
    if reject:
        client.set(f"test:reject:{key}", "1")
    start()
    if reject:
        wait_for(lambda: state(preview_id)[0] == "failed")
        assert not state(preview_id)[1]
        assert int(client.get(f"test:calls:{key}")) == 2
        render_preview_slot_task.delay(preview_id, slot).get(timeout=10)
        assert int(client.get(f"test:calls:{key}")) == 2
        return
    wait_for(lambda: state(preview_id)[0] == "ready")
    status, images = state(preview_id)
    assert status == "ready" and len(images) == 3
    assert all(render_status == "ready" for _, _, render_status in images)
    if slot == 1:
        assert next(selected for index, selected, _ in images if index == 0)
    for index in range(3):
        assert int(client.get(f"test:calls:{preview_id}:{index}")) == (2 if index == slot else 1)
        assert client.lrange(f"test:checks:{preview_id}:{index}", 0, -1) == [
            b"artwork_human_inspection", b"artwork_verification",
        ]
    wait_for(lambda: client.hlen("unacked") == 0)


def test_warm_shutdown_waits_for_active_preview_and_new_worker_finishes_siblings(harness):
    client, start, create, state = harness
    preview_id = create()
    key = f"{preview_id}:0"
    client.set(f"test:hold:{key}", "1")
    worker = start()
    render_preview_slot_task.delay(preview_id, 0)
    wait_for(lambda: client.exists(f"test:started:{key}"))
    worker.send_signal(signal.SIGTERM)
    time.sleep(11)  # Longer than Docker's former 10-second shutdown window.
    assert worker.poll() is None and not state(preview_id)[1]
    client.delete(f"test:hold:{key}")
    worker.wait(timeout=30)
    assert worker.returncode == 0
    recover_preview_deliveries(celery_app)
    start()
    wait_for(lambda: state(preview_id)[0] == "ready")
    assert all(int(client.get(f"test:calls:{preview_id}:{index}")) == 1 for index in range(3))
