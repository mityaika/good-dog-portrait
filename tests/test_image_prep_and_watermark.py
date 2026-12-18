from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageDraw, ImageStat

from app.services.image_prep import ImagePrepService
from app.services.storage import StorageService
from app.services.watermark import WatermarkService


def sample_image() -> bytes:
    image = Image.new("RGB", (1200, 900), (240, 237, 229))
    draw = ImageDraw.Draw(image)
    draw.ellipse((390, 120, 810, 720), fill=(130, 86, 48), outline=(30, 30, 28), width=12)
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=94)
    return output.getvalue()


def test_image_prep_creates_normalized_and_face_crop(tmp_path) -> None:
    storage = StorageService(str(tmp_path))
    normalized_key, face_key = ImagePrepService(storage).prepare(upload_id="upl_test", data=sample_image())
    assert storage.exists(normalized_key)
    assert storage.exists(face_key)
    with Image.open(storage.path_for(face_key)) as face:
        assert face.size == (1024, 1024)


def test_watermark_changes_preview_pixels() -> None:
    source = sample_image()
    marked = WatermarkService().apply(source)
    with Image.open(io.BytesIO(source)) as before, Image.open(io.BytesIO(marked)) as after:
        diff = ImageChops.difference(before.resize(after.size), after.convert("RGB"))
        assert diff.getbbox() is not None


def test_watermark_uses_separate_preview_and_share_copy(monkeypatch) -> None:
    monkeypatch.setattr("app.services.watermark.settings.public_site_url", "https://portrait.example.com")
    service = WatermarkService()

    assert service.site_url == "portrait.example.com"
    assert service.brand_text == "Good Dog Portrait"
    assert service.PREVIEW_CTA_TEXT == "Free preview"
    assert service.share_cta_text == "Try your own dog at portrait.example.com"

    brand_font = service._fit_font(service.brand_text, max_width=820, min_size=42, max_size=126)
    share_cta_font = service._fit_font(service.share_cta_text, max_width=980, min_size=34, max_size=120)
    preview_cta_font = service._fit_font(service.PREVIEW_CTA_TEXT, max_width=980, min_size=34, max_size=120)

    for text, font, max_width in (
        (service.brand_text, brand_font, 820),
        (service.share_cta_text, share_cta_font, 980),
        (service.PREVIEW_CTA_TEXT, preview_cta_font, 980),
    ):
        fitted_width, fitted_height = service._text_size(text, font)
        assert fitted_width <= max_width
        assert fitted_height > 20

    assert service._text_size(service.share_cta_text, share_cta_font)[0] >= int(980 * 0.9)


def test_share_watermark_keeps_center_clean_and_uses_footer_cta(monkeypatch) -> None:
    monkeypatch.setattr("app.services.watermark.settings.public_site_url", "https://portrait.example.com")
    source = sample_image()
    marked = WatermarkService().apply_share(source)

    with Image.open(io.BytesIO(source)) as before, Image.open(io.BytesIO(marked)) as after:
        before_rgb = before.resize(after.size).convert("RGB")
        after_rgb = after.convert("RGB")
        center_box = (after.width // 5, after.height // 3, after.width * 4 // 5, after.height * 2 // 3)
        footer_box = (0, int(after.height * 0.84), after.width, after.height)

        center_diff = ImageChops.difference(before_rgb.crop(center_box), after_rgb.crop(center_box))
        footer_diff = ImageChops.difference(before_rgb.crop(footer_box), after_rgb.crop(footer_box))

    assert max(ImageStat.Stat(center_diff).mean) < 3
    assert max(ImageStat.Stat(footer_diff).mean) > 20


def test_watermark_font_scales_with_requested_size(monkeypatch) -> None:
    monkeypatch.setattr("app.services.watermark.settings.public_site_url", "https://portrait.example.com")
    service = WatermarkService()
    small_width, small_height = WatermarkService._text_size(
        service.site_url,
        WatermarkService._font(24),
    )
    large_width, large_height = WatermarkService._text_size(
        service.site_url,
        WatermarkService._font(96),
    )

    assert large_width > small_width * 3
    assert large_height > small_height * 3


def test_watermark_adds_bottom_brand_band() -> None:
    marked = WatermarkService().apply(sample_image())

    with Image.open(io.BytesIO(marked)) as image:
        top_pixel = image.convert("RGB").getpixel((image.width // 2, 40))
        bottom_pixel = image.convert("RGB").getpixel((image.width // 2, image.height - 40))

    assert sum(bottom_pixel) < sum(top_pixel)


def test_watermark_render_to_storage_writes_current_version_marker(tmp_path) -> None:
    storage = StorageService(str(tmp_path))
    source_key = "previews/source.jpg"
    watermarked_key = "previews/watermarked.jpg"
    storage.put_bytes(source_key, sample_image())

    service = WatermarkService()
    service.render_to_storage(storage, source_key=source_key, watermarked_key=watermarked_key)

    assert storage.exists(watermarked_key)
    assert storage.read_bytes(service.version_key(watermarked_key)) == service.VERSION.encode()
    assert service.is_current(storage, watermarked_key) is True
