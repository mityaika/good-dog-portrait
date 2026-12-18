from __future__ import annotations

import io
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont

from app.config import settings
from app.services.storage import StorageService


class WatermarkService:
    VERSION = "2026-05-21-good-dog-brand"
    SHARE_VERSION = "2026-05-29-good-dog-share-footer-only"
    PREVIEW_CTA_TEXT = "Free preview"
    FONT_CANDIDATES = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/local/share/fonts/DejaVuSans-Bold.ttf",
        "DejaVuSans-Bold.ttf",
    )

    @property
    def site_url(self) -> str:
        parsed = urlparse(settings.public_site_url)
        return parsed.netloc or parsed.path.strip("/") or "localhost"

    @property
    def share_cta_text(self) -> str:
        return f"Try your own dog at {self.site_url}"

    @property
    def brand_text(self) -> str:
        return settings.brand_name

    def apply(self, data: bytes, text: str | None = None) -> bytes:
        return self._render(data, center_text=text, cta_text=self.PREVIEW_CTA_TEXT, include_center_text=False)

    def apply_share(self, data: bytes) -> bytes:
        return self._render(data, center_text=None, cta_text=self.share_cta_text, include_center_text=False)

    def _render(self, data: bytes, *, center_text: str | None, cta_text: str, include_center_text: bool) -> bytes:
        with Image.open(io.BytesIO(data)) as source:
            image = source.convert("RGBA")
            overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
            draw = ImageDraw.Draw(overlay)
            width, height = image.size

            if include_center_text and center_text:
                url_font = self._fit_font(
                    center_text,
                    max_width=int(width * 0.58),
                    min_size=max(48, width // 24),
                    max_size=max(108, width // 9),
                )
                self._draw_centered_text(
                    draw,
                    center_text,
                    font=url_font,
                    center=(width // 2, int(height * 0.56)),
                    fill=(255, 255, 255, 235),
                    shadow=(0, 0, 0, 205),
                    shadow_offset=max(4, width // 220),
                )

            brand_font = self._fit_font(
                self.brand_text,
                max_width=int(width * (0.82 if include_center_text else 0.88)),
                min_size=max(42 if include_center_text else 48, width // (28 if include_center_text else 24)),
                max_size=max(126 if include_center_text else 144, width // (8 if include_center_text else 7)),
            )
            cta_font = self._fit_font(
                cta_text,
                max_width=int(width * (0.96 if include_center_text else 0.94)),
                min_size=max(34 if include_center_text else 30, width // (34 if include_center_text else 38)),
                max_size=max(82 if include_center_text else 88, width // 10),
            )
            self._draw_footer(
                draw,
                width=width,
                height=height,
                brand_font=brand_font,
                cta_font=cta_font,
                cta_text=cta_text,
                compact=not include_center_text,
            )

            composited = Image.alpha_composite(image, overlay).convert("RGB")
            output = io.BytesIO()
            composited.save(output, format="JPEG", quality=82, optimize=True)
            return output.getvalue()

    def render_to_storage(
        self,
        storage: StorageService,
        *,
        source_key: str,
        watermarked_key: str,
        variant: str = "preview",
    ) -> str:
        source_data = storage.read_bytes(source_key)
        rendered = self.apply_share(source_data) if variant == "share" else self.apply(source_data)
        storage.put_bytes(watermarked_key, rendered)
        storage.put_bytes(self.version_key(watermarked_key), self._version_for(variant).encode())
        return watermarked_key

    def is_current(self, storage: StorageService, watermarked_key: str, *, variant: str = "preview") -> bool:
        try:
            version = storage.read_bytes(self.version_key(watermarked_key)).decode()
        except FileNotFoundError:
            return False
        return version == self._version_for(variant)

    def _version_for(self, variant: str) -> str:
        return self.SHARE_VERSION if variant == "share" else self.VERSION

    def _draw_footer(
        self,
        draw: ImageDraw.ImageDraw,
        *,
        width: int,
        height: int,
        brand_font: ImageFont.ImageFont,
        cta_font: ImageFont.ImageFont,
        cta_text: str,
        compact: bool,
    ) -> None:
        brand_height = self._text_size(self.brand_text, brand_font)[1]
        cta_height = self._text_size(cta_text, cta_font)[1]
        strip_padding = max(20 if compact else 24, height // (56 if compact else 48))
        strip_height = max(
            148 if compact else 168,
            int(height * (0.15 if compact else 0.18)),
            brand_height + cta_height + strip_padding * 3,
        )
        strip_top = height - strip_height
        draw.rectangle((0, strip_top, width, height), fill=(12, 10, 9, 214 if compact else 210))
        draw.line(
            (0, strip_top, width, strip_top),
            fill=(218, 174, 82, 172 if compact else 168),
            width=max(2, width // 360),
        )
        brand_center_y = strip_top + strip_padding + brand_height // 2
        cta_center_y = brand_center_y + brand_height // 2 + strip_padding + cta_height // 2
        self._draw_centered_text(
            draw,
            self.brand_text,
            font=brand_font,
            center=(width // 2, brand_center_y),
            fill=(255, 250, 240, 235),
            shadow=(0, 0, 0, 150),
            shadow_offset=max(3, width // 300),
        )
        self._draw_centered_text(
            draw,
            cta_text,
            font=cta_font,
            center=(width // 2, cta_center_y),
            fill=(224, 204, 164, 230),
            shadow=(0, 0, 0, 140),
            shadow_offset=max(2, width // 360),
        )

    @staticmethod
    def _draw_centered_text(
        draw: ImageDraw.ImageDraw,
        text: str,
        *,
        font: ImageFont.ImageFont,
        center: tuple[int, int],
        fill: tuple[int, int, int, int],
        shadow: tuple[int, int, int, int],
        shadow_offset: int,
    ) -> None:
        text_box = draw.textbbox((0, 0), text, font=font)
        text_width = text_box[2] - text_box[0]
        text_height = text_box[3] - text_box[1]
        x = center[0] - text_width // 2
        y = center[1] - text_height // 2
        draw.text((x + shadow_offset, y + shadow_offset), text, fill=shadow, font=font)
        draw.text((x, y), text, fill=fill, font=font)

    @classmethod
    def _fit_font(
        cls,
        text: str,
        *,
        max_width: int,
        min_size: int,
        max_size: int,
    ) -> ImageFont.ImageFont:
        for size in range(max_size, min_size - 1, -1):
            font = cls._font(size)
            if cls._text_size(text, font)[0] <= max_width:
                return font
        return cls._font(min_size)

    @staticmethod
    def _text_size(text: str, font: ImageFont.ImageFont) -> tuple[int, int]:
        text_box = font.getbbox(text)
        return text_box[2] - text_box[0], text_box[3] - text_box[1]

    @staticmethod
    def version_key(watermarked_key: str) -> str:
        path = PurePosixPath(watermarked_key)
        return path.with_suffix(f"{path.suffix}.version").as_posix()

    @classmethod
    def preview_key(cls, source_key: str) -> str:
        return cls._variant_key(source_key, f"watermarked-v{cls.VERSION}")

    @classmethod
    def share_key(cls, source_key: str) -> str:
        return cls._variant_key(source_key, f"share-v{cls.SHARE_VERSION}")

    @staticmethod
    def _variant_key(source_key: str, suffix: str) -> str:
        path = PurePosixPath(source_key)
        return path.with_name(f"{path.stem}-{suffix}{path.suffix}").as_posix()

    @staticmethod
    def _font(size: int) -> ImageFont.ImageFont:
        for font_path in WatermarkService.FONT_CANDIDATES:
            if Path(font_path).is_absolute() and not Path(font_path).exists():
                continue
            try:
                return ImageFont.truetype(font_path, size=size)
            except OSError:
                continue
        raise RuntimeError("Missing DejaVuSans-Bold.ttf required for preview watermark rendering")
