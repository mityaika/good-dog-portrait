from __future__ import annotations

import io
import random

import pytest
from PIL import Image, ImageFilter
from test_reference_policy import photo

from app.config import settings
from app.services.cleanup_types import CleanupRejected
from app.services.photo_cleanup import decode_photo, encode_references


@pytest.mark.parametrize("face_box", [(0, 0, 2050, 800), (500, 100, 1100, 700)])
@pytest.mark.parametrize("level", [1, 3])
def test_fast_png_preserves_native_pixels_and_thumbnail(monkeypatch, face_box, level):
    image = decode_photo(photo(), "image/jpeg")
    monkeypatch.setattr(settings, "photo_reference_png_compression_level", 6)
    baseline = encode_references(image, face_box)
    monkeypatch.setattr(settings, "photo_reference_png_compression_level", level)
    fast = encode_references(image, face_box)
    assert baseline[2] == fast[2]
    for before, after, expected in zip(baseline[:2], fast[:2], (image, image.crop(face_box)), strict=True):
        decoded = Image.open(io.BytesIO(after))
        assert decoded.size == expected.size and decoded.mode == expected.mode
        assert decoded.tobytes() == expected.tobytes() == Image.open(io.BytesIO(before)).tobytes()


@pytest.mark.parametrize("level", [1, 3])
def test_fast_png_retries_old_compression_at_existing_size_boundary(monkeypatch, level):
    # Textured pixels exercise a real larger-file case. Flat fills can be
    # marginally smaller at level 3 than level 6, depending on the zlib build.
    image = Image.frombytes("RGB", (600, 600), random.Random(20261015).randbytes(600 * 600 * 3))
    image = image.filter(ImageFilter.GaussianBlur(2))
    box = (0, 0, *image.size)
    monkeypatch.setattr(settings, "photo_reference_png_compression_level", 6)
    baseline = encode_references(image, box)
    baseline_size = len(baseline[0]) + len(baseline[1])
    monkeypatch.setattr(settings, "photo_reference_png_compression_level", level)
    fast = encode_references(image, box)
    assert len(fast[0]) + len(fast[1]) > baseline_size
    monkeypatch.setattr(settings, "photo_cleanup_max_reference_bytes", baseline_size)
    assert encode_references(image, box) == baseline
    monkeypatch.setattr(settings, "photo_cleanup_max_reference_bytes", baseline_size - 1)
    with pytest.raises(CleanupRejected):
        encode_references(image, box)
