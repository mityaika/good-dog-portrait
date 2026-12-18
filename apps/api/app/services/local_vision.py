from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Literal

from PIL import Image, ImageOps

from app.config import settings

LocalVisionDecisionKind = Literal["accept", "reject", "fallback"]

MIN_DETECTION_SCORE = 0.25
DOG_FALLBACK_SCORE = 0.45
DOG_MULTI_SCORE = 0.60
DOG_ACCEPT_SCORE = 0.85
PERSON_REJECT_SCORE = 0.55
PERSON_ACCEPT_BLOCK_SCORE = 0.35
OTHER_ANIMAL_REJECT_SCORE = 0.55
OTHER_ANIMAL_ACCEPT_BLOCK_SCORE = 0.45
MIN_ACCEPT_DOG_AREA_RATIO = 0.12
PERSON_REJECT_AREA_RATIO = 0.08
PERSON_REJECT_WITH_DOG_SCORE = 0.85
OTHER_ANIMAL_DOMINANCE_MARGIN = 0.10
DUPLICATE_DOG_OVERLAP_RATIO = 0.55

DOG_LABELS = {"dog"}
PERSON_LABELS = {"person"}
OTHER_ANIMAL_LABELS = {
    "bird",
    "cat",
    "cow",
    "elephant",
    "giraffe",
    "horse",
    "sheep",
    "zebra",
}

_DETECTOR_LOCK = threading.Lock()


@dataclass(frozen=True)
class LocalVisionDetection:
    label: str
    score: float
    area_ratio: float
    bbox: tuple[float, float, float, float] | None = None

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "label": self.label,
            "score": round(self.score, 4),
            "area_ratio": round(self.area_ratio, 4),
        }
        if self.bbox is not None:
            payload["bbox"] = [round(value, 4) for value in self.bbox]
        return payload


@dataclass(frozen=True)
class LocalVisionDecision:
    decision: LocalVisionDecisionKind
    reason: str
    latency_ms: int
    dog_count: int = 0
    human_count: int = 0
    other_animal_count: int = 0
    top_label: str | None = None
    top_score: float | None = None
    detections: list[LocalVisionDetection] = field(default_factory=list)
    error_type: str | None = None

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "decision": self.decision,
            "reason": self.reason,
            "latency_ms": self.latency_ms,
            "dog_count": self.dog_count,
            "human_count": self.human_count,
            "other_animal_count": self.other_animal_count,
            "top_label": self.top_label,
            "top_score": round(self.top_score, 4) if self.top_score is not None else None,
            "detections": [detection.payload() for detection in self.detections[:8]],
        }
        if self.error_type is not None:
            payload["error_type"] = self.error_type
        return payload


