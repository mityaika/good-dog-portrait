"""Native-coordinate person-part prompts and binary removal, without image generation."""

from __future__ import annotations

import math
import time

from PIL import Image, ImageChops

from app.services.cleanup_types import CleanupRejected, CleanupUnavailable, HumanInspection

MAX_DETAIL_WINDOWS = 6
MAX_PARTS = 6


def detail_windows(regions: list[tuple], size: tuple[int, int]) -> list[tuple]:
    """Cover every supplied region at native scale; never silently drop excess detail."""
    windows = []

    def starts(low, high):
        count = max(1, math.ceil((high - low) / 960))
        if count == 1:
            return [low]
        return sorted({round(low + i * max(0, high - low - 1024) / (count - 1)) for i in range(count)})

    for left, top, right, bottom in regions:
        left, top = max(0, int(left) - 32), max(0, int(top) - 32)
        right, bottom = min(size[0], math.ceil(right) + 32), min(size[1], math.ceil(bottom) + 32)
        for y in starts(top, bottom):
            for x in starts(left, right):
                window = (x, y, min(size[0], x + 1024), min(size[1], y + 1024))
                if any(a <= window[0] and b <= window[1] and c >= window[2] and d >= window[3]
                       for a, b, c, d in windows):
                    continue
                windows.append(window)
                if len(windows) > MAX_DETAIL_WINDOWS:
                    raise CleanupRejected("This photo needs too much detailed cleanup. Please choose another photo.")
    return windows


def part_prompts(inspection: HumanInspection, windows: list[tuple], size: tuple[int, int]) -> list[tuple]:
    """Map each crop-relative box AND positive point back to the oriented original."""
    if inspection.uncertain or not inspection.human_parts:
        raise CleanupRejected("We could not locate every human part confidently. Please try another photo.")
    views = [(0, 0, *size), *windows]
    if sorted(inspection.inspected_views) != list(range(1, len(views) + 1)):
        raise CleanupUnavailable("Photo inspection did not cover every required detail.")
    prompts = []
    # Prefer the native-detail observation for duplicates of the same visible patch.
    for part in sorted(inspection.human_parts, key=lambda item: item.view == 1):
        if part.view > len(views):
            raise CleanupUnavailable("Photo inspection returned an unknown detail view.")
        x, y, right, bottom = views[part.view - 1]
        width, height = right - x, bottom - y
        left, top, right, bottom = part.box.pixels((width, height))
        box = (x + left, y + top, x + right, y + bottom)
        point = (x + min(width - 1, part.point.x * width), y + min(height - 1, part.point.y * height))
        duplicate = False
        for previous, _ in prompts:
            overlap = max(0, min(box[2], previous[2]) - max(box[0], previous[0])) * max(
                0, min(box[3], previous[3]) - max(box[1], previous[1])
            )
            union = ((box[2] - box[0]) * (box[3] - box[1])
                     + (previous[2] - previous[0]) * (previous[3] - previous[1]) - overlap)
            if overlap / max(1, union) >= 0.8:
                duplicate = True
                break
        if not duplicate:
            prompts.append((box, point))
    if len(prompts) > MAX_PARTS:
        raise CleanupRejected("Too many separate human parts need removal. Please try another photo.")
    return prompts


def mask_people(image: Image.Image, prompts: list[tuple], protected: tuple, worker, deadline: float) -> Image.Image:
    """Union independently segmented human fragments; never dilate across uncertain fur."""
    removal = Image.new("L", image.size)
    for box, point in prompts:
        if time.monotonic() >= deadline:
            raise CleanupUnavailable("Photo cleanup timed out. Please try again later.")
        left, top, right, bottom = box
        pad = max(64, round(max(right - left, bottom - top) * .25))
        window = (max(0, left - pad), max(0, top - pad),
                  min(image.width, right + pad), min(image.height, bottom + pad))
        x, y, window_right, window_bottom = window
        patch = image.crop(window)
        local_box = (left - x, top - y, right - x, bottom - y)
        local_point = (point[0] - x, point[1] - y)
        pl, pt, pr, pb = protected
        if pl <= point[0] < pr and pt <= point[1] < pb:
            raise CleanupRejected("A human mask overlaps your dog's face. Please try another photo.")
        exclusions = [((pl + pr) / 2 - x, (pt + pb) / 2 - y)]
        exclusions = [(a, b) for a, b in exclusions if 0 <= a < patch.width and 0 <= b < patch.height]
        mask = worker.segment(patch, local_box, exclusions, deadline, included=[local_point])
        if mask.size != patch.size or mask.mode != "L" or not mask.getbbox() or any(mask.histogram()[1:255]):
            raise CleanupRejected("The human mask is uncertain. Please try another photo.")
        pixel = (min(patch.width - 1, int(local_point[0])), min(patch.height - 1, int(local_point[1])))
        if mask.getpixel(pixel) != 255:
            raise CleanupRejected("The human mask missed its target. Please try another photo.")
        ml, mt, mr, mb = mask.getbbox()
        if ((x > 0 and ml == 0) or (y > 0 and mt == 0)
                or (window_right < image.width and mr == patch.width)
                or (window_bottom < image.height and mb == patch.height)):
            raise CleanupRejected("A human part extends beyond its mask. Please try another photo.")
        if mask.crop((pl - x, pt - y, pr - x, pb - y)).getbbox():
            raise CleanupRejected("A human mask overlaps your dog's face. Please try another photo.")
        combined = ImageChops.lighter(removal.crop(window), mask)
        removal.paste(combined, (x, y))
    return removal
