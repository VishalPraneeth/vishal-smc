"""Free multi-source Indian financial news engine.

Public API is intentionally the same as the old ``sx/news.py``:

    search(q, days=30, limit=20)
    sector(name, wait=True)
    stock(sym, company)
    market()
    warm(names)

Every article keeps the legacy ``time``, ``title``, ``source``, ``link`` and
``tag`` fields.  New fields (``tags``, ``symbols``, ``sectors``, ``published_at``,
``related_sources``, ``coverage_count`` ...) are additive.

Only free RSS/official feeds are used.  Publishers whose terms are not confirmed
are disabled by default; see ``docs/news-sources.md``.
"""
from .config import QUERY, SOURCE_DEFS
from .engine import (
    NewsEngine,
    get_engine,
    market,
    search,
    sector,
    set_engine,
    source_status,
    stock,
    warm,
)
from .classifier import classify, primary_tag, tag

__all__ = [
    "QUERY",
    "SOURCE_DEFS",
    "NewsEngine",
    "get_engine",
    "set_engine",
    "search",
    "sector",
    "stock",
    "market",
    "warm",
    "source_status",
    "classify",
    "primary_tag",
    "tag",
]
