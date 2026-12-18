from __future__ import annotations

import asyncio
import io
import time

import pytest
from PIL import Image, ImageDraw, ImageOps

from app.config import Settings, settings
from app.services.cleanup_types import (
    Box,
    CleanupRejected,
    CleanupUnavailable,
    HumanInspection,
    HumanPart,
    ImagePoint,
    PhotoAssessment,
    PhotoVerification,
)
from app.services.dog_mask import DogMaskWorker, verify_checkpoint
from app.services.photo_cleanup import (
    BACKGROUND,
    PhotoCleanupService,
    decode_photo,
    face_reference_box,
    padded_box,
    validate_crop_boundary,
)


def box(left=0.3, top=0.2, right=0.7, bottom=0.8):
    return Box(left=left, top=top, right=right, bottom=bottom)


def assessment(**updates):
    return PhotoAssessment(
        **{
            "dog_count": 1,
            "other_animal_count": 0,
            "human_parts_present": False,
            "human_regions": [],
            "dog_box": box(),
            "face_chest_box": box(0.4, 0.25, 0.6, 0.55),
            "face_visible": True,
            "quality_score": 90,
            "dog_occluded": False,
            "uncertain": False,
            "is_real_photo": True,
            **updates,
        }
    )


def verification(**updates):
    return PhotoVerification(
        **{
            "one_dog": True,
            "no_human_parts": True,
            "no_other_animals": True,
            "face_visible": True,
            "all_visible_dog_preserved": True,
            "face_reference_complete": True,
            "boundaries_clean": True,
            "uncertain": False,
            "quality_score": 90,
            **updates,
        }
    )


def picture(size=(1600, 1600), *, rotated=False, profile=None):
    image = Image.new("RGB", size, (222, 223, 225))
    draw = ImageDraw.Draw(image)
    for x in range(0, size[0], 13):
        draw.line((x, 0, x, size[1]), fill=(x % 256, 61, 107))
    output = io.BytesIO()
    exif = Image.Exif()
    if rotated:
        exif[274] = 6
    image.save(output, format="PNG", exif=exif, icc_profile=profile)
    return output.getvalue()


class Vision:
    def __init__(self, assessed=None, verified=None):
        self.assessed = assessed or assessment()
        self.verified = verified or verification()
        self.metrics = []
        self.images = []
        self.assess_calls = 0

    async def assess(self, image):
        self.assess_calls += 1
        self.original_size = image.size
        self.original_image = image
        return self.assessed

    async def verify(self, images):
        self.images = images
        return self.verified

    async def inspect_humans(self, images):
        parts = []
        if images[0] is self.original_image:
            for region in self.assessed.human_regions:
                parts.append(HumanPart(view=1, description="Synthetic human region", box=region,
                                       point=ImagePoint(x=(region.left + region.right) / 2,
                                                        y=(region.top + region.bottom) / 2)))
        return HumanInspection(inspected_views=list(range(1, len(images) + 1)), human_parts=parts, uncertain=False)


class Worker:
    def __init__(self, mask=None, error=None):
        self.calls = 0
        self.mask = mask
        self.error = error

    def segment(self, original, dog_box, excluded, deadline, *, included=None):
        self.calls += 1
        if self.error:
            raise self.error
        if self.mask is not None:
            return self.mask
        mask = Image.new("L", original.size)
        ImageDraw.Draw(mask).rectangle(dog_box, fill=255)
        return mask


def prepare(data=None, *, vision=None, worker=None):
    return asyncio.run(
        PhotoCleanupService(
            vision=vision or Vision(), worker=worker or Worker()
        ).prepare(
            data=data or picture(),
            content_type="image/png",
        )
    )


@pytest.mark.parametrize("rotated", [False, True])
def test_native_png_reference_and_face_preserve_every_pixel(rotated):
    data = picture((2600, 1900), rotated=rotated)
    vision = Vision()
    result = prepare(data, vision=vision)
    with Image.open(io.BytesIO(data)) as source:
        original = ImageOps.exif_transpose(source).convert("RGB")
    with (
        Image.open(io.BytesIO(result.reference)) as reference,
        Image.open(io.BytesIO(result.face)) as face,
    ):
        assert reference.format == face.format == "PNG"
        assert reference.size == original.size == vision.original_size
        assert reference.tobytes() == original.tobytes()
        assert face.size == original.size
        assert face.tobytes() == original.tobytes()
    with Image.open(io.BytesIO(result.thumbnail)) as thumb:
        assert max(thumb.size) <= 640
    assert result.method == "none"


