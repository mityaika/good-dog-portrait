"""Bounded, process-local accepted assessments. Never stores images or asset IDs."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import OrderedDict
from functools import lru_cache


class AcceptedValidationCache:
    def __init__(self, *, ttl_seconds=900, max_entries=128, clock=time.monotonic):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.clock = clock
        self._secret = secrets.token_bytes(32)
        self._entries = OrderedDict()
        self._lock = threading.Lock()

    def key(self, data, image, *, namespace, privacy):
        # Exact original bytes are required. When privacy runs, also bind the result
        # to the pixels actually assessed, including any changed masking output.
        digest = hmac.new(self._secret, digestmod=hashlib.sha256)
        digest.update(json.dumps([namespace, privacy, image.size, image.mode]).encode())
        digest.update(hashlib.sha256(data).digest())
        if privacy:
            digest.update(hashlib.sha256(image.tobytes()).digest())
        return digest.digest()

    def get(self, key):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires, value = entry
            if expires <= self.clock():
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value.copy()

    def put(self, key, assessment):
        with self._lock:
            now = self.clock()
            for old_key in [k for k, (expires, _) in self._entries.items() if expires <= now]:
                del self._entries[old_key]
            self._entries[key] = (now + self.ttl_seconds, assessment.copy())
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)


@lru_cache(maxsize=1)
def configured_validation_cache(ttl_seconds):
    return AcceptedValidationCache(ttl_seconds=ttl_seconds) if ttl_seconds > 0 else None
