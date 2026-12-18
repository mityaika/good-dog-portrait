"""Test-only provider responses; real Celery, Redis, storage and verification gates."""
import io
import time

import redis
from PIL import Image

from app.config import settings
from app.services.artwork_verification import ArtworkHumanInspection
from app.services.cleanup_vision import CleanupVision
from app.services.openai_image import OpenAIImageService
from app.services.openai_limiter import OpenAIPreviewConcurrencyLimiter
from app.tasks import celery_app  # noqa: F401

assert settings.app_env == "test" and not settings.openai_api_key
client = redis.Redis.from_url(settings.redis_url)
current_key = ""


def generate(self, *, idempotency_key, **_):
    global current_key
    current_key = idempotency_key
    with OpenAIPreviewConcurrencyLimiter():
        client.incr(f"test:calls:{current_key}")
        client.set(f"test:started:{current_key}", "1")
        while client.exists(f"test:hold:{current_key}"):
            time.sleep(0.05)
        output = io.BytesIO()
        Image.new("RGB", (900, 1200), (65, 45, 30)).save(output, format="JPEG")
        return output.getvalue()


async def assess(self, prompt, images, schema, *, stage=None):
    client.rpush(f"test:checks:{current_key}", stage)
    if schema is ArtworkHumanInspection:
        return schema(inspected_views=list(range(1, len(images) + 1)), human_parts=[], uncertain=False)
    return schema(dog_count=1, other_animal_count=0, human_remnants=False,
                  identity_matches=not client.exists(f"test:reject:{current_key}"),
                  text_checks=[{"view": i, "mark": "none"} for i in range(1, len(images))],
                  anatomy_sound=True, face_complete=True, visible_text=False, uncertain=False)


OpenAIImageService.generate_preview_slot = generate
CleanupVision._request = assess
