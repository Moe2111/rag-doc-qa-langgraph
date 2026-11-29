"""The quota module: the global daily question cap (ADR-0016).

Public interface (import only these; see docs/ARCHITECTURE.md, Modules):
    Quota               the facade: take(day) -> bool
    QuotaStore          the counter port
    MemoryQuotaStore    the in-memory adapter (tests, DOCQA_ADAPTERS=memory)
    PostgresQuotaStore  one daily_usage row per UTC day

wiring.py is the only caller that picks an adapter (ADR-0008).
"""

from docqa.quota.postgres import PostgresQuotaStore
from docqa.quota.service import MemoryQuotaStore, Quota, QuotaStore

__all__ = ["MemoryQuotaStore", "PostgresQuotaStore", "Quota", "QuotaStore"]
