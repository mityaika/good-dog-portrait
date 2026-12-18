from __future__ import annotations

import io
from asyncio import run

from PIL import Image, ImageDraw

from app.schemas import ValidationResult
from app.services.dog_validation import DogValidationService
from app.services.local_vision import LocalVisionDecision, LocalVisionDetection, LocalVisionGateService


def image_bytes(size: tuple[int, int] = (900, 900), centered: bool = True) -> bytes:
    image = Image.new("RGB", size, (232, 226, 213))
    draw = ImageDraw.Draw(image)
    if centered:
        draw.ellipse((260, 210, 640, 650), fill=(118, 78, 44), outline=(36, 30, 27), width=10)
        draw.ellipse((380, 380, 430, 430), fill=(12, 12, 12))
        draw.ellipse((500, 380, 550, 430), fill=(12, 12, 12))
    else:
        draw.ellipse((20, 20, 170, 190), fill=(118, 78, 44), outline=(36, 30, 27), width=6)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=92)
    return output.getvalue()


def test_local_validator_accepts_clear_centered_image_metadata() -> None:
    result = DogValidationService().validate_local(content_type="image/jpeg", data=image_bytes())
    assert result.allowed
    assert result.dog_count == 1
    assert result.human_count == 0
    assert result.face_visible
    assert result.quality_score >= 70


def test_local_validator_rejects_wrong_file_type() -> None:
    result = DogValidationService().validate_local(content_type="application/pdf", data=b"not an image")
    assert not result.allowed
    assert "Upload must be JPG, PNG, WEBP, or HEIC." in result.reasons


def test_local_validator_rejects_small_image() -> None:
    result = DogValidationService().validate_local(content_type="image/jpeg", data=image_bytes((220, 220)))
    assert not result.allowed
    assert any("too small" in reason for reason in result.reasons)


class FakeLocalVisionGate:
    def __init__(self, decision: LocalVisionDecision) -> None:
        self.decision = decision
        self.calls = 0

    def evaluate(self, data: bytes) -> LocalVisionDecision:
        self.calls += 1
        return self.decision


def test_local_vision_rejects_obvious_invalid_without_openai() -> None:
    async def fail_vision_validator(data: bytes, local: ValidationResult) -> ValidationResult:
        raise AssertionError("OpenAI validation should not run for a local reject")

    gate = FakeLocalVisionGate(
        LocalVisionDecision(
            decision="reject",
            reason="person_present",
            latency_ms=8,
            dog_count=1,
            human_count=1,
            top_label="person",
            top_score=0.93,
        )
    )

    service = DogValidationService(
        vision_validation_enabled=True,
        vision_validator=fail_vision_validator,
        local_vision_enabled=True,
        local_vision_gate=gate,
    )
    result = run(service.validate(content_type="image/jpeg", data=image_bytes()))

    assert gate.calls == 1
    assert not result.allowed
    assert result.human_count == 1
    assert any("people" in reason for reason in result.reasons)
    assert [metric.event_name for metric in service.metrics] == [
        "upload_local_vision_decision",
        "upload_validation_complete",
    ]
    assert service.metrics[-1].payload["source"] == "local_vision_reject"


def test_local_vision_accepts_high_confidence_one_dog_without_openai() -> None:
    async def fail_vision_validator(data: bytes, local: ValidationResult) -> ValidationResult:
        raise AssertionError("OpenAI validation should not run for a high-confidence local accept")

    gate = FakeLocalVisionGate(
        LocalVisionDecision(
            decision="accept",
            reason="one_dog_high_confidence",
            latency_ms=6,
            dog_count=1,
            human_count=0,
            top_label="dog",
            top_score=0.97,
        )
    )

    service = DogValidationService(
        vision_validation_enabled=True,
        vision_validator=fail_vision_validator,
        local_vision_enabled=True,
        local_vision_gate=gate,
    )
    result = run(service.validate(content_type="image/jpeg", data=image_bytes()))

    assert gate.calls == 1
    assert result.allowed
    assert result.dog_count == 1
    assert result.human_count == 0
    assert service.metrics[-1].payload["source"] == "local_vision_accept"


def test_local_vision_ambiguous_result_falls_back_to_openai() -> None:
    vision_calls = 0

    async def fake_vision_validator(data: bytes, local: ValidationResult) -> ValidationResult:
        nonlocal vision_calls
        vision_calls += 1
        return ValidationResult(
            allowed=True,
            dog_count=1,
            human_count=0,
            quality_score=92,
            face_visible=True,
            reasons=[],
        )

    gate = FakeLocalVisionGate(
        LocalVisionDecision(
            decision="fallback",
            reason="ambiguous",
            latency_ms=5,
            dog_count=1,
            human_count=0,
            top_label="dog",
            top_score=0.72,
        )
    )

    service = DogValidationService(
        vision_validation_enabled=True,
        vision_validator=fake_vision_validator,
        local_vision_enabled=True,
        local_vision_gate=gate,
    )
    result = run(service.validate(content_type="image/jpeg", data=image_bytes()))

    assert result.allowed
    assert vision_calls == 1
    assert [metric.event_name for metric in service.metrics] == [
        "upload_local_vision_decision",
        "upload_vision_fallback",
        "upload_validation_complete",
    ]
    assert service.metrics[-1].payload["source"] == "vision_validator"


