"""Per-IP token buckets for expensive or abusable endpoints.

In-memory, so limits are per instance; that is enough for one instance and is documented as best effort.
A shared limiter (Postgres or Redis) is the upgrade path when running several instances.
"""

from __future__ import annotations

import threading
import time

from .errors import ApiError


class TokenBucket:
    def __init__(self, per_minute: int, burst: int | None = None) -> None:
        self.rate = per_minute / 60.0
        self.capacity = float(burst if burst is not None else per_minute)
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            tokens, last = self._buckets.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens < 1.0:
                self._buckets[key] = (tokens, now)
                return False
            self._buckets[key] = (tokens - 1.0, now)
            if len(self._buckets) > 10_000:  # bound memory under address churn
                self._buckets.clear()
            return True

    def check(self, key: str) -> None:
        if not self.allow(key):
            raise ApiError(429, "rate_limited", "Too many requests from this address. Try again in a minute.")
