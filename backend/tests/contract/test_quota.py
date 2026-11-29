"""Quota contract suite: both QuotaStore adapters behave the same (ADR-0016).
The postgres parameter is marked so `-m "not postgres"` skips it without a database."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import psycopg
import pytest

from docqa.corpus import PostgresChunkStore
from docqa.quota import MemoryQuotaStore, PostgresQuotaStore, Quota, QuotaStore

_TEST_DAY = date(1900, 1, 1)  # long past, so no real day's counter is touched


@pytest.fixture(
    params=[
        pytest.param("memory"),
        pytest.param("postgres", marks=pytest.mark.postgres),
    ]
)
def store(request: pytest.FixtureRequest) -> Iterator[QuotaStore]:
    if request.param == "memory":
        yield MemoryQuotaStore()
        return
    url: str = request.getfixturevalue("database_url")
    PostgresChunkStore.connect(url).close()  # applies schema.sql, which creates daily_usage
    with psycopg.connect(url, autocommit=True) as conn:  # forget earlier runs' test days
        conn.execute("DELETE FROM daily_usage WHERE day < %s", (date(2000, 1, 1),))
    postgres = PostgresQuotaStore.connect(url)
    try:
        yield postgres
    finally:
        postgres.close()


def test_the_cap_allows_exactly_cap_questions_a_day(store: QuotaStore) -> None:
    quota, day = Quota(store, cap=3), _TEST_DAY

    taken = [quota.take(day) for _ in range(5)]

    assert taken == [True, True, True, False, False]


def test_each_day_has_its_own_count(store: QuotaStore) -> None:
    quota, day = Quota(store, cap=1), _TEST_DAY
    quota.take(day)

    assert quota.take(day + timedelta(days=1))


def test_a_zero_cap_allows_nothing(store: QuotaStore) -> None:
    assert not Quota(store, cap=0).take(_TEST_DAY)


def test_concurrent_takes_never_exceed_the_cap(store: QuotaStore) -> None:
    quota, day = Quota(store, cap=5), _TEST_DAY

    with ThreadPoolExecutor(max_workers=8) as pool:
        taken = list(pool.map(quota.take, [day] * 20))

    assert taken.count(True) == 5
