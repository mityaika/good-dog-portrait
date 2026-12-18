from __future__ import annotations

import asyncio
import io
import time
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import settings
from app.schemas import ValidationResult
from app.services.cleanup_types import (
    Box,
    CleanupRejected,
    CleanupUnavailable,
    PhotoAssessment,
    PhotoVerification,
    PreparedPhoto,
)
from app.services.cleanup_vision import CleanupVision
from app.services.dog_mask import mask_worker
from app.services.dog_validation import ALLOWED_MIME_TYPES, ValidationMetric
from app.services.people_mask import detail_windows, mask_people, part_prompts

BACKGROUND = (240, 237, 229)
PHOTO_FORMAT_MESSAGE = (
    "This photo format isn't supported. Choose a JPG, PNG, WEBP, or HEIC photo "
    "from your photo app and upload it again."
)


def decode_photo(data: bytes, content_type: str | None) -> Image.Image:
    if content_type not in ALLOWED_MIME_TYPES:
        raise CleanupRejected(PHOTO_FORMAT_MESSAGE)
    if len(data) > settings.max_upload_bytes:
        raise CleanupRejected(
            f"This photo file is too large. Choose a JPG, PNG, or WEBP file "
            f"no larger than {settings.max_upload_bytes / (1024 * 1024):g} MB."
        )
    pixel_limit_message = (
        "This photo is too large to process at full detail. Choose a photo up to "
        f"{settings.photo_cleanup_max_pixels / 1_000_000:g} megapixels."
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                if source.format not in {"JPEG", "MPO", "PNG", "WEBP", "HEIF"}:
                    raise CleanupRejected(PHOTO_FORMAT_MESSAGE)
                # Phone JPEGs can contain an auxiliary image (for example, an HDR
                # gain map). Pillow labels these MPO. Keep the primary photo's
                # native pixels; never substitute or combine auxiliary frames.
                if source.format == "MPO":
                    source.seek(0)
                if source.width * source.height > settings.photo_cleanup_max_pixels:
                    raise CleanupRejected(pixel_limit_message)
                if min(source.size) < settings.min_image_side_px:
                    raise CleanupRejected(
                        f"This photo is too small. Choose the original photo with at least "
                        f"{settings.min_image_side_px}px on each side."
                    )
                if source.format != "MPO" and getattr(source, "n_frames", 1) != 1:
                    raise CleanupRejected(
                        "This file contains an animation. "
                        "Export a single still photo as JPG or PNG and upload it again."
                    )
                if source.mode not in {"RGB", "RGBA", "L", "LA", "P", "1"}:
                    raise CleanupRejected("Use an 8-bit RGB photo so we can preserve its original detail.")
                if source.mode in {"RGBA", "LA"} or "transparency" in source.info:
                    if source.convert("RGBA").getchannel("A").getextrema() != (255, 255):
                        raise CleanupRejected("Please use an opaque photo without transparent areas.")
                return ImageOps.exif_transpose(source).convert("RGB")
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise CleanupRejected(pixel_limit_message) from exc
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
    ) as exc:
        if isinstance(exc, CleanupRejected):
            raise
        raise CleanupRejected(
            "We couldn't read this photo. Export a new JPG, PNG, or WEBP copy from your photo app and try again."
        ) from exc


def padded_box(box: Box, size: tuple[int, int], padding: float = 0.04) -> tuple[int, int, int, int]:
    left, top, right, bottom = box.pixels(size)
    pad = max(2, round(max(right - left, bottom - top) * padding))
    return max(0, left - pad), max(0, top - pad), min(size[0], right + pad), min(size[1], bottom + pad)


