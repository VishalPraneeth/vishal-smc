"""Normalize raw Market Pulse payloads into the internal snapshot model.

The public category records contain only verified fields.  The complete raw
source records are preserved under ``snapshot["raw"]`` for debugging and are
never included in API responses.
"""
from __future__ import annotations

import copy

from . import SCHEMA_VERSION
from . import config as CFG
from . import validation as V


TIMESTAMP_KEYS = ("source_timestamp", "as_of", "asOf", "data_timestamp", "updated_at", "timestamp")


def _meta_dicts(raw):
    out = []
    if not isinstance(raw, dict):
        return out
    for cand in (raw.get("_fixture_meta"), raw.get("meta"), raw.get("metadata")):
        if isinstance(cand, dict):
            out.append(cand)
    payload = raw.get("payload")
    if isinstance(payload, dict):
        for cand in (payload.get("_fixture_meta"), payload.get("meta"), payload.get("metadata")):
            if isinstance(cand, dict):
                out.append(cand)
        data = payload.get("data")
        if isinstance(data, dict):
            for cand in (data.get("_fixture_meta"), data.get("meta"), data.get("metadata")):
                if isinstance(cand, dict):
                    out.append(cand)
    data = raw.get("data")
    if isinstance(data, dict):
        for cand in (data.get("_fixture_meta"), data.get("meta"), data.get("metadata")):
            if isinstance(cand, dict):
                out.append(cand)
    return out


def extract_envelope(raw):
    """Return ``(category_container, fixture_meta, timestamp_candidates)``.

    Accepts the TradeFinder ``{status, payload:{data:{...}}}`` envelope, a
    ``{data:{...}}`` envelope or a flat category object.
    """
    fixture_meta = {}
    ts_candidates = []
    if not isinstance(raw, dict):
        return raw, fixture_meta, ts_candidates

    for m in _meta_dicts(raw):
        if m and not fixture_meta:
            fixture_meta = m
        for k in TIMESTAMP_KEYS:
            if m.get(k) not in (None, ""):
                ts_candidates.append(m.get(k))
                break

    container = raw
    for k in TIMESTAMP_KEYS:
        if raw.get(k) not in (None, ""):
            ts_candidates.append(raw.get(k))
            break
    payload = raw.get("payload")
    if isinstance(payload, dict):
        for k in TIMESTAMP_KEYS:
            if payload.get(k) not in (None, ""):
                ts_candidates.append(payload.get(k))
                break
        data = payload.get("data")
        if isinstance(data, dict):
            container = data
        else:
            container = payload
    elif isinstance(raw.get("data"), dict):
        d = raw["data"]
        for k in TIMESTAMP_KEYS:
            if d.get(k) not in (None, ""):
                ts_candidates.append(d.get(k))
                break
        container = d
    return container, fixture_meta, ts_candidates


def normalize_record(category, raw_record, warnings):
    rec = {"symbol": V.normalize_symbol(raw_record.get("Symbol"))}
    for field_key, spec in CFG.FIELD_MAPPINGS[category].items():
        raw_val = raw_record.get(spec["source_field"])
        vals, ws = V.validate_category_value(category, field_key, spec, raw_val)
        rec[field_key] = vals
        for w in ws:
            w["symbol"] = rec["symbol"]
            warnings.append(w)
    return rec


def normalize_response(raw, *, mode, retrieved_at, source_info=None):
    """Validate and normalize one source response.

    Raises ``ResponseValidationError`` when the root response is unusable.
    Returns a snapshot containing public normalized categories and raw copies.
    """
    container, fixture_meta, ts_candidates = extract_envelope(raw)
    valid, errors, warnings, report = V.validate_payload(container)
    if not valid:
        raise V.ResponseValidationError("; ".join(errors) or "invalid Market Pulse response", errors, warnings)

    warnings = list(warnings)
    categories = {}
    raw_map = {}
    for cat in CFG.CATEGORIES:
        rows = container.get(cat) if isinstance(container, dict) else None
        if not isinstance(rows, list):
            rows = []
        raw_map[cat] = copy.deepcopy(rows)
        out = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            rec = normalize_record(cat, row, warnings)
            if rec["symbol"]:
                out.append(rec)
        categories[cat] = out

    # Source timestamp: only what the source wrapped/fixture explicitly supplies.
    source_timestamp = None
    for cand in ts_candidates:
        if mode == "fixture" and cand == fixture_meta.get("source_timestamp"):
            pass
        dt = V.parse_timestamp(cand)
        if dt is not None:
            source_timestamp = dt.isoformat(timespec="seconds")
            break
        warnings.append(V.warning("invalid_source_timestamp", f"source timestamp {cand!r} is invalid; source_timestamp set to null"))

    if mode == "fixture":
        label = fixture_meta.get("label") or "DEMO FIXTURE - synthetic sample, not live TradeFinder data"
        note = fixture_meta.get("note") or "Fixture mode only; not live market data."
    else:
        label = None
        note = None

    source = {
        "name": CFG.SOURCE_NAME,
        "page": CFG.SOURCE_PAGE,
        "mode": mode,
        "is_live": mode == "live",
        "label": label,
        "note": note,
    }
    if source_info:
        for k, v in source_info.items():
            if k not in ("mode", "is_live"):
                source[k] = v

    return {
        "schema_version": SCHEMA_VERSION,
        "data_mode": mode,
        "demo": mode != "live",
        "source": source,
        "source_timestamp": source_timestamp,
        "source_timestamp_note": fixture_meta.get("source_timestamp_note") if mode == "fixture" else None,
        "retrieved_at": retrieved_at,
        "categories": categories,
        "raw": raw_map,
        "warnings": warnings,
        "validation": {
            "valid": True,
            "errors": [],
            "warnings": warnings,
            "category_report": report,
        },
    }
