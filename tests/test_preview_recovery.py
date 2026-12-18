from __future__ import annotations

import base64
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, PreviewImage, PreviewSet, Upload
from app.services.openai_limiter import OpenAIPreviewConcurrencyLimiter
from app.services.preview import PreviewService
from app.services.preview_recovery import RECOVERY_SET, preview_job, recover_preview_deliveries


def message(task="render_preview_slot", args=None):
    return {"headers": {"task": task, "id": "original-task-id"}, "content-type": "application/json",
            "properties": {"body_encoding": "base64"},
            "body": base64.b64encode(json.dumps([args or ["ps_recovery", 0], {}, {}]).encode()).decode()}


class Broker:
    def __init__(self):
        self.unacked = {}
        self.queued = []
        self.journal = set()
        self.limiter_cleared = False
        self.sent = []
        self.running = False
        self.fail_send = False
        channel = SimpleNamespace(
            client=self, unacked_key="unacked", priority_steps=[0], _q_for_pri=lambda *_: "celery",
            qos=SimpleNamespace(restore_by_tag=self.restore),
        )
        self.connection = lambda: nullcontext(SimpleNamespace(
            transport=SimpleNamespace(driver_type="redis"), channel=lambda: nullcontext(channel),
        ))
        self.control = SimpleNamespace(ping=lambda **_: [{"worker": "pong"}] if self.running else [])
        self.conf = SimpleNamespace(task_default_queue="celery")

    def hgetall(self, _):
        return self.unacked.copy()

    def smembers(self, key):
        assert key == RECOVERY_SET
        return {value.encode() for value in self.journal}

    def sadd(self, _, *values):
        self.journal.update(values)

    def srem(self, _, *values):
        self.journal.difference_update(values)

    def lrange(self, *_):
        return self.queued.copy()

    def delete(self, key):
        assert key == OpenAIPreviewConcurrencyLimiter.KEY
        self.limiter_cleared = True

    def restore(self, tag):
        self.queued.append(json.dumps(json.loads(self.unacked.pop(tag))[0]))

    def send_task(self, task, args):
        if self.fail_send:
            raise ConnectionError("test broker unavailable")
        self.sent.append((task, args))
        self.queued.append(json.dumps(message(task, args)))


@pytest.fixture
def session_factory():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        upload = Upload(source_path="original.jpg", normalized_path="reference.png", face_crop_path="reference.png",
                        validation_status="accepted", validation_payload={})
        db.add(PreviewSet(id="ps_recovery", upload=upload, selected_style="rococo_gold", status="rendering"))
        db.commit()
    yield factory
    engine.dispose()


@pytest.mark.parametrize("task,args,expected", [
    ("render_preview_slot", ["ps_recovery", 2], ("ps_recovery", 2)),
    ("render_previews", ["ps_recovery"], ("ps_recovery", None)),
    ("render_final", ["ord_test"], None),
])
def test_only_preview_tasks_are_recovered(task, args, expected):
    assert preview_job(message(task, args)) == expected


@pytest.mark.parametrize("args", [["bad", 0], ["ps_recovery", -1], ["ps_recovery", 3],
                                  ["ps_recovery", True], ["ps_recovery", "0"], ["ps_recovery", None],
                                  ["ps_recovery"]])
def test_malformed_preview_delivery_fails_closed(args):
    with pytest.raises(ValueError):
        preview_job(message(args=args))


def test_restores_original_delivery_once_without_touching_other_tasks(session_factory):
    broker = Broker()
    original = message()
    broker.unacked = {b"preview": json.dumps([original, "", "celery"]),
                      b"final": json.dumps([message("render_final", ["ord_test"]), "", "celery"])}
    assert recover_preview_deliveries(broker, session_factory) == {
        "restored_deliveries": 1, "repaired_sibling_deliveries": 0,
    }
    assert json.loads(broker.queued[0]) == original
    assert list(broker.unacked) == [b"final"] and broker.limiter_cleared
    assert not broker.journal and not broker.sent
    assert recover_preview_deliveries(broker, session_factory)["restored_deliveries"] == 0
    assert len(broker.queued) == 1


def test_repairs_interrupted_sibling_dispatch_and_survives_recovery_restart(session_factory):
    broker = Broker()
    broker.unacked[b"parent"] = json.dumps([message(), "", "celery"])
    broker.queued.append(json.dumps(message(args=["ps_recovery", 1])))
    with session_factory() as db:
        preview = db.get(PreviewSet, "ps_recovery")
        preview.remaining_slots_dispatched_at = datetime.now(UTC)
        db.add(PreviewImage(preview_set=preview, style_key="rococo_gold", slot_index=0,
                            image_path="ready.jpg", watermarked_path="ready-watermarked.jpg", selected=True))
        db.commit()
    broker.fail_send = True
    with pytest.raises(ConnectionError):
        recover_preview_deliveries(broker, session_factory)
    assert broker.journal == {"ps_recovery"}
    assert len(broker.queued) == 2 and not broker.unacked
    broker.fail_send = False
    assert recover_preview_deliveries(broker, session_factory)["repaired_sibling_deliveries"] == 1
    assert broker.sent == [("render_preview_slot", ["ps_recovery", 2])]
    assert not broker.journal
    with session_factory() as db:
        assert db.get(PreviewSet, "ps_recovery").images[0].selected


@pytest.mark.parametrize("status,failed", [("rendering", [1]), ("failed", [0])])
def test_recovery_never_rerolls_rejected_or_terminal_slots(session_factory, status, failed):
    with session_factory() as db:
        preview = db.get(PreviewSet, "ps_recovery")
        preview.status = status
        preview.failed_slot_indexes = failed
        db.commit()
        service = PreviewService(image_service=SimpleNamespace(
            generate_preview_slot=lambda **_: pytest.fail("Settled rejection must not generate again"),
        ))
        result = service.render_preview_slot(db, preview.id, failed[0])
        assert result.failed_slot_indexes == failed and result.status == status


def test_recovery_refuses_live_worker_before_queue_or_limiter_mutation(session_factory):
    broker = Broker()
    broker.running = True
    broker.unacked[b"preview"] = json.dumps([message(), "", "celery"])
    with pytest.raises(RuntimeError, match="Stop all workers"):
        recover_preview_deliveries(broker, session_factory)
    assert broker.unacked and not broker.queued and not broker.limiter_cleared


def test_recovery_does_not_dispatch_siblings_for_rejected_set(session_factory):
    broker = Broker()
    broker.unacked[b"preview"] = json.dumps([message(), "", "celery"])
    with session_factory() as db:
        preview = db.get(PreviewSet, "ps_recovery")
        preview.status = "failed"
        preview.failed_slot_indexes = [0]
        db.commit()
    recover_preview_deliveries(broker, session_factory)
    assert not broker.sent