def intersects(a: tuple, b: tuple) -> bool:
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def face_reference_box(face: Box, size: tuple[int, int], bounds: tuple) -> tuple[int, int, int, int]:
    # Vision localization is approximate. Keep native context around the detected face;
    # close-ups retain the full axis instead of clipping ears, tongue or beard at its edge.
    left, top, right, bottom = padded_box(face, size, padding=0.5)
    left, top = max(left, bounds[0]), max(top, bounds[1])
    right, bottom = min(right, bounds[2]), min(bottom, bounds[3])
    if right - left >= 0.8 * (bounds[2] - bounds[0]):
        left, right = bounds[0], bounds[2]
    if bottom - top >= 0.8 * (bounds[3] - bounds[1]):
        top, bottom = bounds[1], bounds[3]
    return left, top, right, bottom


def verification_failures(verified: PhotoVerification) -> list[str]:
    failures = [
        field for field in (
            "one_dog", "no_human_parts", "no_other_animals", "face_visible",
            "all_visible_dog_preserved", "face_reference_complete", "boundaries_clean",
        ) if not getattr(verified, field)
    ]
    if verified.uncertain:
        failures.append("uncertain")
    if verified.quality_score < 70:
        failures.append("quality_score")
    return failures


def verification_error(failures: list[str]) -> str:
    if "uncertain" in failures:
        return "We could not verify this photo confidently. Please try another clear photo of your dog."
    if "no_human_parts" in failures:
        return "A person or body part is still visible in the prepared photo. Please try another photo."
    if "one_dog" in failures or "no_other_animals" in failures:
        return "Use a photograph of exactly one dog with no other animals."
    if "face_visible" in failures or "face_reference_complete" in failures:
        return (
            "We could not keep the complete face in the reference. "
            "Try a photo with more room around your dog's head."
        )
    if "all_visible_dog_preserved" in failures or "boundaries_clean" in failures:
        return "We could not preserve all visible dog details in the prepared photo. Please try another photo."
    return "Your dog's face is not clear enough for a portrait. Please use a sharper, well-lit photo."


def validate_mask(mask: Image.Image, size: tuple[int, int]) -> None:
    if mask.size != size or mask.mode != "L" or not mask.getbbox():
        raise CleanupRejected("We could not isolate the complete dog. Please try another photo.")
    if any(mask.histogram()[1:255]):
        raise CleanupRejected("The dog mask is uncertain. Please try another photo.")


def validate_crop_boundary(mask: Image.Image, crop: tuple, size: tuple[int, int]) -> None:
    validate_mask(mask, size)
    left, top, right, bottom = mask.getbbox()
    if (
        (crop[0] > 0 and left <= crop[0])
        or (crop[1] > 0 and top <= crop[1])
        or (crop[2] < size[0] and right >= crop[2])
        or (crop[3] < size[1] and bottom >= crop[3])
    ):
        raise CleanupRejected(
            "Cropping could cut off part of your dog. Please try a photo with more space around the dog."
        )


def validate_assessment(assessment: PhotoAssessment) -> None:
    if (
        assessment.uncertain
        or not assessment.is_real_photo
        or assessment.dog_count != 1
        or assessment.other_animal_count
        or not assessment.face_visible
        or assessment.quality_score < 70
    ):
        raise CleanupRejected("Use a clear photograph of exactly one dog with its face visible and no other animals.")
    if assessment.dog_occluded:
        raise CleanupRejected(
            "A person is covering part of your dog. Please choose a photo where the dog is unobstructed."
        )
    if assessment.human_parts_present != bool(assessment.human_regions):
        raise CleanupRejected("We could not locate the dog and people confidently. Please try another photo.")
    # Localization is required only when removing pixels. A clean original can be
    # independently verified without trusting approximate dog/face coordinates.
    if assessment.human_parts_present and (
        assessment.dog_box is None
        or assessment.face_chest_box is None
        or not assessment.dog_box.contains(assessment.face_chest_box)
    ):
        raise CleanupRejected("We could not locate the dog and people confidently. Please try another photo.")


