from __future__ import annotations

import asyncio
import io

import pytest
from PIL import Image, ImageChops, ImageOps
from test_reference_policy import Vision

from app.config import Settings, settings
from app.services.cleanup_types import CleanupRejected
from app.services.photo_cleanup import decode_photo
from app.services.reference_preparation import ReferencePreparationService


def phone_photo(size=(1536, 1024), *, mpo=True, orientation=1):
    image = Image.new("RGB", size, (43, 119, 181))
    image.paste((210, 92, 37), (0, 0, size[0] // 3, size[1] // 2))
    exif = Image.Exif()
    exif[274] = orientation
    output = io.BytesIO()
    options = {"save_all": True, "append_images": [Image.new("L", (32, 24), 127)]} if mpo else {}
    image.save(output, format="MPO" if mpo else "JPEG", exif=exif,
               icc_profile=b"synthetic-color-profile", **options)
    return output.getvalue()


@pytest.mark.parametrize("mpo", [False, True])
@pytest.mark.parametrize("orientation", [1, 6, 8])
def test_phone_primary_photo_keeps_every_oriented_pixel_and_color_profile(mpo, orientation):
    data = phone_photo(mpo=mpo, orientation=orientation)
    with Image.open(io.BytesIO(data)) as source:
        assert source.format == ("MPO" if mpo else "JPEG")
        if mpo:
            assert source.n_frames == 2
        original = ImageOps.exif_transpose(source).convert("RGB")
    vision = Vision()
    prepared = asyncio.run(ReferencePreparationService(vision=vision).prepare(data=data, content_type="image/jpeg"))
    assert prepared.validation.allowed
    assert (prepared.width, prepared.height) == original.size
    for content in (prepared.reference, prepared.face):
        with Image.open(io.BytesIO(content)) as reference:
            assert reference.format == "PNG"
            assert reference.size == original.size
            assert ImageChops.difference(reference, original).getbbox() is None
            assert reference.info["icc_profile"] == b"synthetic-color-profile"
    assert vision.seen[0].size == original.size


@pytest.mark.parametrize("size", [(5712, 4284), (8064, 6048)])
def test_24_and_48_megapixel_phone_photos_keep_native_resolution(size, monkeypatch):
    monkeypatch.delenv("PHOTO_CLEANUP_MAX_PIXELS", raising=False)
    limit = Settings(_env_file=None).photo_cleanup_max_pixels
    assert size[0] * size[1] <= limit == 50_000_000
    monkeypatch.setattr(settings, "photo_cleanup_max_pixels", limit)
    data = phone_photo(size, orientation=6)
    prepared = asyncio.run(ReferencePreparationService(vision=Vision()).prepare(data=data, content_type="image/jpeg"))
    with Image.open(io.BytesIO(data)) as source:
        original = ImageOps.exif_transpose(source).convert("RGB")
    with Image.open(io.BytesIO(prepared.reference)) as reference:
        assert reference.size == original.size == size[::-1]
        assert ImageChops.difference(reference, original).getbbox() is None


@pytest.mark.parametrize("format,mime", [("PNG", "image/png"), ("WEBP", "image/webp")])
def test_animated_images_still_rejected(format, mime):
    output = io.BytesIO()
    Image.new("RGB", (600, 600), "red").save(
        output, format=format, save_all=True, append_images=[Image.new("RGB", (600, 600), "blue")],
        duration=100, loop=0,
    )
    with pytest.raises(CleanupRejected, match="animation.*single still photo"):
        decode_photo(output.getvalue(), mime)


def test_decoded_pixel_limit_is_enforced_before_vision_and_without_resizing(monkeypatch):
    vision = Vision()
    monkeypatch.setattr(settings, "photo_cleanup_max_pixels", 1_000_000)
    with pytest.raises(CleanupRejected, match="up to 1 megapixels"):
        asyncio.run(ReferencePreparationService(vision=vision).prepare(
            data=phone_photo(), content_type="image/jpeg",
        ))
    assert not vision.seen


def test_pixel_limit_accepts_exact_boundary(monkeypatch):
    monkeypatch.setattr(settings, "photo_cleanup_max_pixels", 1536 * 1024)
    assert decode_photo(phone_photo(), "image/jpeg").size == (1536, 1024)


def test_explicit_mpo_content_type_uses_primary_photo():
    assert decode_photo(phone_photo(), "image/mpo").size == (1536, 1024)


def test_file_limit_is_enforced_before_decoding(monkeypatch):
    monkeypatch.setattr(settings, "max_upload_bytes", 1024 * 1024)
    with pytest.raises(CleanupRejected, match="file is too large.*1 MB"):
        decode_photo(b"x" * (1024 * 1024 + 1), "image/jpeg")


@pytest.mark.parametrize("max_pixels", [500_000, 1_000_000])
def test_decompression_bombs_return_an_actionable_limit_message(monkeypatch, max_pixels):
    data = phone_photo()
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", max_pixels)
    with pytest.raises(CleanupRejected, match="too large to process at full detail"):
        decode_photo(data, "image/jpeg")


def test_corrupt_photo_has_export_and_retry_instructions():
    with pytest.raises(CleanupRejected, match="couldn't read.*Export a new JPG, PNG, or WEBP"):
        decode_photo(b"not a photograph", "image/jpeg")
