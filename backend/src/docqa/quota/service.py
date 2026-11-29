"""The global daily question cap (ADR-0016) and its QuotaStore port.

One counter per UTC day. `take` is an atomic check-and-increment, so two
replicas can never both take the last question of the day.
"""

import threading
from datetime import date
from typing import Protocol


class QuotaStore(Protocol):
    def take(self, day: date, cap: int) -> bool:
        """Count one question against `day` and return True, unless `cap`
        questions were already counted that day: then count nothing, return False."""
        ...


class Quota:
    def __init__(self, store: QuotaStore, cap: int) -> None:
        self._store = store
        self._cap = cap

    def take(self, day: date) -> bool:
        """True if a question may run on `day` (a UTC date); it is then counted."""
        if self._cap <= 0:
            return False
        return self._store.take(day, self._cap)


class MemoryQuotaStore:
    """A counter per day. For tests and DOCQA_ADAPTERS=memory; forgets on restart."""

    def __init__(self) -> None:
        self._counts: dict[date, int] = {}
        self._lock = threading.Lock()  # sync handlers run in a threadpool (ADR-0011)

    def take(self, day: date, cap: int) -> bool:
        with self._lock:
            used = self._counts.get(day, 0)
            if used >= cap:
                return False
            self._counts[day] = used + 1
            return True
