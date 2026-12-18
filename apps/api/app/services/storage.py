from __future__ import annotations

import hashlib
import hmac
import mimetypes
import time
from contextlib import suppress
from os import name as os_name
from pathlib import Path, PurePosixPath
from typing import Any

from app.config import settings


class StorageService:
    def __init__(self, root: str | None = None) -> None:
        self.root = Path(root or settings.local_storage_root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._s3_client: Any | None = None

    def put_bytes(self, key: str, data: bytes) -> str:
        path = self.path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if self._use_s3:
            content_type = content_type_for_key(key)
            put_kwargs = {"Bucket": settings.s3_bucket, "Key": key, "Body": data}
            if content_type:
                put_kwargs["ContentType"] = content_type
            self._client.put_object(**put_kwargs)
        return key

    def read_bytes(self, key: str) -> bytes:
        path = self.path_for(key)
        if path.exists():
            return path.read_bytes()
        if self._use_s3:
            response = self._client.get_object(Bucket=settings.s3_bucket, Key=key)
            data = response["Body"].read()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return data
        return path.read_bytes()

    def path_for(self, key: str) -> Path:
        clean = PurePosixPath(key.lstrip("/"))
        if not clean.parts or any(part in {"", ".", ".."} for part in clean.parts):
            raise ValueError("Invalid storage key.")
        root = self.root.resolve()
        candidate = root.joinpath(*clean.parts)
        path = candidate.resolve()
        if os_name == "nt" and not path.is_relative_to(root):
            # A sibling creating the directory mid-resolve can leave a \\?\ prefix
            # on just the child. Resolve the original path once more before checking.
            path = candidate.resolve()
        if not path.is_relative_to(root):
            raise ValueError("Invalid storage key.")
        return path

    def exists(self, key: str) -> bool:
        return self.path_for(key).exists()

    def delete(self, key: str) -> None:
        with suppress(FileNotFoundError):
            self.path_for(key).unlink()
        if self._use_s3:
            self._client.delete_object(Bucket=settings.s3_bucket, Key=key)

    def signed_url(self, key: str, expires_in: int = 3600) -> str:
        if self._use_s3:
            return self._client.generate_presigned_url(
                "get_object",
                Params={"Bucket": settings.s3_bucket, "Key": key},
                ExpiresIn=expires_in,
            )
        expires = int(time.time()) + expires_in
        signature = self._signature(key, expires)
        return f"{settings.api_base_url}/api/files/{key}?expires={expires}&signature={signature}"

    def verify_signature(self, key: str, expires: int, signature: str) -> bool:
        if expires < int(time.time()):
            return False
        expected = self._signature(key, expires)
        return hmac.compare_digest(signature, expected)

    def _signature(self, key: str, expires: int) -> str:
        payload = f"{key}.{expires}"
        return hmac.new(settings.secret_key.encode(), payload.encode(), hashlib.sha256).hexdigest()

    @property
    def _use_s3(self) -> bool:
        return bool(settings.s3_endpoint and settings.s3_access_key and settings.s3_secret_key)

    @property
    def _client(self) -> Any:
        if self._s3_client is None:
            import boto3

            self._s3_client = boto3.client(
                "s3",
                endpoint_url=settings.s3_endpoint,
                region_name=settings.s3_region,
                aws_access_key_id=settings.s3_access_key,
                aws_secret_access_key=settings.s3_secret_key,
            )
        return self._s3_client


def extension_for_content_type(content_type: str | None) -> str:
    if content_type in {"image/heic", "image/heif"}:
        return "heic"
    if content_type == "image/png":
        return "png"
    if content_type == "image/webp":
        return "webp"
    return "jpg"


def content_type_for_key(key: str) -> str | None:
    return mimetypes.guess_type(PurePosixPath(key).name)[0]


def object_key(*parts: str) -> str:
    return PurePosixPath(*[part.strip("/") for part in parts if part.strip("/")]).as_posix()
