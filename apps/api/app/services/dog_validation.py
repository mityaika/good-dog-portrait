from __future__ import annotations

import base64
import io
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from PIL import Image, ImageFilter, ImageOps, ImageStat, UnidentifiedImageError
from pillow_heif import register_heif_opener
from pydantic import ValidationError

from app.config import settings
from app.schemas import ValidationResult
from app.services.local_vision import LocalVisionDecision, LocalVisionGateService
from app.services.prompt import IMAGE_INPUT_RULE

register_heif_opener()
ALLOWED_MIME_TYPES = {"image/jpeg", "image/mpo", "image/png", "image/webp", "image/heic", "image/heif"}
VisionValidator = Callable[[bytes, ValidationResult], Awaitable[ValidationResult]]
SINGLE_DOG_REASON = (
    "Photo must contain exactly one dog with a visible face. "
    "Cats, people, other animals, and multiple dogs are not supported yet."
)
LOCAL_ANALYSIS_MAX_SIDE = 640
VISION_IMAGE_MAX_SIDE = 768
VISION_JPEG_QUALITY = 72


@dataclass
class LocalImageStats:
    width: int
    height: int
    blur_score: int
    center_score: int


@dataclass(frozen=True)
class ValidationMetric:
    event_name: str
    payload: dict[str, Any]


class LocalVisionGate(Protocol):
    def evaluate(self, data: bytes) -> LocalVisionDecision:
        pass