def test_face_context_keeps_closeups_and_clips_to_the_prepared_canvas():
    assert face_reference_box(box(0.1, 0.1, 0.7, 0.7), (1000, 800), (0, 0, 1000, 800)) == (0, 0, 1000, 800)
    assert face_reference_box(box(0.4, 0.25, 0.6, 0.55), (1000, 1000), (0, 0, 1000, 1000)) == (250, 100, 750, 700)
    assert face_reference_box(box(0.4, 0.25, 0.6, 0.55), (1000, 1000), (300, 200, 700, 800)) == (300, 200, 700, 800)


@pytest.mark.parametrize(
    "updates,message,failed_check",
    [
        ({"quality_score": 9}, "sharper", "quality_score"),
        ({"quality_score": 69}, "sharper", "quality_score"),
        ({"face_reference_complete": False}, "complete face", "face_reference_complete"),
        ({"all_visible_dog_preserved": False}, "preserve all visible dog details", "all_visible_dog_preserved"),
        ({"no_human_parts": False}, "person or body part", "no_human_parts"),
        ({"uncertain": True}, "confidently", "uncertain"),
    ],
)
def test_verification_reports_actual_failure_and_does_not_rescale_scores(updates, message, failed_check):
    service = PhotoCleanupService(vision=Vision(verified=verification(**updates)), worker=Worker())
    with pytest.raises(CleanupRejected, match=message):
        asyncio.run(service.prepare(data=picture(), content_type="image/png"))
    metric = next(item for item in service.metrics if item.event_name == "upload_cleanup_verification")
    assert metric.payload["failed_checks"] == [failed_check]
    assert metric.payload["quality_score"] == updates.get("quality_score", 90)


def test_clear_human_free_photo_keeps_original_and_skips_masking():
    worker = Worker(error=AssertionError("No people means no masking"))
    result = prepare(vision=Vision(verified=verification(quality_score=90)), worker=worker)
    assert result.validation.allowed and result.validation.quality_score == 90
    assert result.method == "none" and worker.calls == 0


@pytest.mark.parametrize("updates", [
    {"dog_box": None},
    {"face_chest_box": None},
    {"dog_box": None, "face_chest_box": None},
    {"face_chest_box": box(0.55, 0.05, 0.9, 0.5)},
])
def test_clean_photo_with_inconsistent_coordinates_keeps_full_context_and_is_verified(updates):
    vision = Vision(assessment(**updates))
    worker = Worker(error=AssertionError("No source pixels should be removed"))
    data = picture((2200, 1800))
    result = prepare(data, vision=vision, worker=worker)
    original = decode_photo(data, "image/png")
    assert result.reference == result.face
    with Image.open(io.BytesIO(result.face)) as face:
        assert face.size == original.size and face.tobytes() == original.tobytes()
    assert worker.calls == 0 and len(vision.images) == 3
    assert vision.images[1][1].tobytes() == vision.images[2][1].tobytes() == original.tobytes()


def test_inconsistent_clean_coordinates_do_not_bypass_independent_human_check():
    with pytest.raises(CleanupRejected, match="person or body part"):
        prepare(vision=Vision(assessment(dog_box=None), verification(no_human_parts=False)))


