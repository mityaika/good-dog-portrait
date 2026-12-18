from __future__ import annotations

import base64
import io
import logging
import random
import time
from collections.abc import Callable, Iterable
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from typing import Any, BinaryIO

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageStat

from app.config import settings
from app.services.openai_limiter import OpenAIPreviewConcurrencyLimiter
from app.services.prompt import IMAGE_INPUT_RULE
from app.services.storage import StorageService

logger = logging.getLogger("dog_portrait.openai_image")


class OpenAIImageError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_error_type: str | None = None,
        provider_error_code: str | None = None,
        provider_error_message: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider_error_type = provider_error_type
        self.provider_error_code = provider_error_code
        self.provider_error_message = provider_error_message
        self.retryable = retryable


@dataclass(frozen=True)
class OpenAIImageRetry:
    attempt: int
    max_attempts: int
    delay_seconds: int
    error_type: str
    duration_seconds: float
    status_code: int | None = None


PreviewPartialCallback = Callable[[int, int, bytes], None]


class OpenAIImageService:
    PREVIEW_SIZE = "1024x1536"
    PREVIEW_OUTPUT_FORMAT = "jpeg"
    PREVIEW_OUTPUT_COMPRESSION = 92
    FINAL_SIZE = "1024x1536"
    RETRY_ATTEMPTS = 3
    RETRY_DELAY_SECONDS = 15
    REQUEST_TIMEOUT_SECONDS = 180
    RETRYABLE_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504}
    RETRYABLE_ERROR_NAMES = {
        "APIConnectionError",
        "APITimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "ReadError",
        "ReadTimeout",
        "RemoteProtocolError",
        "TimeoutError",
        "TimeoutException",
        "URLError",
    }

    def __init__(self, storage: StorageService | None = None) -> None:
        self.storage = storage or StorageService()

    def generate_previews(self, *, reference_keys: list[str], prompt: str, idempotency_key: str) -> list[bytes]:
        return [
            self.generate_preview_slot(
                reference_keys=reference_keys,
                prompt=prompt,
                slot_index=slot_index,
                idempotency_key=f"{idempotency_key}:{slot_index}",
            )
            for slot_index in range(settings.preview_image_count)
        ]

    def generate_preview_slot(
        self,
        *,
        reference_keys: list[str],
        prompt: str,
        slot_index: int,
        idempotency_key: str,
        on_retry: Callable[[OpenAIImageRetry], None] | None = None,
        on_partial: PreviewPartialCallback | None = None,
    ) -> bytes:
        images = self._generate_exact_count(
            reference_keys=reference_keys,
            prompt=prompt,
            model=settings.image_model_for("preview"),
            quality=settings.openai_preview_quality,
            n=1,
            idempotency_key=idempotency_key,
            size=self.PREVIEW_SIZE,
            output_format=self.PREVIEW_OUTPUT_FORMAT,
            output_compression=self.PREVIEW_OUTPUT_COMPRESSION,
            slot_index=slot_index,
            on_retry=on_retry,
            on_partial=on_partial,
        )
        return images[0]

    def generate_final(self, *, reference_keys: list[str], prompt: str, idempotency_key: str) -> bytes:
        images = self._generate_exact_count(
            reference_keys=reference_keys,
            prompt=prompt,
            model=settings.image_model_for("final"),
            quality="high",
            n=1,
            idempotency_key=idempotency_key,
            size=self.FINAL_SIZE,
            output_format=None,
            output_compression=None,
            slot_index=0,
        )
        return images[0]

    def stream_preview_enabled(self) -> bool:
        return settings.enable_streaming_previews

    @staticmethod
    def _same_reference(photo: BinaryIO, crop: BinaryIO) -> bool:
        try:
            while chunk := photo.read(1024 * 1024):
                if crop.read(len(chunk)) != chunk:
                    return False
            return not crop.read(1)
        finally:
            photo.seek(0)
            crop.seek(0)

    def _edit(
        self,
        *,
        reference_keys: list[str],
        prompt: str,
        model: str,
        quality: str,
        size: str,
        n: int,
        idempotency_key: str,
        output_format: str | None = None,
        output_compression: int | None = None,
        slot_index: int = 0,
        on_partial: PreviewPartialCallback | None = None,
    ) -> list[bytes]:
        if settings.mock_image_generation or not settings.openai_api_key:
            return [
                self._mock_portrait(
                    prompt,
                    slot=slot_index + i,
                    quality=quality,
                    reference_keys=reference_keys,
                )
                for i in range(n)
            ]

        from openai import OpenAI

        client = OpenAI(
            api_key=settings.openai_api_key,
            timeout=self.REQUEST_TIMEOUT_SECONDS,
            max_retries=0,
        )
        with ExitStack() as stack:
            files = [stack.enter_context(self.storage.path_for(key).open("rb")) for key in reference_keys]
            # The full-frame flow stores the same PNG in both photo slots. Keep
            # distinct legacy crops and the selected preview that precedes them.
            if len(files) >= 2 and self._same_reference(files[-2], files[-1]):
                files.pop()

            # Stored prompts for earlier previews predate the image trust rule.
            if IMAGE_INPUT_RULE not in prompt:
                prompt = f"{IMAGE_INPUT_RULE}\n\n{prompt}"
            request_kwargs = {
                "model": model,
                "image": files,
                "prompt": prompt,
                "size": size,
                "quality": quality,
                "n": n,
                "extra_headers": {"Idempotency-Key": idempotency_key},
            }
            if output_format is not None:
                request_kwargs["output_format"] = output_format
            if output_compression is not None:
                request_kwargs["output_compression"] = output_compression
            limiter = (
                OpenAIPreviewConcurrencyLimiter()
                if self._uses_preview_output_settings(
                    size=size,
                    output_format=output_format,
                    output_compression=output_compression,
                )
                else nullcontext()
            )
            with limiter:
                if self._should_stream_preview(n=n, on_partial=on_partial):
                    try:
                        return self._streaming_edit(
                            client,
                            request_kwargs=request_kwargs,
                            slot_index=slot_index,
                            on_partial=on_partial,
                        )
                    except Exception as exc:
                        if not self._is_streaming_unsupported_error(exc):
                            raise
                        logger.warning("openai_image_streaming_fallback", exc_info=True)
                result = client.images.edit(
                    **request_kwargs,
                )
            return [self._decode_image_response_item(item) for item in result.data]

    def _generate_exact_count(
        self,
        *,
        reference_keys: list[str],
        prompt: str,
        model: str,
        quality: str,
        n: int,
        idempotency_key: str,
        size: str,
        output_format: str | None,
        output_compression: int | None,
        slot_index: int,
        on_retry: Callable[[OpenAIImageRetry], None] | None = None,
        on_partial: PreviewPartialCallback | None = None,
    ) -> list[bytes]:
        images: list[bytes] = []
        batch_index = 0
        while len(images) < n and batch_index < n:
            remaining = n - len(images)
            batch_idempotency_key = idempotency_key if batch_index == 0 else f"{idempotency_key}:{batch_index}"
            batch = self._with_retries(
                lambda remaining=remaining, batch_idempotency_key=batch_idempotency_key: self._edit(
                    reference_keys=reference_keys,
                    prompt=prompt,
                    model=model,
                    quality=quality,
                    size=size,
                    n=remaining,
                    idempotency_key=batch_idempotency_key,
                    output_format=output_format,
                    output_compression=output_compression,
                    slot_index=slot_index + len(images),
                    on_partial=on_partial,
                ),
                model=model,
                on_retry=on_retry,
            )
            if not batch:
                break
            images.extend(batch)
            batch_index += 1
        if len(images) < n:
            raise OpenAIImageError(f"OpenAI image generation returned {len(images)} of {n} requested images.")
        return images[:n]

    def _should_stream_preview(self, *, n: int, on_partial: PreviewPartialCallback | None) -> bool:
        return settings.enable_streaming_previews and on_partial is not None and n == 1

    def _uses_preview_output_settings(
        self,
        *,
        size: str,
        output_format: str | None,
        output_compression: int | None,
    ) -> bool:
        return (
            size == self.PREVIEW_SIZE
            and output_format == self.PREVIEW_OUTPUT_FORMAT
            and output_compression == self.PREVIEW_OUTPUT_COMPRESSION
        )

    def _streaming_edit(
        self,
        client: Any,
        *,
        request_kwargs: dict[str, Any],
        slot_index: int,
        on_partial: PreviewPartialCallback | None,
    ) -> list[bytes]:
        partial_images = max(0, min(int(settings.openai_preview_partial_images), 3))
        if partial_images <= 0:
            raise TypeError("streaming previews require at least one partial image")
        stream = client.images.edit(
            **request_kwargs,
            stream=True,
            partial_images=partial_images,
        )
        final_images: list[bytes] = []
        for event in stream:
            event_type = getattr(event, "type", "")
            b64_json = getattr(event, "b64_json", None)
            if not b64_json:
                continue
            if event_type == "image_edit.partial_image":
                partial_index = int(getattr(event, "partial_image_index", 0) or 0)
                if on_partial is not None:
                    on_partial(slot_index, partial_index, base64.b64decode(b64_json))
                continue
            if event_type == "image_edit.completed":
                final_images.append(base64.b64decode(b64_json))
        if not final_images:
            raise OpenAIImageError("OpenAI image streaming completed without a final image.")
        return final_images

    @classmethod
    def _is_streaming_unsupported_error(cls, exc: Exception) -> bool:
        if isinstance(exc, TypeError):
            return True
        if cls._status_code(exc) != 400:
            return False
        message = str(exc).lower()
        return "stream" in message or "partial_images" in message or "partial images" in message

    def _decode_image_response_item(self, item) -> bytes:
        b64_json = getattr(item, "b64_json", None)
        if b64_json:
            return base64.b64decode(b64_json)
        # This edition accepts inline image bytes only. Never fetch a URL from a response.
        raise OpenAIImageError("Expected inline image data from the provider.")

    def _with_retries(
        self,
        operation,
        *,
        model: str,
        attempts: int = RETRY_ATTEMPTS,
        retry_delay_seconds: int = RETRY_DELAY_SECONDS,
        on_retry: Callable[[OpenAIImageRetry], None] | None = None,
    ) -> list[bytes]:
        last_error: Exception | None = None
        for attempt in range(attempts):
            attempt_started_at = time.perf_counter()
            try:
                return operation()
            except Exception as exc:
                last_error = exc
                duration_seconds = round(time.perf_counter() - attempt_started_at, 3)
                is_last_attempt = attempt >= attempts - 1
                if is_last_attempt or not self._is_retryable_error(exc):
                    break
                retry = OpenAIImageRetry(
                    attempt=attempt + 1,
                    max_attempts=attempts,
                    delay_seconds=retry_delay_seconds,
                    error_type=exc.__class__.__name__,
                    duration_seconds=duration_seconds,
                    status_code=self._status_code(exc),
                )
                if on_retry is not None:
                    on_retry(retry)
                time.sleep(retry_delay_seconds)
        if last_error is None:
            raise ValueError("At least one image generation attempt is required.")
        provider_error = self._provider_error_payload(last_error)
        raise OpenAIImageError(
            f"OpenAI image generation failed with model {model}: "
            f"{last_error.__class__.__name__}: {last_error}",
            status_code=self._status_code(last_error),
            provider_error_type=provider_error.get("type"),
            provider_error_code=provider_error.get("code"),
            provider_error_message=provider_error.get("message"),
            retryable=self._is_retryable_error(last_error),
        ) from last_error

    @classmethod
    def _is_retryable_error(cls, exc: Exception) -> bool:
        status_code = cls._status_code(exc)
        if status_code is not None:
            return status_code in cls.RETRYABLE_STATUS_CODES
        return exc.__class__.__name__ in cls.RETRYABLE_ERROR_NAMES

    @staticmethod
    def _status_code(exc: Exception) -> int | None:
        status_code = getattr(exc, "status_code", None)
        if isinstance(status_code, int):
            return status_code
        response = getattr(exc, "response", None)
        response_status = getattr(response, "status_code", None)
        return response_status if isinstance(response_status, int) else None

    @staticmethod
    def _provider_error_payload(exc: Exception) -> dict[str, str | None]:
        body = getattr(exc, "body", None)
        payload = body if isinstance(body, dict) else None
        if payload is None:
            response = getattr(exc, "response", None)
            try:
                payload = response.json() if response is not None else None
            except Exception:
                payload = None
        error = payload.get("error") if isinstance(payload, dict) else None
        if not isinstance(error, dict):
            error = payload if isinstance(payload, dict) else {}
        return {
            "type": error.get("type") if isinstance(error.get("type"), str) else None,
            "code": error.get("code") if isinstance(error.get("code"), str) else None,
            "message": error.get("message") if isinstance(error.get("message"), str) else None,
        }

    def _mock_portrait(self, prompt: str, *, slot: int, quality: str, reference_keys: list[str] | None = None) -> bytes:
        rng = random.Random(f"{prompt}:{slot}:{quality}")
        palette = self._mock_palette(prompt)
        image = self._mock_background(rng, palette["background"])
        draw = ImageDraw.Draw(image)

        reference = self._reference_image(reference_keys or [])
        coat = self._reference_coat_color(reference) if reference is not None else (157, 113, 76)
        self._draw_mock_portrait_scene(draw, palette, coat=coat, slot=slot)
        shoulder_y = 1020 + slot * 10
        draw.polygon(
            [(148, 1318), (282, shoulder_y), (742, shoulder_y - 28), (884, 1318), (808, 1390), (216, 1390)],
            fill=palette["fabric"],
        )
        draw.arc((214, 1000, 810, 1416), start=195, end=345, fill=palette["gold"], width=12)
        for offset in (0, 42, 84):
            draw.line(
                (292 + offset, shoulder_y + 42, 376 + offset, 1306),
                fill=palette["trim"],
                width=5,
            )
        draw.ellipse((336, 1198, 688, 1338), fill=palette["cushion"], outline=palette["gold"], width=5)
        draw.line((384, 1118, 640, 1118), fill=palette["gold"], width=8)
        draw.ellipse((492, 1092, 532, 1132), fill=palette["gold"])

        image = image.filter(ImageFilter.SMOOTH)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=86, optimize=True)
        return output.getvalue()

    @staticmethod
    def _reference_coat_color(reference: Image.Image) -> tuple[int, int, int]:
        crop = ImageOps.fit(reference, (256, 256), method=Image.Resampling.BICUBIC, centering=(0.5, 0.38))
        stat = ImageStat.Stat(crop)
        channels = tuple(int(value) for value in stat.median[:3])
        # Keep the mock dog in a plausible fur range instead of inheriting grass/sky colors from the photo.
        red = max(80, min(210, channels[0]))
        green = max(58, min(170, channels[1]))
        blue = max(38, min(140, channels[2]))
        if green > red + 10:
            green = max(58, red - 24)
        if blue > red:
            blue = max(38, red - 44)
        return (red, green, blue)

    def _draw_mock_portrait_scene(
        self,
        draw: ImageDraw.ImageDraw,
        palette: dict[str, tuple[int, int, int]],
        *,
        coat: tuple[int, int, int],
        slot: int,
    ) -> None:
        draw.rectangle((0, 0, 1024, 1536), outline=palette["shadow"], width=0)
        for offset in range(0, 1024, 86):
            draw.arc(
                (offset - 180, 42, offset + 260, 536),
                start=204,
                end=336,
                fill=tuple(min(255, channel + 22) for channel in palette["background"]),
                width=3,
            )
        draw.ellipse((172, 1108, 852, 1508), fill=palette["cushion"], outline=palette["gold"], width=8)
        self._draw_fallback_dog(draw, palette, coat=coat, slot=slot)

    def _reference_image(self, reference_keys: list[str]) -> Image.Image | None:
        if not reference_keys:
            return None
        try:
            with Image.open(self.storage.path_for(reference_keys[0])) as source:
                return source.convert("RGB")
        except OSError:
            return None

    @staticmethod
    def _mock_background(rng: random.Random, base: tuple[int, int, int]) -> Image.Image:
        image = Image.new("RGB", (1024, 1536), base)
        draw = ImageDraw.Draw(image)
        for y in range(0, 1536, 12):
            factor = y / 1536
            color = tuple(max(0, min(255, int(channel * (0.72 + factor * 0.28)))) for channel in base)
            draw.rectangle((0, y, 1024, y + 12), fill=color)
        for _i in range(70):
            x0 = rng.randrange(-140, 980)
            y0 = rng.randrange(-120, 1480)
            radius = rng.randrange(90, 300)
            color = tuple(max(0, min(255, channel + rng.randrange(-22, 34))) for channel in base)
            draw.ellipse((x0, y0, x0 + radius, y0 + radius), fill=color)
        return image.filter(ImageFilter.GaussianBlur(10))

    @staticmethod
    def _mock_palette(prompt: str) -> dict[str, tuple[int, int, int]]:
        prompt_lower = prompt.lower()
        if "florentine ivory" in prompt_lower or "ivory plaster" in prompt_lower:
            return {
                "background": (220, 206, 178),
                "matte": (52, 45, 36),
                "shadow": (90, 78, 60),
                "fabric": (226, 214, 186),
                "trim": (235, 213, 151),
                "cushion": (144, 163, 132),
                "gold": (218, 181, 83),
            }
        if "rococo azure" in prompt_lower or "powder-blue rococo" in prompt_lower:
            return {
                "background": (190, 207, 212),
                "matte": (38, 43, 48),
                "shadow": (72, 82, 89),
                "fabric": (196, 214, 226),
                "trim": (239, 229, 203),
                "cushion": (126, 160, 181),
                "gold": (215, 178, 82),
            }
        if "art deco" in prompt_lower or "geometric sunburst" in prompt_lower or "black lacquer" in prompt_lower:
            return {
                "background": (31, 42, 38),
                "matte": (16, 16, 14),
                "shadow": (9, 10, 9),
                "fabric": (20, 22, 21),
                "trim": (230, 198, 121),
                "cushion": (31, 96, 86),
                "gold": (218, 169, 64),
            }
        if "rococo" in prompt_lower:
            return {
                "background": (178, 157, 128),
                "matte": (42, 35, 30),
                "shadow": (76, 60, 46),
                "fabric": (210, 169, 112),
                "trim": (238, 218, 166),
                "cushion": (116, 150, 143),
                "gold": (216, 174, 76),
            }
        if "naval" in prompt_lower or "commander" in prompt_lower:
            return {
                "background": (26, 38, 50),
                "matte": (18, 22, 28),
                "shadow": (12, 16, 22),
                "fabric": (18, 33, 62),
                "trim": (232, 215, 162),
                "cushion": (91, 39, 44),
                "gold": (204, 162, 64),
            }
        if "baroque" in prompt_lower or "crimson" in prompt_lower:
            return {
                "background": (55, 28, 26),
                "matte": (25, 19, 17),
                "shadow": (12, 9, 8),
                "fabric": (118, 30, 32),
                "trim": (226, 197, 139),
                "cushion": (144, 97, 40),
                "gold": (207, 162, 65),
            }
        if "regal" in prompt_lower or "court" in prompt_lower:
            return {
                "background": (32, 43, 44),
                "matte": (20, 20, 18),
                "shadow": (10, 12, 12),
                "fabric": (96, 34, 52),
                "trim": (229, 215, 177),
                "cushion": (66, 112, 112),
                "gold": (215, 175, 77),
            }
        return {
            "background": (61, 54, 43),
            "matte": (27, 23, 20),
            "shadow": (14, 12, 10),
            "fabric": (113, 34, 30),
            "trim": (226, 205, 154),
            "cushion": (150, 112, 43),
            "gold": (211, 169, 70),
        }

    @staticmethod
    def _draw_fallback_dog(
        draw: ImageDraw.ImageDraw,
        palette: dict[str, tuple[int, int, int]],
        *,
        coat: tuple[int, int, int] = (157, 113, 76),
        slot: int = 0,
    ) -> None:
        shadow = tuple(max(0, int(channel * 0.62)) for channel in coat)
        highlight = tuple(min(255, int(channel * 1.28)) for channel in coat)
        draw.ellipse((252, 710, 772, 1288), fill=coat, outline=palette["trim"], width=6)
        draw.ellipse((276, 328, 748, 868), fill=coat, outline=palette["trim"], width=7)
        draw.polygon([(318, 398), (176, 256), (372, 338)], fill=shadow, outline=palette["trim"])
        draw.polygon([(706, 398), (848, 256), (652, 338)], fill=shadow, outline=palette["trim"])
        draw.ellipse((392, 540, 456, 610), fill=(24, 22, 20))
        draw.ellipse((568, 540, 632, 610), fill=(24, 22, 20))
        draw.ellipse((468, 654, 556, 734), fill=(29, 23, 21))
        draw.arc((392, 700, 632, 838), start=20, end=160, fill=(41, 30, 25), width=7)
        draw.arc((284, 486, 734, 900), start=202, end=338, fill=highlight, width=10)
        collar_y = 820 + slot * 4
        draw.arc((250, collar_y - 74, 774, collar_y + 196), start=20, end=160, fill=palette["trim"], width=16)
        draw.ellipse(
            (484, collar_y + 48, 540, collar_y + 104),
            fill=palette["gold"],
            outline=palette["shadow"],
            width=3,
        )


class DiffusionSidecar:
    def enabled(self) -> bool:
        return settings.enable_diffusion_sidecar

    def generate(self, *_args: Iterable[object], **_kwargs: object) -> None:
        raise RuntimeError("Diffusion sidecar is a disabled future integration.")
