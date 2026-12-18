"""Verify generated pixels before they can become a preview, final, share or print asset."""

from __future__ import annotations

import asyncio
import io
import time
from typing import Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.services.cleanup_types import CleanupUnavailable
from app.services.cleanup_vision import CleanupVision
from app.services.dog_validation import ValidationMetric
from app.services.reference_preparation import REFERENCE_POLICY

# Two sequential 20s checks plus room for one slow request to be retried.
# The shared deadline also bounds backoff and prevents repeated failures from holding a worker indefinitely.
ARTWORK_VERIFICATION_TIMEOUT_SECONDS = 65

ANATOMY_RULE = """Check the entire canvas including corners, gaps and background for human anatomy.
Count even isolated fingers, skin, clothed limbs, hands, feet, faces, silhouettes or a human
torso with a dog head. Compare details with the full canvas to distinguish anatomy from folds,
fur and ornaments. Set uncertain=true for ambiguous evidence."""

HUMAN_PROMPT = f"""All views depict one artwork, with no reference photo.
{ANATOMY_RULE}
Report each distinct human part once with location and evidence. Leave human_parts empty
only if all views are clear. Include each view number once in inspected_views."""


class ArtworkHumanInspection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    inspected_views: list[int]
    human_parts: list[str] = Field(max_length=30)
    uncertain: bool


ARTWORK_PROMPT = f"""Use the unnumbered source only to compare the dog's identity.
People or text there are allowed. Inspect the numbered artwork and its crops as one portrait.
Require exactly one dog matching breed, age, coloring, markings, eyes, ears, nose and muzzle.
Reject other animals, human remnants, hybrids, malformed or duplicated anatomy and any clipped
or obscured face. Poses and clothes may change and paws may be hidden.
{ANATOMY_RULE}
Return one text_checks result per numbered view. Search even the edges and costume for faint
or partial lettering, numbers, signatures or watermarks. Distinguish symbols from ornament.
Any writing in the artwork sets visible_text=true. Never transcribe it. Mark doubtful text
as uncertain and set uncertain=true for any inconclusive check."""


class ArtworkTextCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: int
    mark: Literal["none", "lettering", "digits", "signature", "watermark", "uncertain"]


class ArtworkAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dog_count: int = Field(ge=0, le=100)
    other_animal_count: int = Field(ge=0, le=100)
    human_remnants: bool
    identity_matches: bool
    anatomy_sound: bool
    face_complete: bool
    text_checks: list[ArtworkTextCheck]
    visible_text: bool
    uncertain: bool

    def passes(self):
        return (self.dog_count == 1 and self.other_animal_count == 0 and not self.human_remnants
                and self.identity_matches and self.anatomy_sound and self.face_complete
                and not self.visible_text and not self.uncertain
                and all(check.mark == "none" for check in self.text_checks))


class ArtworkRejected(RuntimeError):
    pass


def verification_required(upload):
    return (settings.photo_cleanup_enabled
            or (upload.validation_payload or {}).get("reference_policy") == REFERENCE_POLICY)


class ArtworkVerificationService:
    def __init__(self, *, vision=None):
        self.vision = vision if vision is not None else CleanupVision()
        self.metrics: list[ValidationMetric] = []

    @staticmethod
    def _decode(data):
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > settings.photo_cleanup_max_pixels or getattr(image, "n_frames", 1) != 1:
                raise CleanupUnavailable("Artwork verification image exceeds resource limits.")
            return image.convert("RGB")

    async def verify_async(self, *, data, reference, stage):
        started = time.monotonic()
        outcome = "unavailable"
        check = "decode"
        failure = {}
        try:
            async with asyncio.timeout(ARTWORK_VERIFICATION_TIMEOUT_SECONDS):
                original = await asyncio.to_thread(self._decode, reference)
                artwork = await asyncio.to_thread(self._decode, data)
                if max(artwork.size) > 2048:
                    raise CleanupUnavailable("Artwork exceeds the supported detailed verification size.")
                images = [("ARTWORK full view", artwork)]
                # Cover the entire output at native scale, with at most four 1024px views.
                xs = [0] if artwork.width <= 1024 else [0, artwork.width - 1024]
                ys = [0] if artwork.height <= 1024 else [0, artwork.height - 1024]
                for y in ys:
                    for x in xs:
                        images.append(("ARTWORK native detail", artwork.crop(
                            (x, y, min(x + 1024, artwork.width), min(y + 1024, artwork.height)),
                        )))
                # Keep the human inventory independent of the source. Showing a source
                # with permitted people can confuse which image must contain no humans.
                views = [(f"View {i}: {label}", image) for i, (label, image) in enumerate(images, 1)]
                expected_views = list(range(1, len(views) + 1))

                async def compare():
                    return await self.vision._request(
                        f"{ARTWORK_PROMPT}\nReturn exactly {len(views)} text_checks with view numbers "
                        f"{expected_views} in order. Use 'none' for each view with no writing.",
                        [("SOURCE identity only; people allowed", original), *views],
                        ArtworkAssessment, stage="artwork_verification",
                    )

                inventory = self.vision._request(
                    HUMAN_PROMPT, views, ArtworkHumanInspection, stage="artwork_human_inspection",
                )
                parallel = settings.openai_artwork_parallel_fast
                if parallel:
                    # Same independent requests and decisions. Wait for both to finish so a
                    # failed call cannot leave its sibling working after verification returns.
                    check = "parallel_artwork_checks"
                    humans, comparison = await asyncio.gather(inventory, compare(), return_exceptions=True)
                else:
                    check = "artwork_human_inspection"
                    humans = await inventory
                check = "artwork_human_inspection"
                if isinstance(humans, BaseException):
                    raise humans
                if sorted(humans.inspected_views) != expected_views:
                    raise CleanupUnavailable("Artwork inspection did not cover every required detail.")
                self.metrics.append(ValidationMetric("artwork_human_inspection_result", {
                    "render_stage": stage, "inspected_views": humans.inspected_views,
                    "human_part_count": len(humans.human_parts), "uncertain": humans.uncertain,
                }))
                if humans.human_parts or humans.uncertain:
                    outcome = "rejected"
                    raise ArtworkRejected("The artwork did not pass our dog-only quality check. Please try again.")
                check = "artwork_verification"
                result = comparison if parallel else await compare()
                if isinstance(result, BaseException):
                    raise result
                if sorted(item.view for item in result.text_checks) != expected_views:
                    raise CleanupUnavailable("Artwork text inspection did not cover every required detail.")
                outcome = "accepted" if result.passes() else "rejected"
                self.metrics.append(ValidationMetric("artwork_verification_result", {
                    "render_stage": stage, **result.model_dump(),
                }))
                if not result.passes():
                    raise ArtworkRejected("The artwork did not pass our dog-only quality check. Please try again.")
        except TimeoutError as exc:
            failure = {"failed_check": check, "error_type": "TimeoutError"}
            raise CleanupUnavailable("Artwork checks timed out. Please try again later.") from exc
        except CleanupUnavailable as exc:
            failure = {"failed_check": check, "error_type": type(exc.__cause__ or exc).__name__}
            raise
        finally:
            self.metrics.extend(self.vision.metrics)
            self.metrics.append(ValidationMetric("artwork_verification_complete", {
                "render_stage": stage, "outcome": outcome, "latency_ms": round((time.monotonic() - started) * 1000),
                "parallel_fast": settings.openai_artwork_parallel_fast,
                **failure,
            }))

    def verify(self, *, data, reference, stage):
        return asyncio.run(self.verify_async(data=data, reference=reference, stage=stage))