def test_local_vision_unavailable_falls_back_to_openai() -> None:
    vision_calls = 0

    async def fake_vision_validator(data: bytes, local: ValidationResult) -> ValidationResult:
        nonlocal vision_calls
        vision_calls += 1
        return ValidationResult(
            allowed=True,
            dog_count=1,
            human_count=0,
            quality_score=91,
            face_visible=True,
            reasons=[],
        )

    gate = FakeLocalVisionGate(
        LocalVisionDecision(
            decision="fallback",
            reason="runtime_unavailable",
            latency_ms=1,
            error_type="ImportError",
        )
    )

    service = DogValidationService(
        vision_validation_enabled=True,
        vision_validator=fake_vision_validator,
        local_vision_enabled=True,
        local_vision_gate=gate,
    )
    result = run(service.validate(content_type="image/jpeg", data=image_bytes()))

    assert result.allowed
    assert vision_calls == 1
    assert service.metrics[0].payload["reason"] == "runtime_unavailable"
    assert service.metrics[1].event_name == "upload_vision_fallback"


def test_local_gate_falls_back_when_detector_misses_dog() -> None:
    decision = LocalVisionGateService()._decide(
        [
            LocalVisionDetection(label="chair", score=0.91, area_ratio=0.35),
        ],
        started_at=0,
    )

    assert decision.decision == "fallback"
    assert decision.reason == "no_dog_detected"


def test_local_gate_falls_back_for_dog_with_possible_person() -> None:
    decision = LocalVisionGateService()._decide(
        [
            LocalVisionDetection(label="dog", score=0.92, area_ratio=0.42, bbox=(0.2, 0.2, 0.5, 0.5)),
            LocalVisionDetection(label="person", score=0.63, area_ratio=0.04, bbox=(0.1, 0.1, 0.1, 0.4)),
        ],
        started_at=0,
    )

    assert decision.decision == "fallback"
    assert decision.reason == "ambiguous"


def test_local_gate_rejects_obvious_person_without_dog() -> None:
    decision = LocalVisionGateService()._decide(
        [
            LocalVisionDetection(label="person", score=0.94, area_ratio=0.38, bbox=(0.2, 0.1, 0.5, 0.8)),
        ],
        started_at=0,
    )

    assert decision.decision == "reject"
    assert decision.reason == "person_present"


def test_local_gate_ignores_duplicate_dog_boxes_for_one_dog_accept() -> None:
    decision = LocalVisionGateService()._decide(
        [
            LocalVisionDetection(label="dog", score=0.96, area_ratio=0.43, bbox=(0.2, 0.2, 0.5, 0.6)),
            LocalVisionDetection(label="dog", score=0.89, area_ratio=0.37, bbox=(0.23, 0.23, 0.45, 0.54)),
        ],
        started_at=0,
    )

    assert decision.decision == "accept"
    assert decision.reason == "one_dog_high_confidence"


def test_vision_validation_rejects_cat_like_payload() -> None:
    async def fake_vision_validator(data: bytes, local: ValidationResult) -> ValidationResult:
        return ValidationResult(
            allowed=True,
            dog_count=0,
            human_count=0,
            quality_score=92,
            face_visible=True,
            reasons=["This image appears to contain a cat, not a dog."],
        )

    result = run(
        DogValidationService(
            vision_validation_enabled=True,
            vision_validator=fake_vision_validator,
        ).validate(content_type="image/jpeg", data=image_bytes())
    )

    assert not result.allowed
    assert result.dog_count == 0
    assert any("cat" in reason for reason in result.reasons)


def test_vision_validation_rejects_multiple_dogs_without_model_reason() -> None:
    async def fake_vision_validator(data: bytes, local: ValidationResult) -> ValidationResult:
        return ValidationResult(
            allowed=True,
            dog_count=2,
            human_count=0,
            quality_score=95,
            face_visible=True,
            reasons=[],
        )

    result = run(
        DogValidationService(
            vision_validation_enabled=True,
            vision_validator=fake_vision_validator,
        ).validate(content_type="image/jpeg", data=image_bytes())
    )

    assert not result.allowed
    assert result.dog_count == 2
    assert any("exactly one dog" in reason for reason in result.reasons)


def test_vision_payload_coerces_common_string_values() -> None:
    result = DogValidationService()._validation_result_from_payload(
        {
            "allowed": "yes",
            "dog_count": "1 dog",
            "human_count": "0 people",
            "quality_score": "94/100",
            "face_visible": "visible",
            "reasons": "",
        }
    )

    assert result.allowed
    assert result.dog_count == 1
    assert result.human_count == 0
    assert result.quality_score == 94
    assert result.face_visible
    assert result.reasons == []


def test_vision_image_payload_is_small_jpeg_for_faster_validation() -> None:
    original = image_bytes((2200, 1700))
    encoded = DogValidationService()._jpeg_for_vision(original)

    with Image.open(io.BytesIO(encoded)) as image:
        assert image.format == "JPEG"
        assert max(image.size) == 768
    assert len(encoded) < len(original)
