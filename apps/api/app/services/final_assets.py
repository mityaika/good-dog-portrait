from __future__ import annotations

import io
from pathlib import PurePosixPath

from PIL import Image, ImageOps, UnidentifiedImageError

from app.models import Order
from app.services.storage import StorageService, object_key


class FinalAssetService:
    GALLERY_THUMBNAIL_SIZE = (480, 720)

    def __init__(self, storage: StorageService | None = None) -> None:
        self.storage = storage or StorageService()

    def available_final_key(self, order: Order) -> str | None:
        key = self.valid_final_key(order)
        if key is None:
            return None
        try:
            self._verify_image(self.storage.read_bytes(key))
        except (FileNotFoundError, OSError, UnidentifiedImageError):
            return None
        return key

    def valid_final_key(self, order: Order) -> str | None:
        if order.payment_status != "paid" or order.render_status != "rendered" or order.final_render is None:
            return None
        key = order.final_render.image_path
        if not self._is_final_storage_key(order, key):
            return None
        return key

    def ensure_gallery_thumbnail(self, order: Order) -> str | None:
        final_key = self.valid_final_key(order)
        if final_key is None:
            return None

        thumbnail_key = self.gallery_thumbnail_key(order)
        if self.storage.exists(thumbnail_key):
            return thumbnail_key

        try:
            data = self.storage.read_bytes(final_key)
            thumbnail = self._thumbnail_bytes(data)
        except (FileNotFoundError, OSError, UnidentifiedImageError):
            return None

        self.storage.put_bytes(thumbnail_key, thumbnail)
        return thumbnail_key

    def gallery_thumbnail_key(self, order: Order) -> str:
        return object_key("finals", order.id, "gallery-thumb.jpg")

    def _is_final_storage_key(self, order: Order, key: str) -> bool:
        path = PurePosixPath(key.lstrip("/"))
        if not path.parts or path.parts[0] != "finals":
            return False
        lower_key = key.lower()
        if "watermark" in lower_key or "/share/" in lower_key:
            return False
        if key in {order.preview_image.image_path, order.preview_image.watermarked_path}:
            return False
        return True

    def _thumbnail_bytes(self, data: bytes) -> bytes:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            thumbnail = ImageOps.fit(
                image,
                self.GALLERY_THUMBNAIL_SIZE,
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.42),
            )
            output = io.BytesIO()
            thumbnail.save(output, format="JPEG", quality=84, optimize=True)
            return output.getvalue()

    def _verify_image(self, data: bytes) -> None:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
