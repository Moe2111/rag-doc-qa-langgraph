"""Per-IP rate limits: a sliding window per client, in process memory.

Each replica counts on its own, so with max 2 replicas a client can get up to
twice the limit; the global daily cap (quota) is the hard ceiling (ADR-0016).
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable

from fastapi import Request

_MAX_TRACKED_CLIENTS = 10_000


def client_ip(request: Request) -> str:
    """The rightmost X-Forwarded-For entry: the one Container Apps ingress
    appends, so a client can't spoof it by sending its own header. Without a
    proxy (local runs) the socket peer is used."""
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",")]
    forwarded = [part for part in forwarded if part]
    if forwarded:
        return forwarded[-1]
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """At most `limit` hits per `window` seconds per key."""

    def __init__(
        self, limit: int, window: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit = limit
        self._window = window
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()  # sync handlers run in a threadpool (ADR-0011)

    def hit(self, key: str) -> int | None:
        """Count a hit for `key`. None if allowed, else whole seconds until a retry can pass."""
        now = self._clock()
        with self._lock:
            if len(self._hits) > _MAX_TRACKED_CLIENTS:
                self._forget_idle(now)
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self._window:
                hits.popleft()
            if len(hits) >= self._limit:
                return max(1, math.ceil(hits[0] + self._window - now))
            hits.append(now)
            return None

    def _forget_idle(self, now: float) -> None:
        idle = [
            key for key, hits in self._hits.items() if not hits or hits[-1] <= now - self._window
        ]
        for key in idle:
            del self._hits[key]
