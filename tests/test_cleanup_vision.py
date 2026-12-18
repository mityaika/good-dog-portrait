from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from app.config import settings
from app.services.cleanup_types import CleanupUnavailable, PhotoAssessment, PhotoVerification
from app.services.cleanup_vision import CleanupVision
from app.services.dog_mask import DogMaskWorker


@pytest.mark.parametrize("complete", [True, False])
def test_vision_uses_strict_analysis_only_no_retries_and_records_usage(
    monkeypatch, complete
):
    calls = []
    parsed = PhotoAssessment(
        dog_count=0,
        other_animal_count=0,
        human_parts_present=False,
        human_regions=[],
        dog_box=None,
        face_chest_box=None,
        face_visible=False,
        quality_score=0,
        dog_occluded=False,
        uncertain=True,
        is_real_photo=False,
    )

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            self.responses = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def parse(self, **kwargs):
            calls.append(kwargs)
            assert kwargs["text_format"] is PhotoAssessment
            assert kwargs["model"] == "upload-only"
            assert "reasoning" not in kwargs and "extra_body" not in kwargs and "service_tier" not in kwargs
            assert kwargs["store"] is False
            return SimpleNamespace(
                status="completed" if complete else "incomplete",
                output_parsed=parsed if complete else None,
                model="test-vision",
                usage=SimpleNamespace(input_tokens=123, output_tokens=42),
            )

    monkeypatch.setattr("openai.AsyncOpenAI", Client)
    monkeypatch.setattr(settings, "openai_vision_model", "upload-only")
    monkeypatch.setattr(settings, "openai_artwork_vision_model", "gpt-6-luna")
    monkeypatch.setattr(settings, "openai_artwork_parallel_fast", True)
    monkeypatch.setattr(settings, "openai_api_key", "test-only-key")
    monkeypatch.setattr(settings, "openai_validation_enabled", True)
    vision = CleanupVision()
    if complete:
        assert asyncio.run(vision.assess(Image.new("RGB", (2048, 1536)))) is parsed
    else:
        with pytest.raises(CleanupUnavailable):
            asyncio.run(vision.assess(Image.new("RGB", (2048, 1536))))
    assert len(calls) == 1
    assert vision.metrics[0].payload["input_tokens"] == 123
    assert "image_url" not in str(vision.metrics)
    assert "test-only-key" not in str(vision.metrics)


def test_inference_timeout_terminates_process_and_prevents_reuse():
    stopped = []
    worker = DogMaskWorker()
    worker._process = SimpleNamespace(
        is_alive=lambda: True,
        terminate=lambda: stopped.append(True),
        join=lambda timeout: None,
        close=lambda: None,
    )
    worker._connection = SimpleNamespace(
        send=lambda _: None, poll=lambda _: False, close=lambda: None
    )
    with pytest.raises(CleanupUnavailable, match="timed out"):
        worker.segment(Image.new("RGB", (8, 8)), (0, 0, 8, 8), [], time.monotonic() + 1)
    assert stopped == [True]
    assert worker._process is None and worker._connection is None


def test_expired_deadline_does_not_start_or_kill_worker():
    worker = DogMaskWorker()
    process = object()
    worker._process = process
    with pytest.raises(CleanupUnavailable, match="timed out"):
        worker.segment(Image.new("RGB", (8, 8)), (0, 0, 8, 8), [], 0)
    assert worker._process is process


def test_verification_call_supplies_the_same_quality_scale_and_does_not_fix_up_a_low_score(monkeypatch):
    from app.services.cleanup_vision import VERIFY_PROMPT

    captured = []
    result = PhotoVerification(
        one_dog=True, no_human_parts=True, no_other_animals=True, face_visible=True,
        all_visible_dog_preserved=True, face_reference_complete=True, boundaries_clean=True,
        uncertain=False, quality_score=9,
    )

    async def request(prompt, images, schema):
        captured.append((prompt, schema))
        return result

    vision = CleanupVision()
    monkeypatch.setattr(vision, "_request", request)
    verified = asyncio.run(vision.verify([("Prepared reference", Image.new("RGB", (512, 512)))]))
    assert verified.quality_score == 9
    assert captured == [(VERIFY_PROMPT, PhotoVerification)]
    for schema in (PhotoAssessment, PhotoVerification):
        assert "0-100" in schema.model_json_schema()["properties"]["quality_score"]["description"]
    assert "0-100" in VERIFY_PROMPT and "NEVER 0-10" in VERIFY_PROMPT