class DogValidationService:
    def __init__(
        self,
        *,
        vision_validation_enabled: bool | None = None,
        vision_validator: VisionValidator | None = None,
        local_vision_enabled: bool | None = None,
        local_vision_gate: LocalVisionGate | None = None,
    ) -> None:
        self.vision_validation_enabled = (
            settings.openai_validation_enabled if vision_validation_enabled is None else vision_validation_enabled
        )
        self.vision_validator = vision_validator
        self.local_vision_enabled = (
            settings.local_vision_validation_enabled if local_vision_enabled is None else local_vision_enabled
        )
        self.local_vision_gate = local_vision_gate or (LocalVisionGateService() if self.local_vision_enabled else None)
        self.metrics: list[ValidationMetric] = []

    def validate_local(self, *, content_type: str | None, data: bytes) -> ValidationResult:
        reasons: list[str] = []
        if content_type not in ALLOWED_MIME_TYPES:
            reasons.append("Upload must be JPG, PNG, WEBP, or HEIC.")
        if len(data) > settings.max_upload_bytes:
            reasons.append("Upload is too large.")

        stats: LocalImageStats | None = None
        try:
            stats = self._image_stats(data)
            if min(stats.width, stats.height) < settings.min_image_side_px:
                reasons.append("Photo is too small; use a clear image at least 512px on each side.")
            if stats.blur_score < 3:
                reasons.append("Photo appears too blurry for a reliable portrait.")
            if stats.center_score < 20:
                reasons.append("Dog should be centered and clearly visible.")
        except (UnidentifiedImageError, OSError, ValueError):
            reasons.append("Upload is not a readable image.")

        quality = self._quality_score(stats, reasons)
        return ValidationResult(
            allowed=not reasons,
            dog_count=1 if not reasons else 0,
            human_count=0,
            quality_score=quality,
            face_visible=not reasons,
            reasons=reasons,
        )

    async def validate(self, *, content_type: str | None, data: bytes) -> ValidationResult:
        started_at = time.perf_counter()
        local = self.validate_local(content_type=content_type, data=data)
        if not local.allowed:
            self._record_validation_complete(local, source="local_heuristic", started_at=started_at)
            return local

        if self.local_vision_enabled and self.local_vision_gate is not None:
            local_vision = self.local_vision_gate.evaluate(data)
            self._record_metric("upload_local_vision_decision", local_vision.payload())
            if local_vision.decision == "reject":
                result = self._local_vision_reject(local, local_vision)
                self._record_validation_complete(result, source="local_vision_reject", started_at=started_at)
                return result
            if local_vision.decision == "accept":
                result = local.model_copy(
                    update={
                        "allowed": True,
                        "dog_count": 1,
                        "human_count": 0,
                        "face_visible": True,
                        "reasons": [],
                    }
                )
                self._record_validation_complete(result, source="local_vision_accept", started_at=started_at)
                return result
            self._record_metric(
                "upload_vision_fallback",
                {
                    "reason": local_vision.reason,
                    "local_vision_decision": local_vision.decision,
                    "local_vision_latency_ms": local_vision.latency_ms,
                },
            )

        if not self.vision_validation_enabled:
            self._record_validation_complete(local, source="local_heuristic", started_at=started_at)
            return local

        if self.vision_validator is not None:
            result = self._finalize_vision_result(await self.vision_validator(data, local))
            self._record_validation_complete(result, source="vision_validator", started_at=started_at)
            return result
        result = await self._validate_with_openai(data, local)
        self._record_validation_complete(result, source="openai_vision", started_at=started_at)
        return result

    def _image_stats(self, data: bytes) -> LocalImageStats:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            width, height = image.size
            analysis_image = image.copy()
            analysis_image.thumbnail(
                (LOCAL_ANALYSIS_MAX_SIDE, LOCAL_ANALYSIS_MAX_SIDE),
                Image.Resampling.BILINEAR,
            )
            gray = analysis_image.convert("L")
            edges = gray.filter(ImageFilter.FIND_EDGES)
            blur_score = min(100, int(ImageStat.Stat(edges).mean[0] * 2))
            w, h = gray.size
            center = edges.crop((int(w * 0.25), int(h * 0.2), int(w * 0.75), int(h * 0.8)))
            all_energy = max(ImageStat.Stat(edges).sum[0], 1)
            center_energy = ImageStat.Stat(center).sum[0]
            center_score = min(100, int((center_energy / all_energy) * 180))
            return LocalImageStats(width=width, height=height, blur_score=blur_score, center_score=center_score)

    def _quality_score(self, stats: LocalImageStats | None, reasons: list[str]) -> int:
        if stats is None:
            return 0
        base = min(
            100,
            int(
                (min(stats.width, stats.height) / 12)
                + stats.blur_score * 0.35
                + stats.center_score * 0.35
            ),
        )
        return max(0, min(100, base - len(reasons) * 20))

    def _local_vision_reject(self, local: ValidationResult, decision: LocalVisionDecision) -> ValidationResult:
        dog_count = decision.dog_count
        if decision.reason == "multiple_dogs":
            dog_count = max(2, dog_count)
        if decision.reason in {"no_dog_detected", "other_animal_dominant"}:
            dog_count = 0
        return local.model_copy(
            update={
                "allowed": False,
                "dog_count": dog_count,
                "human_count": decision.human_count,
                "face_visible": decision.reason not in {"no_dog_detected", "other_animal_dominant"},
                "quality_score": min(local.quality_score, 69),
                "reasons": [self._local_vision_rejection_reason(decision.reason)],
            }
        )

    def _local_vision_rejection_reason(self, reason: str) -> str:
        if reason == "person_present":
            return "Photos with people are not supported; upload a clear photo of one dog only."
        if reason == "multiple_dogs":
            return "Photo must contain exactly one dog; multiple dogs are not supported yet."
        if reason == "other_animal_dominant":
            return "Cats and other animals are not supported; upload a clear photo of one dog only."
        if reason == "no_dog_detected":
            return "Photo must contain one clearly visible dog."
        return SINGLE_DOG_REASON

    def _record_metric(self, event_name: str, payload: dict[str, Any]) -> None:
        self.metrics.append(ValidationMetric(event_name=event_name, payload=payload))

    def _record_validation_complete(
        self,
        result: ValidationResult,
        *,
        source: str,
        started_at: float,
    ) -> None:
        self._record_metric(
            "upload_validation_complete",
            {
                "source": source,
                "allowed": result.allowed,
                "dog_count": result.dog_count,
                "human_count": result.human_count,
                "face_visible": result.face_visible,
                "quality_score": result.quality_score,
                "reason_count": len(result.reasons),
                "latency_ms": max(0, round((time.perf_counter() - started_at) * 1000)),
            },
        )

    async def _validate_with_openai(self, data: bytes, local: ValidationResult) -> ValidationResult:
        try:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(api_key=settings.openai_api_key)
            encoded = base64.b64encode(self._jpeg_for_vision(data)).decode()
            response = await client.responses.create(
                model=settings.openai_vision_model,
                instructions=IMAGE_INPUT_RULE,
                store=False,
                input=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "Return JSON only with allowed, dog_count, human_count, face_visible, "
                                    "quality_score (0-100) and reasons. Accept a real photo of exactly one dog "
                                    "with a visible face, clarity >= 70, no humans and no other animals. "
                                    "Exclude toys, drawings, screenshots, documents and ambiguous subjects."
                                ),
                            },
                            {
                                "type": "input_image",
                                "image_url": f"data:image/jpeg;base64,{encoded}",
                                "detail": "low",
                            },
                        ],
                    }
                ],
                max_output_tokens=220,
            )
            payload = self._parse_json_object(response.output_text)
            result = self._validation_result_from_payload(payload)
        except Exception as exc:
            return local.model_copy(
                update={
                    "allowed": False,
                    "reasons": [*local.reasons, f"Vision validation failed: {exc.__class__.__name__}"],
                }
            )
        return self._finalize_vision_result(result)

    def _finalize_vision_result(self, result: ValidationResult) -> ValidationResult:
        allowed = (
            result.allowed
            and result.dog_count == 1
            and result.human_count == 0
            and result.face_visible
            and result.quality_score >= 70
        )
        reasons = list(result.reasons)
        if not allowed and not reasons:
            reasons.append(SINGLE_DOG_REASON)
        return result.model_copy(update={"allowed": allowed, "reasons": reasons})

    def _jpeg_for_vision(self, data: bytes) -> bytes:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((VISION_IMAGE_MAX_SIDE, VISION_IMAGE_MAX_SIDE), Image.Resampling.BILINEAR)
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=VISION_JPEG_QUALITY, optimize=True)
            return output.getvalue()

    def _parse_json_object(self, text: str) -> dict[str, object]:
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if match:
                return json.loads(match.group(0))
            raise

    def _validation_result_from_payload(self, payload: dict[str, object]) -> ValidationResult:
        try:
            return ValidationResult.model_validate(payload)
        except ValidationError:
            return ValidationResult(
                allowed=self._coerce_allowed(payload),
                dog_count=self._coerce_int(payload.get("dog_count"), "dog_count"),
                human_count=self._coerce_int(payload.get("human_count"), "human_count"),
                quality_score=max(0, min(100, self._coerce_int(payload.get("quality_score"), "quality_score"))),
                face_visible=self._coerce_bool(payload.get("face_visible"), "face_visible"),
                reasons=self._coerce_reasons(payload.get("reasons")),
            )

    def _coerce_allowed(self, payload: dict[str, object]) -> bool:
        allowed = payload.get("allowed")
        if allowed is not None:
            return self._coerce_bool(allowed, "allowed")
        return (
            self._coerce_int(payload.get("dog_count"), "dog_count") == 1
            and self._coerce_int(payload.get("human_count"), "human_count") == 0
            and self._coerce_bool(payload.get("face_visible"), "face_visible")
            and self._coerce_int(payload.get("quality_score"), "quality_score") >= 70
            and not self._coerce_reasons(payload.get("reasons"))
        )

    def _coerce_int(self, value: object, field_name: str) -> int:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int | float):
            return int(value)
        if isinstance(value, str):
            match = re.search(r"-?\d+", value)
            if match:
                return int(match.group(0))
        raise ValueError(f"Vision validation field {field_name} is missing or invalid.")

    def _coerce_bool(self, value: object, field_name: str) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, int | float):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "yes", "y", "1", "visible", "present"}:
                return True
            if normalized in {"false", "no", "n", "0", "not visible", "absent"}:
                return False
        raise ValueError(f"Vision validation field {field_name} is missing or invalid.")

    def _coerce_reasons(self, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value] if value.strip() else []
        if isinstance(value, list):
            return [str(item) for item in value if str(item).strip()]
        return [str(value)] if str(value).strip() else []
