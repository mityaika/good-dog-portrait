from __future__ import annotations

import asyncio

import pytest
from test_reference_policy import Vision, photo

from app.config import settings
from app.services import reference_preparation as module
from app.services.cleanup_types import CleanupRejected, CleanupUnavailable
from app.services.validation_cache import AcceptedValidationCache


def prepare(vision, cache, data=None, **kwargs):
    return asyncio.run(
        module.ReferencePreparationService(vision=vision, cache=cache, privacy=kwargs.pop("privacy", None)).prepare(
            data=data or photo(),
            content_type=kwargs.pop("content_type", "image/jpeg"),
            **kwargs,
        )
    )


def test_exact_repeat_reuses_assessment_and_preserves_pixels():
    cache, vision = AcceptedValidationCache(), Vision()
    first = prepare(vision, cache)
    second = prepare(vision, cache)
    assert len(vision.seen) == 1
    assert first.reference == second.reference and first.face == second.face
    assert first.validation == second.validation
    assert all(isinstance(k, bytes) and len(k) == 32 for k in cache._entries)
    assert set(next(iter(cache._entries.values()))[1]) == set(vision.result.model_dump())


def test_exact_bytes_and_policy_model_changes_invalidate(monkeypatch):
    cache, vision = AcceptedValidationCache(), Vision()
    data = photo()
    prepare(vision, cache, data)
    prepare(vision, cache, data + b"different-metadata")
    monkeypatch.setattr(module, "REFERENCE_POLICY", "next-policy")
    prepare(vision, cache, data)
    monkeypatch.setattr(module, "REFERENCE_PROMPT", module.REFERENCE_PROMPT + " New instruction.")
    prepare(vision, cache, data)
    monkeypatch.setattr(settings, "openai_vision_model", "different-model")
    prepare(vision, cache, data)
    assert len(vision.seen) == 5


def test_privacy_runs_on_hits_and_mask_output_changes_invalidate():
    cache, vision = AcceptedValidationCache(), Vision()

    class Privacy:
        calls = 0
        color = (240, 237, 229)

        def prepare(self, image, deadline):
            self.calls += 1
            image.paste(self.color, (0, 0, 100, 100))
            return image, 1

    privacy = Privacy()
    prepare(vision, cache)
    prepare(vision, cache, privacy=privacy, mask_human_faces=True)
    prepare(vision, cache, privacy=privacy, mask_human_faces=True)
    assert len(vision.seen) == 2 and privacy.calls == 2
    privacy.color = (240, 240, 240)
    prepare(vision, cache, privacy=privacy, mask_human_faces=True)
    assert len(vision.seen) == 3

    class Unavailable:
        def prepare(self, image, deadline):
            raise CleanupUnavailable("Privacy unavailable")

    with pytest.raises(CleanupUnavailable):
        prepare(vision, cache, privacy=Unavailable(), mask_human_faces=True)
    assert len(vision.seen) == 3


def test_ttl_does_not_slide_and_lru_is_bounded():
    now = [0]
    cache = AcceptedValidationCache(ttl_seconds=10, max_entries=2, clock=lambda: now[0])
    cache.put(b"a", {"score": 90})
    cache.put(b"b", {"score": 80})
    now[0] = 9
    copy = cache.get(b"a")
    copy["score"] = 0
    assert cache.get(b"a")["score"] == 90
    cache.put(b"c", {"score": 70})
    assert cache.get(b"b") is None
    now[0] = 10
    assert cache.get(b"a") is None and cache.get(b"c") is not None


def test_rejection_and_encoding_failure_are_never_cached(monkeypatch):
    cache, vision = AcceptedValidationCache(), Vision(dog_count=2)
    for _ in range(2):
        with pytest.raises(CleanupRejected):
            prepare(vision, cache)
    assert len(vision.seen) == 2 and not cache._entries
    vision = Vision()
    monkeypatch.setattr(settings, "photo_cleanup_max_reference_bytes", 1024)
    with pytest.raises(CleanupRejected):
        prepare(vision, cache)
    assert not cache._entries


def test_provider_failure_not_cached_and_hit_cannot_bypass_limits(monkeypatch):
    class Unavailable(Vision):
        async def assess_reference(self, image):
            raise CleanupUnavailable("Provider unavailable")

    cache = AcceptedValidationCache()
    with pytest.raises(CleanupUnavailable):
        prepare(Unavailable(), cache)
    assert not cache._entries
    vision = Vision()
    prepare(vision, cache)
    with pytest.raises(CleanupRejected):
        prepare(vision, cache, content_type="image/gif")
    monkeypatch.setattr(settings, "photo_cleanup_max_reference_bytes", 1024)
    with pytest.raises(CleanupRejected):
        prepare(vision, cache)
    assert len(vision.seen) == 1


def test_default_disabled_and_shared_cache_enabled(monkeypatch):
    monkeypatch.setattr(settings, "photo_validation_cache_ttl_seconds", 0)
    assert module.ReferencePreparationService(vision=Vision()).cache is None
    monkeypatch.setattr(settings, "photo_validation_cache_ttl_seconds", 900)
    first = module.ReferencePreparationService(vision=Vision())
    second = module.ReferencePreparationService(vision=Vision())
    assert first.cache is second.cache
