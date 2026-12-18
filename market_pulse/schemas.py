"""Typed response schemas and API serializers for Market Pulse.

``RawRecord`` is internal-only.  The API serializers emit verified display
fields and metadata only; raw source keys (``param_*``) are never serialized.
"""
from __future__ import annotations

from typing import Any, Literal, Optional, TypedDict

from . import config as CFG


class QualityWarning(TypedDict):
    code: str
    message: str
    category: Optional[str]
    symbol: Optional[str]


class SourceMeta(TypedDict, total=False):
    name: str
    page: Optional[str]
    mode: str
    is_live: bool
    label: Optional[str]
    note: Optional[str]
    endpoint_configured: bool
    reference_manual_only: bool


class VerifiedRecord(TypedDict, total=False):
    symbol: str
    change_pct: Optional[float]
    sgn_pct: Optional[float]
    direction: Optional[str]
    event_time: Optional[str]
    rfac: Optional[float]
    diff: Optional[float]
    turnover_cr: Optional[float]


class RawRecord(TypedDict, total=False):
    """Internal raw source row; never returned by the API."""
    Symbol: Any
    param_0: Any
    param_1: Any
    param_2: Any
    param_3: Any


class OverlapRow(TypedDict):
    symbol: str
    categories: list[str]
    category_labels: list[str]
    appearance_count: int


class FieldDef(TypedDict):
    key: str
    label: str
    kind: str
    unit: Optional[str]
    sortable: bool
    verified: bool


class CategoryCount(TypedDict):
    id: str
    label: str
    constituent_count: int
    source_record_count: int
    scope_count: int
    filtered_count: int


class Freshness(TypedDict):
    retrieved_at: Optional[str]
    source_timestamp: Optional[str]
    source_timestamp_note: Optional[str]
    cache_age_seconds: Optional[float]
    stale: bool
    stale_reason: Optional[str]
    stale_after_seconds: float
    poll_interval_seconds: float
    data_mode: str
    demo: bool


class MetaResponse(TypedDict):
    module: str
    schema_version: int
    data_mode: str
    demo: bool
    source: SourceMeta
    source_timestamp: Optional[str]
    source_timestamp_note: Optional[str]
    retrieved_at: Optional[str]
    cache_age_seconds: Optional[float]
    stale: bool
    stale_reason: Optional[str]
    stale_after_seconds: float
    poll_interval_seconds: float
    cache_present: bool
    refresh_in_progress: bool
    cache_state: dict[str, Any]
    local_as_of: Optional[str]
    local_sync: Optional[dict[str, Any]]
    categories: list[dict[str, Any]]
    verified_fields: dict[str, list[dict[str, Any]]]
    hidden_fields: list[dict[str, Any]]
    warnings: list[QualityWarning]


class OverviewResponse(TypedDict):
    module: str
    schema_version: int
    data_mode: str
    demo: bool
    source: SourceMeta
    source_timestamp: Optional[str]
    source_timestamp_note: Optional[str]
    retrieved_at: Optional[str]
    cache_age_seconds: Optional[float]
    stale: bool
    stale_reason: Optional[str]
    stale_after_seconds: float
    poll_interval_seconds: float
    local_as_of: Optional[str]
    local_sync: Optional[dict[str, Any]]
    scope: Literal["all", "fno"]
    scope_label: str
    universe: dict[str, int]
    counts: dict[str, CategoryCount]
    categories: list[dict[str, Any]]
    overlap: list[OverlapRow]
    warnings: list[QualityWarning]


class CategoryResponse(TypedDict, total=False):
    module: str
    schema_version: int
    data_mode: str
    demo: bool
    source: SourceMeta
    source_timestamp: Optional[str]
    source_timestamp_note: Optional[str]
    retrieved_at: Optional[str]
    cache_age_seconds: Optional[float]
    stale: bool
    stale_reason: Optional[str]
    stale_after_seconds: float
    poll_interval_seconds: float
    local_as_of: Optional[str]
    local_sync: Optional[dict[str, Any]]
    category: str
    label: str
    note: str
    scope: str
    scope_label: str
    search: str
    sort: dict[str, str]
    fields: list[FieldDef]
    records: list[VerifiedRecord]
    pagination: dict[str, int]
    constituent_count: int
    source_record_count: int
    scope_count: int
    filtered_count: int
    warnings: list[QualityWarning]


class RefreshResponse(TypedDict, total=False):
    ok: bool
    status: str
    error: Optional[str]
    message: Optional[str]
    cached_preserved: bool
    data_mode: Optional[str]
    source_timestamp: Optional[str]
    retrieved_at: Optional[str]
    cache_age_seconds: Optional[float]
    stale: Optional[bool]
    constituent_counts: dict[str, int]


def public_record(category, record):
    """Project a normalized record onto the verified public schema only."""
    out = {"symbol": record.get("symbol")}
    for key in CFG.FIELD_MAPPINGS[category]:
        out[key] = record.get(key)
    return out


def category_warnings(snapshot, category):
    return [
        w for w in (snapshot.get("warnings") or [])
        if w.get("category") in (None, category)
    ]