def encode_references(image: Image.Image, face_box: tuple) -> tuple[bytes, bytes, bytes]:
    def png(source: Image.Image, level: int) -> bytes:
        output = io.BytesIO()
        source.save(output, format="PNG", compress_level=level)
        return output.getvalue()

    def pair(level: int) -> tuple[bytes, bytes]:
        reference = png(image, level)
        face = reference if face_box == (0, 0, *image.size) else png(image.crop(face_box), level)
        return reference, face

    level = settings.photo_reference_png_compression_level
    reference, face = pair(level)
    # Faster PNG compression is lossless but can produce larger files. Preserve
    # the previous acceptance boundary by retrying the old level before rejecting.
    if level < 6 and len(reference) + len(face) > settings.photo_cleanup_max_reference_bytes:
        reference, face = pair(6)
    if len(reference) + len(face) > settings.photo_cleanup_max_reference_bytes:
        raise CleanupRejected("This photo is too large to prepare at full detail. Please try a different photo.")
    thumbnail = image.copy()
    thumbnail.thumbnail((640, 640), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    thumbnail.save(output, format="JPEG", quality=85)
    return reference, face, output.getvalue()


class PhotoCleanupService:
    def __init__(self, *, vision=None, worker=None) -> None:
        self.vision = vision if vision is not None else CleanupVision()
        self.worker = worker if worker is not None else mask_worker
        self.metrics: list[ValidationMetric] = []

    async def prepare(self, *, data: bytes, content_type: str | None, deadline: float | None = None) -> PreparedPhoto:
        started = time.monotonic()
        deadline = deadline or started + settings.photo_cleanup_timeout_seconds
        outcome = "unavailable"
        try:
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                result = await self._prepare(data, content_type, deadline)
            outcome = "accepted"
            return result
        except TimeoutError as exc:
            raise CleanupUnavailable("Photo cleanup timed out. Please try again later.") from exc
        except CleanupRejected:
            outcome = "rejected"
            raise
        except CleanupUnavailable:
            raise
        except Exception as exc:
            raise CleanupUnavailable("Photo cleanup is temporarily unavailable. Please try again later.") from exc
        finally:
            self.metrics.extend(self.vision.metrics)
            self.metrics.append(
                ValidationMetric(
                    "upload_cleanup_complete",
                    {
                        "outcome": outcome,
                        "latency_ms": round((time.monotonic() - started) * 1000),
                    },
                )
            )

    async def _prepare(self, data: bytes, content_type: str | None, deadline: float) -> PreparedPhoto:
        original = await asyncio.to_thread(decode_photo, data, content_type)
        assessment = await self.vision.assess(original)
        validate_assessment(assessment)
        people = [padded_box(region, original.size, 0.02) for region in assessment.human_regions]
        method = "none"
        origin = (0, 0)
        candidate = original
        windows = []
        if people:
            dog = padded_box(assessment.dog_box, original.size)
            excluded = [((left + right) / 2, (top + bottom) / 2) for left, top, right, bottom in people]
            if not any(intersects(dog, person) for person in people):
                try:
                    mask = await asyncio.to_thread(
                        self.worker.segment, original, assessment.dog_box.pixels(original.size),
                        excluded, deadline - 25,
                    )
                    validate_crop_boundary(mask, dog, original.size)
                    candidate = await asyncio.to_thread(original.crop, dog)
                    origin = dog[:2]
                    method = "crop"
                except CleanupRejected:
                    # An uncertain dog silhouette cannot justify a crop. A separate
                    # person-part mask may still be safe, subject to all its own checks.
                    pass
            if method == "none":
                candidate, windows = await self._remove_people(original, assessment, deadline)
                method = "mask"
        if min(candidate.size) < settings.min_image_side_px:
            raise CleanupRejected("Your dog is too small in this photo after cropping. Please use a closer photo.")
        bounds = (*origin, origin[0] + candidate.width, origin[1] + candidate.height)
        # Model boxes can clip a crown/ear even after padding. Uncropped references
        # keep full native face context, including when only human pixels are masked.
        face = (bounds if method in {"none", "mask"}
                else face_reference_box(assessment.face_chest_box, original.size, bounds))
        relative_face = (face[0] - origin[0], face[1] - origin[1], face[2] - origin[0], face[3] - origin[1])
        images = [
            ("Original photo", original),
            ("Prepared reference", candidate),
            ("Prepared face/chest reference", candidate.crop(relative_face)),
        ]
        if method != "none":
            # Inspect original-resolution detail windows wherever people approach the dog,
            # plus the face. Each window is at most 1024px, so verification does not shrink it.
            if not windows:
                windows = detail_windows([assessment.face_chest_box.pixels(original.size), *people], original.size)
            after_views = [candidate]
            for window in windows:
                left, top, right, bottom = window
                images.append(("BEFORE detail", original.crop(window)))
                # PIL fills areas outside the crop with black; explicitly use the neutral background.
                after = Image.new("RGB", (right - left, bottom - top), BACKGROUND)
                after.paste(candidate, (origin[0] - left, origin[1] - top))
                images.append(("AFTER same detail", after))
                after_views.append(after)
            # Do not show the original or tell this inspector cleanup succeeded.
            # This separate inventory catches disconnected legs/clothing missed by
            # the before/after identity verifier. Neither check can override the other.
            remaining = await self.vision.inspect_humans(after_views)
            self.metrics.append(ValidationMetric("upload_cleanup_human_check", {
                "remaining_parts": len(remaining.human_parts), "uncertain": remaining.uncertain,
            }))
            if remaining.uncertain:
                raise CleanupRejected("We could not verify removal of every human part. Please try another photo.")
            if remaining.human_parts:
                raise CleanupRejected(
                    "A person or body part is still visible in the prepared photo. Please try another photo."
                )
        verified = await self.vision.verify(images)
        failures = verification_failures(verified)
        self.metrics.append(
            ValidationMetric(
                "upload_cleanup_verification",
                {"method": method, "failed_checks": failures, "quality_score": verified.quality_score},
            )
        )
        if failures:
            raise CleanupRejected(verification_error(failures))
        reference, face_data, thumbnail = await asyncio.to_thread(encode_references, candidate, relative_face)
        self.metrics.append(
            ValidationMetric(
                "upload_cleanup_prepared",
                {
                    "method": method,
                    "width": candidate.width,
                    "height": candidate.height,
                    "reference_bytes": len(reference),
                    "face_bytes": len(face_data),
                    "face_reference_mode": "full_context" if face == bounds else "crop",
                },
            )
        )
        return PreparedPhoto(
            reference,
            face_data,
            thumbnail,
            method,
            ValidationResult(
                allowed=True,
                dog_count=1,
                human_count=0,
                quality_score=verified.quality_score,
                face_visible=True,
            ),
            *candidate.size,
        )

    async def _remove_people(self, original, assessment, deadline):
        # Expand the original detections to include partially hidden/disconnected
        # limbs. Native detail windows have explicit offsets for coordinate mapping.
        regions = [padded_box(region, original.size, .15) for region in assessment.human_regions]
        windows = detail_windows(regions, original.size)
        inspection = await self.vision.inspect_humans([original, *[original.crop(w) for w in windows]])
        prompts = part_prompts(inspection, windows, original.size)
        removal = await asyncio.to_thread(
            mask_people, original, prompts, assessment.face_chest_box.pixels(original.size), self.worker, deadline - 20,
        )
        validate_mask(removal, original.size)
        # Verify all changed pixels as well as the original human regions. If that
        # exceeds the detail limit, reject instead of skipping a boundary.
        windows = detail_windows([*regions, removal.getbbox()], original.size)
        candidate = await asyncio.to_thread(
            Image.composite, Image.new("RGB", original.size, BACKGROUND), original, removal,
        )
        if "icc_profile" in original.info:
            candidate.info["icc_profile"] = original.info["icc_profile"]
        return candidate, windows