@pytest.mark.parametrize("rotated", [False, True])
def test_crop_preserves_native_pixels_after_local_boundary_check(rotated):
    vision = Vision(
        assessment(human_parts_present=True, human_regions=[box(0.0, 0.1, 0.1, 0.3)])
    )
    worker = Worker()
    data = picture((2600, 1900), rotated=rotated)
    result = prepare(data, vision=vision, worker=worker)
    original = decode_photo(data, "image/png")
    crop = padded_box(vision.assessed.dog_box, original.size)
    with Image.open(io.BytesIO(result.reference)) as image:
        assert image.tobytes() == original.crop(crop).tobytes()
        assert image.size == (crop[2] - crop[0], crop[3] - crop[1])
    assert result.method == "crop" and worker.calls == 1
    face = face_reference_box(vision.assessed.face_chest_box, original.size, crop)
    with Image.open(io.BytesIO(result.face)) as face_image:
        assert face_image.size == (face[2] - face[0], face[3] - face[1])
        assert face_image.tobytes() == original.crop(face).tobytes()
    assert len(vision.images) > 2
    assert all(max(image.size) <= 1024 for _, image in vision.images[3:])


def test_crop_rejects_a_dog_feature_outside_the_coarse_detection_even_if_vision_would_approve():
    mask = Image.new("L", (1600, 1600))
    ImageDraw.Draw(mask).rectangle((480, 80, 1120, 1280), fill=255)
    vision = Vision(assessment(human_parts_present=True, human_regions=[box(0.0, 0.1, 0.1, 0.3)]))
    with pytest.raises(CleanupRejected):
        prepare(vision=vision, worker=Worker(mask))
    assert not vision.images


@pytest.mark.parametrize("pixels", [(19, 40), (20, 40), (40, 20), (79, 40), (40, 79)])
def test_crop_boundary_rejects_crossing_or_touching_a_new_edge(pixels):
    mask = Image.new("L", (100, 100))
    mask.putpixel(pixels, 255)
    with pytest.raises(CleanupRejected, match="cut off part"):
        validate_crop_boundary(mask, (20, 20, 80, 80), (100, 100))


def test_crop_boundary_preserves_existing_source_edges():
    mask = Image.new("L", (100, 100), 255)
    validate_crop_boundary(mask, (0, 0, 100, 100), (100, 100))


def test_binary_mask_copies_original_pixels_without_blending():
    data = picture(profile=b"synthetic-profile-metadata")
    original = decode_photo(data, "image/png")
    vision = Vision(
        assessment(human_parts_present=True, human_regions=[box(0.68, 0.1, 0.9, 0.3)])
    )
    mask = Image.new("L", original.size)
    ImageDraw.Draw(mask).rectangle(vision.assessed.human_regions[0].pixels(original.size), fill=255)
    result = prepare(data, vision=vision, worker=Worker())
    with Image.open(io.BytesIO(result.reference)) as reference:
        expected = Image.composite(
            Image.new("RGB", original.size, BACKGROUND), original, mask
        )
        assert reference.size == original.size
        assert reference.tobytes() == expected.tobytes()
        assert reference.info["icc_profile"] == original.info["icc_profile"]
    assert result.method == "mask"
    assert result.reference == result.face


@pytest.mark.parametrize(
    "updates",
    [
        {"dog_count": 0},
        {"dog_count": 2},
        {"other_animal_count": 1},
        {"face_visible": False},
        {"dog_occluded": True},
        {"uncertain": True},
        {"quality_score": 69},
        {"is_real_photo": False},
        {"human_parts_present": True},
    ],
)
def test_unsuitable_original_rejected_before_cleanup(updates):
    vision = Vision(assessment(**updates))
    worker = Worker()
    with pytest.raises(CleanupRejected):
        prepare(vision=vision, worker=worker)
    assert not vision.images and worker.calls == 0


@pytest.mark.parametrize("updates", [
    {"dog_box": None}, {"face_chest_box": None},
    {"face_chest_box": box(0.0, 0.0, 0.1, 0.1)},
])
def test_people_removal_still_requires_consistent_coordinates(updates):
    vision = Vision(assessment(human_parts_present=True, human_regions=[box()], **updates))
    worker = Worker()
    with pytest.raises(CleanupRejected, match="locate"):
        prepare(vision=vision, worker=worker)
    assert worker.calls == 0 and not vision.images


@pytest.mark.parametrize(
    "updates",
    [
        {"no_human_parts": False},
        {"all_visible_dog_preserved": False},
        {"face_reference_complete": False},
        {"boundaries_clean": False},
        {"uncertain": True},
        {"one_dog": False},
        {"no_other_animals": False},
        {"face_visible": False},
        {"quality_score": 69},
    ],
)
def test_failed_verification_never_produces_reference(updates):
    with pytest.raises(CleanupRejected):
        prepare(vision=Vision(verified=verification(**updates)))


