from __future__ import annotations

import asyncio
import base64
import io
import time
from typing import TypeVar

from PIL import Image
from pydantic import BaseModel

from app.config import settings
from app.services.cleanup_types import CleanupUnavailable, HumanInspection, PhotoAssessment, PhotoVerification
from app.services.dog_validation import ValidationMetric
from app.services.prompt import IMAGE_INPUT_RULE

T = TypeVar("T", bound=BaseModel)

ARTWORK_STAGES = {"artwork_human_inspection", "artwork_verification"}
VISION_REQUEST_TIMEOUT_SECONDS = 20
ARTWORK_REQUEST_MAX_RETRIES = 1

ASSESS_PROMPT = """Check a dog photograph for safe cropping or masking. Exclude drawings,
documents, screenshots and toys. Count dogs and other animals including partial ones.
Score facial detail from 0-100. Use at least 70 only for clear eyes, nose and muzzle.
Measure all boxes as fractions of full image dimensions from the top left. Enclose all
visible fur, ears, paws and tail in dog_box. Nest face_chest_box inside it with space
around the ears, face, muzzle, tongue, chin and chest. Use null if a box is unknown.
Flag even distant or partial people, including fingers, shoes and clothing on people.
Give tight boxes for all human parts. Set uncertain=true for ambiguous findings, unclear
coordinates or more than six regions. Set dog_occluded only for a person covering dog
pixels from the front. Overlapping boxes, people behind the dog and grass do not qualify."""

VERIFY_PROMPT = """Compare image 1 and BEFORE details with prepared image 2, face crop
3 and AFTER details. Require one real dog with a visible face and no other animals or
human fragments in the prepared views, even distant people, clothing or fingertips.
The full result must retain all originally visible fur, paws, tail and other features,
with clean edges and no holes. Reject human occlusion. Allow neutral backgrounds and
naturally hidden features. The crop must show the same dog's complete face and ears,
including forehead, eyes, nose, muzzle, visible tongue and chin. Score dog clarity on
0-100, NEVER 0-10. A usable face needs 70 or more. Set uncertain=true if in doubt."""


HUMAN_INSPECTION_PROMPT = """Review every numbered image separately. Check edges, gaps,
water and masked areas for human fragments, including disconnected skin or clothing on
a person. Exclude dog accessories, paws and reflections. Record each visible region and
exposed limb with a tight box and a point inside the human pixels. Use fractions of that
view's width and height from the top left. Never guess a location. List each number once
in inspected_views. Leave human_parts empty only when all views are clear. Set uncertain=true
for any ambiguity."""


class CleanupVision:
    def __init__(self) -> None:
        self.metrics: list[ValidationMetric] = []

    async def _request(
        self, prompt: str, images: list[tuple[str, Image.Image]], schema: type[T], *, stage: str | None = None,
    ) -> T:
        from openai import AsyncOpenAI

        artwork = stage in ARTWORK_STAGES
        started = time.monotonic()
        outcome = "unavailable"
        failure = {}
        try:
            if not settings.openai_validation_enabled or not settings.openai_api_key:
                raise CleanupUnavailable("Photo checks are temporarily unavailable. Please try again later.")
            content = await asyncio.to_thread(self._content, prompt, images)
            model = settings.openai_artwork_vision_model if artwork else settings.openai_vision_model
            options = {}
            if artwork and (model == "gpt-6-luna" or model.startswith("gpt-6-luna-")):
                # Keep reasoning bounded and avoid cache writes for unique customer artwork.
                options["reasoning"] = {"effort": "low"}
                options["extra_body"] = {"prompt_cache_options": {"mode": "explicit"}}
            if artwork and settings.openai_artwork_parallel_fast:
                # The locked SDK calls the Fast service tier "priority".
                options["service_tier"] = "priority"
            # Retry transport/server failures only, using the SDK's backoff and Retry-After handling.
            # Parsing, refusals, incomplete assessments and quality decisions are never retried.
            # Upload validation keeps its existing single-attempt policy.
            async with AsyncOpenAI(
                api_key=settings.openai_api_key,
                max_retries=ARTWORK_REQUEST_MAX_RETRIES if artwork else 0,
                timeout=VISION_REQUEST_TIMEOUT_SECONDS,
            ) as client:
                response = await client.responses.parse(
                    model=model,
                    instructions=IMAGE_INPUT_RULE,
                    input=[{"role": "user", "content": content}],
                    text_format=schema,
                    max_output_tokens=1200,
                    store=False,
                    **options,
                )
            usage = response.usage
            self.metrics.append(
                ValidationMetric(
                    "artwork_verification_usage" if stage and stage.startswith("artwork_")
                    else "upload_cleanup_vision_usage",
                    {
                        "stage": stage or (
                            "assessment" if schema is PhotoAssessment else
                            "human_inspection" if schema is HumanInspection else "verification"
                        ),
                        "model": response.model,
                        **({"service_tier": getattr(response, "service_tier", None)} if artwork else {}),
                        "input_tokens": usage.input_tokens if usage else None,
                        "output_tokens": usage.output_tokens if usage else None,
                    },
                )
            )
            if response.status != "completed" or response.output_parsed is None:
                raise ValueError("Incomplete assessment")
            outcome = "completed"
            return response.output_parsed
        except asyncio.CancelledError:
            outcome = "cancelled"
            failure = {"error_type": "CancelledError"}
            raise
        except Exception as exc:
            # Do not log exception messages, request bodies, images or credentials.
            failure = {"error_type": type(exc).__name__, "status_code": getattr(exc, "status_code", None)}
            raise CleanupUnavailable("Photo checks are temporarily unavailable. Please try again later.") from exc
        finally:
            if artwork:
                self.metrics.append(ValidationMetric("artwork_verification_request_complete", {
                    "stage": stage, "outcome": outcome,
                    "latency_ms": round((time.monotonic() - started) * 1000),
                    "max_retries": ARTWORK_REQUEST_MAX_RETRIES, **failure,
                }))

    @staticmethod
    def _content(prompt: str, images: list[tuple[str, Image.Image]]) -> list[dict]:
        content: list[dict] = [{"type": "input_text", "text": prompt}]
        for label, image in images:
            analysis = image.copy()
            analysis.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            analysis.save(output, format="JPEG", quality=90)
            content.extend(
                [
                    {"type": "input_text", "text": label},
                    {
                        "type": "input_image",
                        "detail": "high",
                        "image_url": "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode(),
                    },
                ]
            )
        return content

    async def assess(self, image: Image.Image) -> PhotoAssessment:
        return await self._request(ASSESS_PROMPT, [("Original photo", image)], PhotoAssessment)

    async def verify(self, images: list[tuple[str, Image.Image]]) -> PhotoVerification:
        return await self._request(VERIFY_PROMPT, images, PhotoVerification)

    async def inspect_humans(self, images: list[Image.Image]) -> HumanInspection:
        if not 1 <= len(images) <= 7:
            raise CleanupUnavailable("Photo inspection exceeds the supported detail limit.")
        result = await self._request(
            HUMAN_INSPECTION_PROMPT,
            [(f"View {index}", image) for index, image in enumerate(images, 1)],
            HumanInspection,
        )
        expected = list(range(1, len(images) + 1))
        if sorted(result.inspected_views) != expected or any(part.view not in expected for part in result.human_parts):
            raise CleanupUnavailable("Photo inspection did not cover every required detail.")
        return result
