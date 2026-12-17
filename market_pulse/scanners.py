"""Independent filtering, sorting, counting and overlap for the seven scanners."""
from __future__ import annotations

from . import config as CFG
from .validation import normalize_symbol


class PulseError(ValueError):
    """Base error for invalid Market Pulse queries."""


class UnknownCategory(PulseError):
    """Requested scanner category does not exist."""


class InvalidQuery(PulseError):
    """A query parameter is malformed or unsupported."""


def normalize_search(q):
    return normalize_symbol(q)


def normalize_scope(scope):
    s = (scope or "all").strip().lower()
    if s not in CFG.SCOPES:
        raise InvalidQuery(f"scope must be one of {', '.join(CFG.SCOPES)}")
    return s


def _rows(snapshot, category):
    return snapshot.get("categories", {}).get(category, []) or []


def scope_rows(rows, scope, fno_symbols):
    if scope == "all":
        return list(rows)
    allowed = fno_symbols or set()
    return [r for r in rows if r.get("symbol") in allowed]


def search_rows(rows, q):
    needle = normalize_search(q)
    if not needle:
        return list(rows)
    return [r for r in rows if needle in (r.get("symbol") or "")]


def allowed_sort_keys(category):
    return {"symbol"} | set(CFG.FIELD_MAPPINGS[category].keys())


def resolve_sort(category, sort=None, direction=None):
    default_key, default_dir = CFG.DEFAULT_SORTS[category]
    key = (sort or default_key).strip()
    if key not in allowed_sort_keys(category):
        raise InvalidQuery(f"sort must be one of: {', '.join(sorted(allowed_sort_keys(category)))}")
    if direction in (None, ""):
        d = default_dir if key == default_key else "asc"
    else:
        d = str(direction).strip().lower()
        if d not in ("asc", "desc"):
            raise InvalidQuery("sort direction must be asc or desc")
    return key, d


def _sort_value(row, key, category):
    val = row.get(key)
    if key == "symbol":
        return (val or "").upper() if isinstance(val, str) else (val or "")
    kind = CFG.FIELD_MAPPINGS[category][key]["kind"]
    if kind in ("percent", "number"):
        if val is None:
            return None
        # Source breakout_beacon sorts SGN % by magnitude (absSort).
        if category == "breakout_beacon" and key == "sgn_pct":
            return abs(val)
        return val
    return (val or "").upper() if isinstance(val, str) else val


def sort_rows(rows, category, sort=None, direction=None):
    key, d = resolve_sort(category, sort, direction)
    nonnull = [r for r in rows if r.get(key) is not None]
    nulls = [r for r in rows if r.get(key) is None]
    # Source tie-break: uppercase symbol ascending, even when the primary sort
    # is descending.  Python's sort is stable, so pre-sorting by symbol and
    # then doing the primary sort preserves that order for equal keys.
    nonnull.sort(key=lambda r: (r.get("symbol") or "").upper())
    nonnull.sort(key=lambda r: _sort_value(r, key, category), reverse=(d == "desc"))
    nulls.sort(key=lambda r: (r.get("symbol") or "").upper())
    return nonnull + nulls, key, d


def category_counts(snapshot, category, scope="all", q="", fno_symbols=None):
    if category not in CFG.CATEGORIES:
        raise UnknownCategory(f"unknown Market Pulse category: {category}")
    scope = normalize_scope(scope)
    rows = _rows(snapshot, category)
    scoped = scope_rows(rows, scope, fno_symbols)
    filtered = search_rows(scoped, q)
    raw_rows = (snapshot.get("raw") or {}).get(category) or []
    return {
        "constituent_count": len(rows),
        "source_record_count": len(raw_rows),
        "scope_count": len(scoped),
        "filtered_count": len(filtered),
    }, filtered


def category_view(snapshot, category, *, scope="all", q="", sort=None, direction=None,
                  limit=500, offset=0, fno_symbols=None):
    counts, filtered = category_counts(snapshot, category, scope, q, fno_symbols)
    ordered, key, d = sort_rows(filtered, category, sort, direction)
    page = ordered[offset:offset + limit]
    return {
        "category": category,
        "label": CFG.CATEGORY_LABELS[category],
        "scope": scope,
        "scope_label": CFG.SCOPE_LABELS[scope],
        "search": normalize_search(q),
        "sort": {"key": key, "direction": d},
        "fields": CFG.field_definitions(category),
        "records": page,
        "pagination": {
            "limit": limit,
            "offset": offset,
            "filtered_total": counts["filtered_count"],
            "returned": len(page),
        },
        **counts,
    }


def overlap(snapshot, scope="all", fno_symbols=None):
    """Symbols appearing in two or more scanners, sorted alphabetically (no score)."""
    scope = normalize_scope(scope)
    hits = {}
    for cat in CFG.CATEGORIES:
        for row in scope_rows(_rows(snapshot, cat), scope, fno_symbols):
            sym = row.get("symbol")
            if not sym:
                continue
            bucket = hits.setdefault(sym, [])
            if cat not in bucket:
                bucket.append(cat)
    out = []
    for sym in sorted(hits):
        cats = [c for c in CFG.CATEGORIES if c in hits[sym]]
        if len(cats) >= 2:
            out.append({
                "symbol": sym,
                "categories": cats,
                "category_labels": [CFG.CATEGORY_LABELS[c] for c in cats],
                "appearance_count": len(cats),
            })
    return out


def universe_stats(snapshot, scope="all", fno_symbols=None):
    all_syms = set()
    scoped_syms = set()
    for cat in CFG.CATEGORIES:
        for row in _rows(snapshot, cat):
            sym = row.get("symbol")
            if not sym:
                continue
            all_syms.add(sym)
            if scope == "all" or sym in (fno_symbols or set()):
                scoped_syms.add(sym)
    return {
        "source_symbols": len(all_syms),
        "scoped_symbols": len(scoped_syms),
        "fno_universe_count": len(fno_symbols or ()),
    }