class LocalVisionGateService:
    def evaluate(self, data: bytes) -> LocalVisionDecision:
        started_at = time.perf_counter()
        model_path = settings.local_vision_model_path.strip()
        if not model_path:
            return self._fallback("model_path_missing", started_at)
        if not Path(model_path).is_file():
            return self._fallback("model_path_missing", started_at)

        try:
            detections = self._detect(data, model_path)
        except Exception as exc:
            return self._fallback("runtime_unavailable", started_at, error_type=exc.__class__.__name__)

        return self._decide(detections, started_at)

    def _detect(self, data: bytes, model_path: str) -> list[LocalVisionDetection]:
        import mediapipe as mp
        import numpy as np

        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            width, height = image.size
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.asarray(image))

        detector = _detector_for_model(model_path)
        with _DETECTOR_LOCK:
            result = detector.detect(mp_image)

        detections: list[LocalVisionDetection] = []
        for detection in result.detections:
            category = detection.categories[0] if detection.categories else None
            if category is None:
                continue
            label = str(category.category_name or category.display_name or "").strip().lower()
            if not label:
                continue
            bbox = detection.bounding_box
            area_ratio = max(0, bbox.width) * max(0, bbox.height) / max(width * height, 1)
            detections.append(
                LocalVisionDetection(
                    label=label,
                    score=float(category.score),
                    area_ratio=area_ratio,
                    bbox=(
                        bbox.origin_x / max(width, 1),
                        bbox.origin_y / max(height, 1),
                        bbox.width / max(width, 1),
                        bbox.height / max(height, 1),
                    ),
                )
            )
        return sorted(detections, key=lambda item: item.score, reverse=True)

    def _decide(self, detections: list[LocalVisionDetection], started_at: float) -> LocalVisionDecision:
        dogs = [item for item in detections if item.label in DOG_LABELS and item.score >= DOG_FALLBACK_SCORE]
        strong_dogs = self._deduplicated_dogs(
            [item for item in detections if item.label in DOG_LABELS and item.score >= DOG_MULTI_SCORE]
        )
        people_reject = [
            item for item in detections if item.label in PERSON_LABELS and item.score >= PERSON_REJECT_SCORE
        ]
        people_block = [
            item for item in detections if item.label in PERSON_LABELS and item.score >= PERSON_ACCEPT_BLOCK_SCORE
        ]
        animals_reject = [
            item
            for item in detections
            if item.label in OTHER_ANIMAL_LABELS and item.score >= OTHER_ANIMAL_REJECT_SCORE
        ]
        animals_block = [
            item
            for item in detections
            if item.label in OTHER_ANIMAL_LABELS and item.score >= OTHER_ANIMAL_ACCEPT_BLOCK_SCORE
        ]
        top = detections[0] if detections else None

        obvious_people = [
            item
            for item in people_reject
            if item.area_ratio >= PERSON_REJECT_AREA_RATIO
            and (not dogs or item.score >= PERSON_REJECT_WITH_DOG_SCORE)
        ]
        if obvious_people:
            return self._decision("reject", "person_present", detections, started_at, dogs, people_block, animals_block)
        if len(strong_dogs) > 1:
            return self._decision("reject", "multiple_dogs", detections, started_at, dogs, people_block, animals_block)
        if animals_reject and (not dogs or animals_reject[0].score >= dogs[0].score + OTHER_ANIMAL_DOMINANCE_MARGIN):
            return self._decision(
                "reject",
                "other_animal_dominant",
                detections,
                started_at,
                dogs,
                people_block,
                animals_block,
            )

        if (
            top is not None
            and top.label in DOG_LABELS
            and len(strong_dogs) == 1
            and top.score >= DOG_ACCEPT_SCORE
            and top.area_ratio >= MIN_ACCEPT_DOG_AREA_RATIO
            and not people_block
            and not animals_block
        ):
            return self._decision("accept", "one_dog_high_confidence", detections, started_at, dogs, [], [])

        fallback_reason = "no_dog_detected" if not dogs else "ambiguous"
        return self._decision("fallback", fallback_reason, detections, started_at, dogs, people_block, animals_block)

    def _decision(
        self,
        decision: LocalVisionDecisionKind,
        reason: str,
        detections: list[LocalVisionDetection],
        started_at: float,
        dogs: list[LocalVisionDetection],
        people: list[LocalVisionDetection],
        animals: list[LocalVisionDetection],
    ) -> LocalVisionDecision:
        top = detections[0] if detections else None
        return LocalVisionDecision(
            decision=decision,
            reason=reason,
            latency_ms=self._latency_ms(started_at),
            dog_count=len(dogs),
            human_count=len(people),
            other_animal_count=len(animals),
            top_label=top.label if top else None,
            top_score=top.score if top else None,
            detections=detections,
        )

    def _fallback(self, reason: str, started_at: float, *, error_type: str | None = None) -> LocalVisionDecision:
        return LocalVisionDecision(
            decision="fallback",
            reason=reason,
            latency_ms=self._latency_ms(started_at),
            error_type=error_type,
        )

    @staticmethod
    def _latency_ms(started_at: float) -> int:
        return max(0, round((time.perf_counter() - started_at) * 1000))

    def _deduplicated_dogs(self, detections: list[LocalVisionDetection]) -> list[LocalVisionDetection]:
        dogs: list[LocalVisionDetection] = []
        for detection in detections:
            if any(self._overlap_ratio(detection, existing) >= DUPLICATE_DOG_OVERLAP_RATIO for existing in dogs):
                continue
            dogs.append(detection)
        return dogs

    @staticmethod
    def _overlap_ratio(left: LocalVisionDetection, right: LocalVisionDetection) -> float:
        if left.bbox is None or right.bbox is None:
            return 0.0
        lx, ly, lw, lh = left.bbox
        rx, ry, rw, rh = right.bbox
        x_overlap = max(0.0, min(lx + lw, rx + rw) - max(lx, rx))
        y_overlap = max(0.0, min(ly + lh, ry + rh) - max(ly, ry))
        intersection = x_overlap * y_overlap
        smaller_area = max(min(lw * lh, rw * rh), 0.0001)
        return intersection / smaller_area


@lru_cache(maxsize=2)
def _detector_for_model(model_path: str):
    from mediapipe.tasks import python
    from mediapipe.tasks.python import vision

    base_options = python.BaseOptions(model_asset_path=model_path)
    options = vision.ObjectDetectorOptions(
        base_options=base_options,
        max_results=20,
        score_threshold=MIN_DETECTION_SCORE,
    )
    return vision.ObjectDetector.create_from_options(options)
