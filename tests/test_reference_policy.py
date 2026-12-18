from __future__ import annotations

import asyncio
import io
import time

import pytest
from PIL import Image, ImageOps

from app.config import settings
from app.services.artwork_verification import (
    ArtworkAssessment,
    ArtworkHumanInspection,
    ArtworkRejected,
    ArtworkVerificationService,
)
from app.services.cleanup_types import CleanupRejected, CleanupUnavailable
from app.services.face_privacy import FacePrivacyService, redact_faces
from app.services.reference_preparation import ReferenceAssessment, ReferencePreparationService


def photo(size=(2050, 800), orientation=None):
    image = Image.new("RGB", size, (61, 119, 193))
    image.paste((208, 170, 71), (size[0] // 3, 80, size[0] // 2, 500))
    output = io.BytesIO()
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    image.save(output, format="JPEG", exif=exif)
    return output.getvalue()


class Vision:
    def __init__(self, **changes):
        self.metrics = []
        self.result = ReferenceAssessment(**({
            "dog_count": 1, "other_animal_count": 0, "human_count": 1, "face_visible": True,
            "identifying_features_obstructed": False, "quality_score": 90, "is_real_photo": True, "uncertain": False,
        } | changes))
        self.seen = []

    async def assess_reference(self, image):
        self.seen.append(image.copy())
        return self.result


@pytest.mark.parametrize("orientation", [None, 6])
def test_people_allowed_and_native_png_pixels_preserved(orientation):
    data = photo(orientation=orientation)
    original = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    vision = Vision()
    prepared = asyncio.run(ReferencePreparationService(vision=vision).prepare(data=data, content_type="image/jpeg"))
    assert prepared.validation.allowed and prepared.validation.human_count == 1
    assert prepared.method == "none"
    for result in (prepared.reference, prepared.face):
        decoded = Image.open(io.BytesIO(result))
        assert decoded.format == "PNG" and decoded.size == original.size
        assert decoded.tobytes() == original.tobytes()
    assert len(vision.seen) == 1


@pytest.mark.parametrize("changes", [
    {"dog_count": 0}, {"dog_count": 2}, {"other_animal_count": 1}, {"face_visible": False},
    {"identifying_features_obstructed": True}, {"quality_score": 69}, {"uncertain": True}, {"is_real_photo": False},
])
def test_dog_identity_and_quality_rejections(changes):
    with pytest.raises(CleanupRejected):
        asyncio.run(ReferencePreparationService(vision=Vision(**changes)).prepare(
            data=photo(), content_type="image/jpeg",
        ))


def test_privacy_happens_before_provider_and_preserves_unmasked_pixels():
    data = photo()
    original = Image.open(io.BytesIO(data)).convert("RGB")
    vision = Vision()

    class Privacy:
        def prepare(self, image, deadline):
            assert not vision.seen
            return redact_faces(image, [(1700, 100, 1800, 200)], [(600, 200, 1050, 600)])

    prepared = asyncio.run(ReferencePreparationService(vision=vision, privacy=Privacy()).prepare(
        data=data, content_type="image/jpeg", mask_human_faces=True,
    ))
    assert prepared.faces_masked == 1 and prepared.face_privacy_requested and prepared.method == "mask"
    candidate = Image.open(io.BytesIO(prepared.reference))
    assert candidate.getpixel((1750, 150)) == (240, 237, 229)
    assert candidate.crop((0, 0, 1500, 800)).tobytes() == original.crop((0, 0, 1500, 800)).tobytes()
    assert vision.seen[0].tobytes() == candidate.tobytes()


def test_privacy_unavailable_never_sends_original(monkeypatch):
    monkeypatch.setattr(settings, "photo_face_privacy_model_dir", "")
    vision = Vision()
    with pytest.raises(CleanupUnavailable):
        asyncio.run(ReferencePreparationService(vision=vision, privacy=FacePrivacyService()).prepare(
            data=photo(), content_type="image/jpeg", mask_human_faces=True,
        ))
    assert not vision.seen


@pytest.mark.parametrize("dogs", [[], [(20, 20, 600, 600)]])
def test_privacy_rejects_missing_dog_or_face_overlap(dogs):
    with pytest.raises(CleanupRejected):
        redact_faces(Image.new("RGB", (800, 800)), [(100, 100, 200, 200)], dogs)


def test_pinned_nanodet_three_heads_map_letterbox_back_to_native_pixels():
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    heads = []
    for stride in (8, 16, 32):
        count = (416 // stride) ** 2
        heads.extend([np.zeros((1, count, 80), np.float32), np.zeros((1, count, 32), np.float32)])
    heads[0][0, 25 * 52 + 25, 16] = .9

    class Model:
        def setInput(self, value):
            assert value.shape == (1, 3, 416, 416)

        def getUnconnectedOutLayersNames(self):
            return list(range(6))

        def forward(self, names):
            return heads

    service = FacePrivacyService()
    service.dog_model = Model()
    boxes = service._dogs(Image.new("RGB", (832, 416)))
    assert len(boxes) == 1
    assert boxes[0] == pytest.approx((351, 143, 463, 255))


def test_reference_deadline_and_attachment_limits(monkeypatch):
    with pytest.raises(CleanupUnavailable):
        asyncio.run(ReferencePreparationService(vision=Vision()).prepare(
            data=photo(), content_type="image/jpeg", deadline=time.monotonic() - 1,
        ))
    monkeypatch.setattr(settings, "photo_cleanup_max_reference_bytes", 1024)
    with pytest.raises(CleanupRejected):
        asyncio.run(ReferencePreparationService(vision=Vision()).prepare(data=photo(), content_type="image/jpeg"))


ARTWORK_PASS = dict(dog_count=1, other_animal_count=0, human_remnants=False, identity_matches=True,
                    anatomy_sound=True, face_complete=True, visible_text=False, uncertain=False,
                    text_checks=[{"view": view, "mark": "none"} for view in (1, 2, 3)])


@pytest.mark.parametrize("change", [
    {}, {"human_remnants": True}, {"dog_count": 2}, {"other_animal_count": 1}, {"identity_matches": False},
    {"anatomy_sound": False}, {"face_complete": False}, {"visible_text": True}, {"uncertain": True},
    *(pytest.param({"text_checks": [*ARTWORK_PASS["text_checks"][:2], {"view": 3, "mark": mark}]},
                   id=f"last-crop-{mark}")
      for mark in ("lettering", "digits", "signature", "watermark", "uncertain")),
])
def test_artwork_inspection_covers_output_at_native_scale_and_fails_closed(change):
    labels = ["View 1: ARTWORK full view", "View 2: ARTWORK native detail", "View 3: ARTWORK native detail"]

    class Inspector:
        metrics = []

        async def _request(self, prompt, images, schema, **kwargs):
            if schema is ArtworkHumanInspection:
                assert [label for label, _ in images] == labels
                assert kwargs["stage"] == "artwork_human_inspection"
                return ArtworkHumanInspection(inspected_views=[1, 2, 3], human_parts=[], uncertain=False)
            assert images[0][0].startswith("SOURCE") and "View" not in images[0][0]
            assert [label for label, _ in images[1:]] == labels
            assert images[2][1].size == (1024, 1024) and images[3][1].size == (1024, 1024)
            assert kwargs["stage"] == "artwork_verification"
            return ArtworkAssessment(**(ARTWORK_PASS | change))

    verifier = ArtworkVerificationService(vision=Inspector())
    if change:
        with pytest.raises(ArtworkRejected):
            verifier.verify(data=photo((1024, 1536)), reference=photo(), stage="preview")
    else:
        verifier.verify(data=photo((1024, 1536)), reference=photo(), stage="preview")
    assert verifier.metrics[-1].payload["outcome"] == ("rejected" if change else "accepted")


@pytest.mark.parametrize("parts,uncertain,views,error", [
    (["Bare human hand at top right"], False, [1, 2, 3], ArtworkRejected),
    ([], True, [1, 2, 3], ArtworkRejected),
    ([], False, [1, 2], CleanupUnavailable),
    ([], False, [1, 1, 2, 3], CleanupUnavailable),
])
def test_sequential_human_inventory_blocks_identity_check(monkeypatch, parts, uncertain, views, error):
    monkeypatch.setattr(settings, "openai_artwork_parallel_fast", False)

    class Inspector:
        metrics = []

        async def _request(self, prompt, images, schema, **kwargs):
            assert schema is ArtworkHumanInspection
            assert all("SOURCE" not in label for label, _ in images)
            return schema(inspected_views=views, human_parts=parts, uncertain=uncertain)

    with pytest.raises(error):
        ArtworkVerificationService(vision=Inspector()).verify(
            data=photo((1024, 1536)), reference=photo(), stage="final",
        )
