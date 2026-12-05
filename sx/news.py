"""Backward-compatible facade for the multi-source news engine.

The implementation lives in the top-level ``news`` package (sources, normaliser,
classifier, deduplicator, cache and engine).  Existing callers of ``sx.news``
keep the same functions and response fields.

Only free sources are used.  Google News, RBI and SEBI are on by default;
publisher feeds whose terms/availability are not confirmed are disabled and can
be enabled with the ``NEWS_ENABLE_*`` environment variables documented in
``docs/news-sources.md``.
"""
from news import (  # noqa: F401  (re-exported for existing callers)
    QUERY,
    classify,
    get_engine,
    market,
    primary_tag,
    search,
    sector,
    set_engine,
    source_status,
    stock,
    tag,
    warm,
)

__all__ = [
    "QUERY",
    "search",
    "sector",
    "stock",
    "market",
    "warm",
    "tag",
    "classify",
    "primary_tag",
    "source_status",
    "get_engine",
    "set_engine",
]