def test_soft_mask_is_rejected_even_with_binary_extrema():
    mask = Image.new("L", (1600, 1600), 0)
    mask.putpixel((500, 500), 255)
    mask.putpixel((501, 500), 128)
    with pytest.raises(CleanupRejected, match="uncertain"):
        prepare(
            vision=Vision(assessment(human_parts_present=True, human_regions=[box(0.68, 0.1, 0.9, 0.3)])),
            worker=Worker(mask),
        )


def test_resource_limits_happen_before_paid_calls(monkeypatch):
    vision = Vision()
    monkeypatch.setattr(settings, "photo_cleanup_max_pixels", 100_000)
    with pytest.raises(CleanupRejected):
        prepare(vision=vision)
    assert vision.assess_calls == 0


def test_reference_limit_rejects_instead_of_downsampling(monkeypatch):
    monkeypatch.setattr(settings, "photo_cleanup_max_reference_bytes", 100)
    with pytest.raises(CleanupRejected, match="too large"):
        prepare()


@pytest.mark.parametrize(
    "data,mime", [(b"bad", "image/png"), (b"bad", "application/pdf")]
)
def test_bad_input_rejected(data, mime):
    with pytest.raises(CleanupRejected):
        decode_photo(data, mime)


def test_unsupported_decoded_format_rejected_even_with_allowed_mime():
    output = io.BytesIO()
    Image.new("RGB", (800, 800)).save(output, format="BMP")
    with pytest.raises(CleanupRejected, match="JPG, PNG, WEBP, or HEIC"):
        decode_photo(output.getvalue(), "image/png")


@pytest.mark.parametrize(
    "mode,color,format,mime",
    [
        ("I;16", 12345, "PNG", "image/png"),
        ("CMYK", (10, 20, 30, 40), "JPEG", "image/jpeg"),
        ("RGBA", (10, 20, 30, 128), "PNG", "image/png"),
    ],
)
def test_color_formats_that_would_lose_detail_are_rejected(mode, color, format, mime):
    output = io.BytesIO()
    Image.new(mode, (800, 800), color).save(output, format=format)
    with pytest.raises(CleanupRejected):
        decode_photo(output.getvalue(), mime)


def test_missing_worker_fails_closed():
    with pytest.raises(CleanupUnavailable):
        prepare(
            vision=Vision(assessment(human_parts_present=True, human_regions=[box(0.68, 0.1, 0.9, 0.3)])),
            worker=DogMaskWorker(),
        )


def test_deadline_cancels_vision_and_does_not_retry(monkeypatch):
    class SlowVision(Vision):
        async def assess(self, image):
            self.assess_calls += 1
            await asyncio.sleep(10)

    monkeypatch.setattr(settings, "photo_cleanup_timeout_seconds", 0.1)
    vision = SlowVision()
    started = time.monotonic()
    with pytest.raises(CleanupUnavailable, match="timed out"):
        prepare(vision=vision)
    assert time.monotonic() - started < 2
    assert vision.assess_calls <= 1


def test_mask_wait_is_bounded():
    worker = DogMaskWorker()
    worker._lock.acquire()
    try:
        started = time.monotonic()
        with pytest.raises(CleanupUnavailable, match="busy"):
            worker.segment(
                Image.new("RGB", (10, 10)), (0, 0, 10, 10), [], started + 0.05
            )
        assert time.monotonic() - started < 1
    finally:
        worker._lock.release()


def test_checkpoint_tampering_rejected(tmp_path):
    checkpoint = tmp_path / "model.pt"
    checkpoint.write_bytes(b"not the pinned model")
    with pytest.raises(ValueError, match="checksum"):
        verify_checkpoint(str(checkpoint))


def test_cleanup_requires_real_verification_configuration():
    with pytest.raises(ValueError, match="requires OPENAI"):
        Settings(
            _env_file=None, photo_cleanup_enabled=True, openai_validation_enabled=False
        )
