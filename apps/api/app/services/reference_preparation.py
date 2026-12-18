"""Dog reference validation that permits incidental people, without body segmentation."""

from __future__ import annotations

import asyncio
import json
import time

from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.schemas import ValidationResult
from app.services.cleanup_types import CleanupRejected, CleanupUnavailable, PreparedPhoto
from app.services.cleanup_vision import CleanupVision
from app.services.dog_validation import ValidationMetric
from app.services.photo_cleanup import decode_photo, encode_references
from app.services.prompt import IMAGE_INPUT_RULE
from app.services.validation_cache import configured_validation_cache

REFERENCE_POLICY = "incidental_people_v1"
REFERENCE_PROMPT = """Check for a genuine photo of one identifiable dog. Exclude toys, illustrations,
screenshots and documents. Count even partial people, dogs and other animals separately.
Allow people and privacy masks. Only set identifying_features_obstructed if coverage prevents
identification by the face, ears, muzzle, eyes, nose, coat or markings. An incidental hand or
hidden paw is acceptable. Score facial clarity from 0-100 with 70 as the usable minimum.
Flag uncertainty about counts, visibility or quality. No coordinates or cutout required."""


class ReferenceAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dog_count: int = Field(ge=0, le=100)
    other_animal_count: int = Field(ge=0, le=100)
    human_count: int = Field(ge=0, le=100)
    face_visible: bool
    identifying_features_obstructed: bool
    quality_score: int = Field(ge=0, le=100)
    is_real_photo: bool
    uncertain: bool


class ReferenceVision(CleanupVision):
    async def assess_reference(self, image):
        return await self._request(
            REFERENCE_PROMPT, [("Dog reference photograph", image)], ReferenceAssessment,
            stage="reference_assessment",
        )


class ReferencePreparationService:
    def __init__(self, *, vision=None, privacy=None, cache=None):
        self.vision = vision if vision is not None else ReferenceVision()
        self.privacy = privacy
        self.cache = cache if cache is not None else configured_validation_cache(
            settings.photo_validation_cache_ttl_seconds,
        )
        self.metrics: list[ValidationMetric] = []

    async def prepare(self, *, data, content_type, deadline=None, mask_human_faces=False):
        started = time.monotonic()
        deadline = deadline or started + settings.photo_cleanup_timeout_seconds
        outcome = "unavailable"
        cache_status = "disabled" if self.cache is None else "miss"
        try:
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                image = await asyncio.to_thread(decode_photo, data, content_type)
                faces_masked = 0
                if mask_human_faces:
                    from app.services.face_privacy import face_privacy

                    image, faces_masked = await asyncio.to_thread(
                        (self.privacy or face_privacy).prepare, image, deadline,
                    )
                # Decode, limits and privacy must run even when reusing an assessment.
                cache_key = None
                cached = None
                if self.cache is not None:
                    namespace = json.dumps([
                        1, REFERENCE_POLICY, IMAGE_INPUT_RULE, REFERENCE_PROMPT,
                        ReferenceAssessment.model_json_schema(),
                        settings.openai_vision_model, settings.openai_validation_enabled,
                    ], sort_keys=True)
                    cache_key = await asyncio.to_thread(
                        self.cache.key, data, image, namespace=namespace, privacy=mask_human_faces,
                    )
                    cached = self.cache.get(cache_key)
                if cached is not None:
                    result = ReferenceAssessment.model_validate(cached)
                    cache_status = "hit"
                else:
                    result = await self.vision.assess_reference(image)
                if result.dog_count != 1 or result.other_animal_count:
                    raise CleanupRejected("Please upload a photo of exactly one dog and no other animals.")
                if not result.is_real_photo:
                    raise CleanupRejected("Please upload an original dog photograph.")
                if not result.face_visible or result.identifying_features_obstructed:
                    raise CleanupRejected("Your dog's identifying features are obscured. Choose a clearer photo.")
                if result.quality_score < 70 or result.uncertain:
                    raise CleanupRejected("We could not see your dog's details clearly. Please try another photo.")
                reference, face, thumbnail = await asyncio.to_thread(encode_references, image, (0, 0, *image.size))
                # Only fully successful preparations enter the cache; hits do not
                # extend expiry, and every upload still receives its own assets.
                if cache_key is not None and cached is None:
                    self.cache.put(cache_key, result.model_dump())
                outcome = "accepted"
                return PreparedPhoto(
                    reference, face, thumbnail, "mask" if faces_masked else "none",
                    ValidationResult(allowed=True, dog_count=1, human_count=result.human_count,
                                     quality_score=result.quality_score, face_visible=True),
                    *image.size, faces_masked=faces_masked, face_privacy_requested=mask_human_faces,
                )
        except TimeoutError as exc:
            raise CleanupUnavailable("Photo processing timed out. Please try again later.") from exc
        except CleanupRejected:
            outcome = "rejected"
            raise
        except CleanupUnavailable:
            raise
        except Exception as exc:
            raise CleanupUnavailable("Photo processing is temporarily unavailable. Please try again later.") from exc
        finally:
            self.metrics.extend(self.vision.metrics)
            self.metrics.append(ValidationMetric("upload_reference_complete", {
                "outcome": outcome, "latency_ms": round((time.monotonic() - started) * 1000),
                "face_privacy_requested": mask_human_faces, "policy": REFERENCE_POLICY,
                "validation_cache": cache_status,
            }))
