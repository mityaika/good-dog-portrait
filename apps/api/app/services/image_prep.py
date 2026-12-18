from __future__ import annotations

import io

from PIL import Image, ImageOps

from app.services.storage import StorageService, object_key


class ImagePrepService:
    def __init__(self, storage: StorageService | None = None) -> None:
        self.storage = storage or StorageService()

    def prepare(self, *, upload_id: str, data: bytes) -> tuple[str, str]:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)

            normalized = self._jpeg_bytes(image, quality=92)
            normalized_key = object_key("uploads", upload_id, "normalized.jpg")
            self.storage.put_bytes(normalized_key, normalized)

            face_crop = self._face_chest_crop(image)
            face_key = object_key("uploads", upload_id, "face-crop.jpg")
            self.storage.put_bytes(face_key, self._jpeg_bytes(face_crop, quality=92))
            return normalized_key, face_key

    def _face_chest_crop(self, image: Image.Image) -> Image.Image:
        width, height = image.size
        side = min(width, height)
        left = max(0, int((width - side) / 2))
        top = max(0, int(height * 0.08))
        bottom = min(height, top + side)
        if bottom - top < side:
            top = max(0, bottom - side)
        crop = image.crop((left, top, left + side, bottom))
        return crop.resize((1024, 1024), Image.Resampling.LANCZOS)

    def _jpeg_bytes(self, image: Image.Image, quality: int) -> bytes:
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=quality, optimize=True)
        return output.getvalue()
