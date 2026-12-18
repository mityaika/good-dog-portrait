from __future__ import annotations

import asyncio
import time

import pytest
from PIL import Image, ImageDraw

from app.services.cleanup_types import (
    Box,
    CleanupRejected,
    CleanupUnavailable,
    HumanInspection,
    HumanPart,
    ImagePoint,
)
from app.services.cleanup_vision import CleanupVision
from app.services.people_mask import detail_windows, mask_people, part_prompts


def part(view=1, bounds=(.2, .3, .4, .5), point=(.3, .4)):
    return HumanPart(view=view, description="human leg", box=Box(
        left=bounds[0], top=bounds[1], right=bounds[2], bottom=bounds[3],
    ), point=ImagePoint(x=point[0], y=point[1]))


def test_crop_local_coordinates_map_to_native_oriented_pixels():
    result = HumanInspection(inspected_views=[1, 2], human_parts=[part(view=2)], uncertain=False)
    prompts = part_prompts(result, [(1000, 2000, 1500, 2800)], (3000, 4000))
    assert prompts == [((1100, 2240, 1200, 2400), (1150., 2320.))]


@pytest.mark.parametrize("views", [[1], [1, 1], [1, 2, 3]])
def test_missing_duplicate_or_unknown_views_cannot_approve(views):
    result = HumanInspection(inspected_views=views, human_parts=[part()], uncertain=False)
    with pytest.raises(CleanupUnavailable):
        part_prompts(result, [(0, 0, 500, 800)], (3000, 4000))


def test_details_cover_the_entire_region_without_resizing():
    region = (700, 500, 1800, 2500)
    windows = detail_windows([region], (3072, 4080))
    coverage = Image.new("1", (3072, 4080))
    for left, top, right, bottom in windows:
        assert right - left <= 1024 and bottom - top <= 1024
        ImageDraw.Draw(coverage).rectangle((left, top, right - 1, bottom - 1), fill=1)
    assert coverage.crop(region).getextrema() == (1, 1)
    assert len(windows) <= 6


def test_excess_detail_is_rejected_instead_of_dropped():
    with pytest.raises(CleanupRejected, match="too much"):
        detail_windows([(0, 0, 4000, 5000)], (4000, 5000))


class PartsWorker:
    def __init__(self, mode="parts"):
        self.mode = mode
        self.calls = []

    def segment(self, image, box, excluded, deadline, *, included):
        self.calls.append((image.size, box, included))
        mask = Image.new("L", image.size)
        if self.mode == "parts":
            ImageDraw.Draw(mask).rectangle(box, fill=255)
        elif self.mode == "spill":
            ImageDraw.Draw(mask).rectangle((0, 0, *image.size), fill=255)
        elif self.mode == "soft":
            mask.putpixel((int(included[0][0]), int(included[0][1])), 128)
        return mask


def test_disconnected_legs_are_union_of_independent_masks_without_expansion():
    image = Image.new("RGB", (1000, 1000))
    worker = PartsWorker()
    prompts = [((100, 600, 160, 700), (130, 650)), ((500, 600, 560, 700), (530, 650))]
    mask = mask_people(image, prompts, (350, 100, 450, 250), worker, time.monotonic() + 5)
    expected = Image.new("L", image.size)
    for bounds, _ in prompts:
        ImageDraw.Draw(expected).rectangle(bounds, fill=255)
    assert mask.tobytes() == expected.tobytes()
    assert len(worker.calls) == 2
    assert mask.getpixel((300, 650)) == 0  # Space between legs/dog fur is untouched.


@pytest.mark.parametrize("mode", ["spill", "soft", "empty"])
def test_uncertain_partial_or_empty_masks_fail(mode):
    with pytest.raises(CleanupRejected):
        mask_people(Image.new("RGB", (1000, 1000)), [((100, 600, 160, 700), (130, 650))],
                    (350, 100, 450, 250), PartsWorker(mode), time.monotonic() + 5)


def test_face_intersection_rejected_before_inference():
    worker = PartsWorker()
    with pytest.raises(CleanupRejected, match="face"):
        mask_people(Image.new("RGB", (1000, 1000)), [((100, 100, 200, 200), (150, 150))],
                    (100, 100, 200, 200), worker, time.monotonic() + 5)
    assert not worker.calls


def test_expired_part_deadline_starts_no_inference():
    worker = PartsWorker()
    with pytest.raises(CleanupUnavailable, match="timed out"):
        mask_people(Image.new("RGB", (1000, 1000)), [((100, 100, 200, 200), (150, 150))],
                    (350, 100, 450, 250), worker, 0)
    assert not worker.calls


def test_human_inspection_supplies_only_candidates_and_requires_all_views(monkeypatch):
    images = [Image.new("RGB", (800, 800)), Image.new("RGB", (500, 500))]
    vision = CleanupVision()
    seen = []

    async def request(prompt, supplied, schema):
        seen.extend(supplied)
        return HumanInspection(inspected_views=[1], human_parts=[], uncertain=False)

    monkeypatch.setattr(vision, "_request", request)
    with pytest.raises(CleanupUnavailable, match="every required"):
        asyncio.run(vision.inspect_humans(images))
    assert [image for _, image in seen] == images


def test_residual_leg_cannot_be_overridden_by_identity_verifier():
    from test_photo_cleanup import Vision, Worker, assessment, box, prepare

    class ResidualVision(Vision):
        async def inspect_humans(self, images):
            result = await super().inspect_humans(images)
            if images[0] is not self.original_image:
                result.human_parts = [part()]
            return result

    vision = ResidualVision(assessment(human_parts_present=True, human_regions=[box(.68, .1, .9, .3)]))
    with pytest.raises(CleanupRejected, match="body part"):
        prepare(vision=vision, worker=Worker())
    assert not vision.images  # The old verifier cannot override the failed inventory.
