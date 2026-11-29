"""Postgres QuotaStore: one `daily_usage` row per UTC day (ADR-0016).

The table is created by corpus/schema.sql, which PostgresChunkStore.connect
applies at startup (ADR-0015); wiring builds the chunk store first.
"""

from datetime import date

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool

type _Pool = ConnectionPool[Connection[TupleRow]]

# The row lock taken by ON CONFLICT makes the check and the increment one step:
# the WHERE sees the latest committed count, so concurrent takes never overshoot.
_TAKE = """
    INSERT INTO daily_usage (day, questions) VALUES (%(day)s, 1)
    ON CONFLICT (day) DO UPDATE SET questions = daily_usage.questions + 1
    WHERE daily_usage.questions < %(cap)s
    RETURNING questions
"""


class PostgresQuotaStore:
    def __init__(self, pool: _Pool) -> None:
        self._pool = pool

    @classmethod
    def connect(cls, url: str) -> "PostgresQuotaStore":
        pool: _Pool = ConnectionPool(url, min_size=1, max_size=2, open=False)
        pool.open()
        return cls(pool)

    def close(self) -> None:
        self._pool.close()

    def take(self, day: date, cap: int) -> bool:
        """Callers guarantee cap >= 1 (Quota.take), so a first insert never overshoots."""
        with self._pool.connection() as conn:
            row = conn.execute(_TAKE, {"day": day, "cap": cap}).fetchone()
        return row is not None
