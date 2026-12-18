from __future__ import annotations

import logging
import time
from uuid import uuid4

from app.config import settings

logger = logging.getLogger("dog_portrait.openai_limiter")


class OpenAIPreviewConcurrencyLimiter:
    KEY = "openai:preview:in_flight"
    TTL_SECONDS = 15 * 60
    WAIT_TIMEOUT_SECONDS = 5 * 60
    POLL_INTERVAL_SECONDS = 0.25
    ACQUIRE_SCRIPT = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local expires_at = tonumber(ARGV[2])
local token = ARGV[3]
local max_in_flight = tonumber(ARGV[4])
local ttl_seconds = tonumber(ARGV[5])
redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
if redis.call('ZCARD', key) < max_in_flight then
  redis.call('ZADD', key, expires_at, token)
  redis.call('EXPIRE', key, ttl_seconds)
  return 1
end
return 0
"""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        max_in_flight: int | None = None,
        token: str | None = None,
    ) -> None:
        self.redis_url = redis_url or settings.redis_url
        self.max_in_flight = settings.openai_preview_max_in_flight if max_in_flight is None else max_in_flight
        self.token = token or f"{time.time_ns()}:{uuid4()}"
        self._client = None
        self._acquired = False

    def __enter__(self) -> OpenAIPreviewConcurrencyLimiter:
        self.acquire()
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.release()

    def acquire(self) -> bool:
        if self.max_in_flight <= 0:
            return False
        try:
            client = self._redis_client()
        except Exception:
            logger.warning("openai_preview_limiter_unavailable", exc_info=True)
            return False
        deadline = time.monotonic() + self.WAIT_TIMEOUT_SECONDS
        while True:
            now_ms = int(time.time() * 1000)
            expires_at_ms = now_ms + (self.TTL_SECONDS * 1000)
            try:
                acquired = client.eval(
                    self.ACQUIRE_SCRIPT,
                    1,
                    self.KEY,
                    now_ms,
                    expires_at_ms,
                    self.token,
                    int(self.max_in_flight),
                    self.TTL_SECONDS,
                )
            except Exception:
                logger.warning("openai_preview_limiter_acquire_failed", exc_info=True)
                return False
            if acquired:
                self._acquired = True
                return True
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for an OpenAI preview generation slot.")
            time.sleep(self.POLL_INTERVAL_SECONDS)

    def release(self) -> None:
        if not self._acquired or self._client is None:
            return
        try:
            self._client.zrem(self.KEY, self.token)
        except Exception:
            logger.warning("openai_preview_limiter_release_failed", exc_info=True)
        finally:
            self._acquired = False

    def _redis_client(self):
        if self._client is None:
            import redis

            self._client = redis.Redis.from_url(self.redis_url)
        return self._client
