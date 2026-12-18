from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import call, patch

import pytest

from app.config import settings
from app.services.storage import StorageService


@pytest.mark.parametrize("transient", [True, False])
def test_windows_resolve_retry_still_requires_storage_containment(monkeypatch, tmp_path, transient):
    service = StorageService(root=str(tmp_path))
    monkeypatch.setattr("app.services.storage.os_name", "nt")
    key = "previews/example/slot-0.jpg"
    root = tmp_path.resolve()
    candidate = root / key
    outside = root.parent / "outside.jpg"
    results = [root, outside, candidate if transient else outside]
    with patch.object(Path, "resolve", autospec=True, side_effect=results) as resolve:
        if transient:
            assert service.path_for(key) == candidate
        else:
            with pytest.raises(ValueError, match="Invalid storage key"):
                service.path_for(key)
        assert resolve.call_args_list == [call(service.root), call(candidate), call(candidate)]


def test_put_bytes_writes_locally_and_uploads_to_s3(monkeypatch, tmp_path) -> None:
    uploads: list[dict[str, object]] = []

    class FakeClient:
        def put_object(self, **kwargs: object) -> None:
            uploads.append(kwargs)

    monkeypatch.setattr(settings, "s3_endpoint", "https://r2.example")
    monkeypatch.setattr(settings, "s3_bucket", "good-dog-portrait")
    monkeypatch.setattr(settings, "s3_access_key", "access")
    monkeypatch.setattr(settings, "s3_secret_key", "secret")

    service = StorageService(root=str(tmp_path))
    service._s3_client = FakeClient()

    key = service.put_bytes("renders/final.jpg", b"image-bytes")

    assert key == "renders/final.jpg"
    assert (tmp_path / "renders" / "final.jpg").read_bytes() == b"image-bytes"
    assert uploads == [
        {
            "Bucket": "good-dog-portrait",
            "Key": "renders/final.jpg",
            "Body": b"image-bytes",
            "ContentType": "image/jpeg",
        }
    ]


def test_read_bytes_downloads_from_s3_and_caches_locally(monkeypatch, tmp_path) -> None:
    download_calls: list[tuple[str, str]] = []

    class FakeClient:
        def get_object(self, *, Bucket: str, Key: str):
            download_calls.append((Bucket, Key))
            return {"Body": io.BytesIO(b"remote-image")}

    monkeypatch.setattr(settings, "s3_endpoint", "https://r2.example")
    monkeypatch.setattr(settings, "s3_bucket", "good-dog-portrait")
    monkeypatch.setattr(settings, "s3_access_key", "access")
    monkeypatch.setattr(settings, "s3_secret_key", "secret")

    service = StorageService(root=str(tmp_path))
    service._s3_client = FakeClient()

    first = service.read_bytes("previews/watermarked.jpg")
    second = service.read_bytes("previews/watermarked.jpg")

    assert first == b"remote-image"
    assert second == b"remote-image"
    assert download_calls == [("good-dog-portrait", "previews/watermarked.jpg")]
    assert (tmp_path / "previews" / "watermarked.jpg").read_bytes() == b"remote-image"


def test_signed_url_uses_presigned_url_when_s3_is_enabled(monkeypatch, tmp_path) -> None:
    captured: dict[str, object] = {}

    class FakeClient:
        def generate_presigned_url(self, operation: str, *, Params: dict[str, str], ExpiresIn: int) -> str:
            captured["operation"] = operation
            captured["params"] = Params
            captured["expires"] = ExpiresIn
            return "https://r2.example/presigned"

    monkeypatch.setattr(settings, "s3_endpoint", "https://r2.example")
    monkeypatch.setattr(settings, "s3_bucket", "good-dog-portrait")
    monkeypatch.setattr(settings, "s3_access_key", "access")
    monkeypatch.setattr(settings, "s3_secret_key", "secret")

    service = StorageService(root=str(tmp_path))
    service._s3_client = FakeClient()

    url = service.signed_url("orders/final.jpg", expires_in=120)

    assert url == "https://r2.example/presigned"
    assert captured == {
        "operation": "get_object",
        "params": {"Bucket": "good-dog-portrait", "Key": "orders/final.jpg"},
        "expires": 120,
    }


def test_signed_url_and_verify_signature_work_without_s3(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "s3_endpoint", None)
    monkeypatch.setattr(settings, "s3_access_key", None)
    monkeypatch.setattr(settings, "s3_secret_key", None)
    monkeypatch.setattr(settings, "api_base_url", "https://api.example.test")
    monkeypatch.setattr(settings, "secret_key", "local-secret")

    service = StorageService(root=str(tmp_path))

    url = service.signed_url("files/dog.jpg", expires_in=60)
    query = url.split("?", 1)[1]
    params = dict(part.split("=", 1) for part in query.split("&"))

    assert url.startswith("https://api.example.test/api/files/files/dog.jpg?")
    assert service.verify_signature("files/dog.jpg", int(params["expires"]), params["signature"]) is True
    assert service.verify_signature("files/dog.jpg", int(params["expires"]) - 3600, params["signature"]) is False
