"""Configuration, verified field mappings and source notes for Market Pulse.

Field mappings are centralized here.  Only fields whose meaning can be tied to
the source frontend's own table/column labels are exposed to the API and UI.
Everything else is preserved in the raw source copy internally and suppressed
from user-facing tables.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import SCHEMA_VERSION

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent
DATA_DIR = PROJECT_DIR / "data"
FIXTURE_PATH = PACKAGE_DIR / "fixtures" / "demo_response.json"
OBSERVED_FIXTURE_PATH = PACKAGE_DIR / "fixtures" / "observed_2026-12-17_response.json"
CACHE_PATH = DATA_DIR / "market_pulse" / "cache.json"
LIVE_CACHE_PATH = DATA_DIR / "market_pulse" / "live_cache.json"
FNO_META_PATH = DATA_DIR / "fno_meta.json"
ENV_FILE = PROJECT_DIR / ".env"

CATEGORIES = (
    "breakout_beacon",
    "intraday_boost",
    "top_level_stocks",
    "low_level_stocks",
    "top_gainers",
    "top_losers",
    "high_powered_stocks",
)

CATEGORY_LABELS = {
    "breakout_beacon": "Breakout Beacon",
    "intraday_boost": "Intraday Boost",
    "top_level_stocks": "Top Level Stocks",
    "low_level_stocks": "Low Level Stocks",
    "top_gainers": "Top Gainers",
    "top_losers": "Top Losers",
    "high_powered_stocks": "High Power Stocks",
}

CATEGORY_NOTES = {
    "breakout_beacon": "Source columns: SGN, Symbol, %, SGN %, Time. % is verified versus previous close; SGN and SGN % are source-reported (the exact SGN % magnitude formula is not independently verified).",
    "intraday_boost": "Source columns: Symbol, %, R.Fac. % is verified versus previous close; R.Fac is shown as supplied by the source and its exact formula/units are not independently verified.",
    "top_level_stocks": "Source columns: Symbol, %, Diff. % is verified versus previous close; Diff is the source-reported value (exact formula not independently verified).",
    "low_level_stocks": "Source columns: Symbol, %, Diff. % is verified versus previous close; Diff is source-reported percentage above running day low = (LTP - day low) / day low * 100, unrounded in the API and shown at 2 decimals by the source UI.",
    "top_gainers": "Source columns: Symbol, %, R.Fac. % is verified versus previous close; R.Fac is shown as supplied by the source and its exact formula/units are not independently verified.",
    "top_losers": "Source columns: Symbol, %, R.Fac. % is verified versus previous close; R.Fac is shown as supplied by the source and its exact formula/units are not independently verified.",
    "high_powered_stocks": "Source columns: Symbol, %, T.O. % is verified versus previous close; T.O. is source-reported cash-segment turnover in the source's rupee-crore scale, shown at 2 decimals without claiming a derived score.",
}

SOURCE_NAME = "TradeFinder Market Pulse"
SOURCE_PAGE = "https://tradefinder.in/marketPulse"
SOURCE_ENDPOINT = "https://tradefinder.in/api_be/data/market_pulse"

# ---------------------------------------------------------------------------
# Central field mapping.  ``source_field`` is internal only and is never sent
# to the frontend or included in API payloads.
# ---------------------------------------------------------------------------
FIELD_MAPPINGS = {
    "breakout_beacon": {
        "direction": {
            "source_field": "param_2",
            "label": "SGN",
            "kind": "enum",
            "allowed": ("BULL", "BEAR"),
            "unit": None,
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend breakout_beacon table renders param_2 as the SGN column with BULL/BEAR signal flags.",
        },
        "change_pct": {
            "source_field": "param_0",
            "label": "%",
            "kind": "percent",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend breakout_beacon table renders param_0 in the '%' column (pctKey); verified as (param_0 - param_1) / param_1 * 100 against overlapping generic scanner rows.",
        },
        "sgn_pct": {
            "source_field": "param_1",
            "label": "SGN %",
            "kind": "number",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "medium",
            "evidence": "TradeFinder frontend breakout_beacon table has an 'SGN %' column bound to param_1, sorted by magnitude (absSort); the value is shown as supplied because its exact magnitude formula remains unverified.",
        },
        "event_time": {
            "source_field": "param_3",
            "label": "Time",
            "kind": "time_text",
            "unit": None,
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend breakout_beacon table renders param_3 in the Time column as source-provided text.",
        },
    },
    "intraday_boost": {
        "change_pct": {
            "source_field": "param_2",
            "label": "%",
            "kind": "percent",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend generic scanner table renders param_2 in the '%' column and uses it as pct; verified as (param_0 - param_1) / param_1 * 100.",
        },
        "rfac": {
            "source_field": "param_3",
            "label": "R.Fac",
            "kind": "number",
            "unit": None,
            "sortable": True,
            "verified": True,
            "confidence": "medium",
            "evidence": "TradeFinder frontend intraday_boost uses R.Fac as the score label bound to param_3 and sorts by param_3 descending; the value is exposed as source-supplied because the exact formula/units remain unverified.",
        },
    },
    "top_level_stocks": {
        "change_pct": {
            "source_field": "param_2",
            "label": "%",
            "kind": "percent",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend generic scanner table renders param_2 in the '%' column and uses it as pct; verified as (param_0 - param_1) / param_1 * 100.",
        },
        "diff": {
            "source_field": "param_3",
            "label": "Diff",
            "kind": "number",
            "unit": None,
            "sortable": True,
            "verified": True,
            "confidence": "medium",
            "evidence": "TradeFinder frontend top_level_stocks displays Diff bound to param_3, sorted ascending; observed values are tiny fixed-2-decimal numbers, so the supplied value is shown without claiming a formula.",
        },
    },
    "low_level_stocks": {
        "change_pct": {
            "source_field": "param_2",
            "label": "%",
            "kind": "percent",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend generic scanner table renders param_2 in the '%' column and uses it as pct; verified as (param_0 - param_1) / param_1 * 100.",
        },
        "diff": {
            "source_field": "param_3",
            "label": "Diff",
            "kind": "number",
            "unit": None,
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend low_level_stocks displays Diff bound to param_3, sorted ascending; verified as unrounded (LTP - running day low) / running day low * 100 and displayed at 2 decimals by the source UI.",
        },
    },
    "top_gainers": {
        "change_pct": {
            "source_field": "param_2",
            "label": "%",
            "kind": "percent",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend generic scanner renders param_2 in the '%' column and sorts top_gainers by param_2 descending; verified as (param_0 - param_1) / param_1 * 100 versus previous close.",
        },
        "rfac": {
            "source_field": "param_3",
            "label": "R.Fac",
            "kind": "number",
            "unit": None,
            "sortable": True,
            "verified": True,
            "confidence": "medium",
            "evidence": "TradeFinder frontend top_gainers renders the score column bound to param_3 with label R.Fac; the supplied value is exposed and its exact formula remains unverified.",
        },
    },
    "top_losers": {
        "change_pct": {
            "source_field": "param_2",
            "label": "%",
            "kind": "percent",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend generic scanner renders param_2 in the '%' column and sorts top_losers by param_2 ascending; verified as (param_0 - param_1) / param_1 * 100 versus previous close.",
        },
        "rfac": {
            "source_field": "param_3",
            "label": "R.Fac",
            "kind": "number",
            "unit": None,
            "sortable": True,
            "verified": True,
            "confidence": "medium",
            "evidence": "TradeFinder frontend top_losers renders the score column bound to param_3 with label R.Fac; the supplied value is exposed and its exact formula remains unverified.",
        },
    },
    "high_powered_stocks": {
        "change_pct": {
            "source_field": "param_2",
            "label": "%",
            "kind": "percent",
            "unit": "%",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend generic scanner table renders param_2 in the '%' column and uses it as pct; verified as (param_0 - param_1) / param_1 * 100.",
        },
        "turnover_cr": {
            "source_field": "param_3",
            "label": "T.O.",
            "kind": "number",
            "unit": "₹ crore",
            "sortable": True,
            "verified": True,
            "confidence": "high",
            "evidence": "TradeFinder frontend high_powered_stocks displays T.O. bound to param_3, sorted descending; verified as cash-segment turnover in crore-scale (close to 5m cumulative close*volume/1e7 and fno_meta rupee-crore turnover).",
        },
    },
}

# Source table column order.  The API emits fields in this order so the UI
# mirrors the source frontend without hard-coding column labels.
CATEGORY_COLUMNS = {
    "breakout_beacon": ("direction", "symbol", "change_pct", "sgn_pct", "event_time"),
    "intraday_boost": ("symbol", "change_pct", "rfac"),
    "top_level_stocks": ("symbol", "change_pct", "diff"),
    "low_level_stocks": ("symbol", "change_pct", "diff"),
    "top_gainers": ("symbol", "change_pct", "rfac"),
    "top_losers": ("symbol", "change_pct", "rfac"),
    "high_powered_stocks": ("symbol", "change_pct", "turnover_cr"),
}

# Fields/values found in the source frontend but not exposed as extra columns:
# either they are raw inputs kept internally, or their formulas/signals cannot
# be independently verified from the supplied payload.
HIDDEN_FIELDS = [
    {
        "label": "Underlying price inputs (LTP / previous close / open)",
        "reason": "Kept internal/raw for formula cross-checks; the source tables do not expose these as displayed columns.",
        "categories": ["intraday_boost", "top_level_stocks", "low_level_stocks", "top_gainers", "top_losers", "high_powered_stocks"],
    },
    {
        "label": "Exact formulas for source-reported score values",
        "reason": "Breakout SGN % magnitude, Top Level Diff and generic R.Fac are shown only as source-supplied numeric values; their exact formulas/units are not independently verified.",
        "categories": ["breakout_beacon", "top_level_stocks", "intraday_boost", "top_gainers", "top_losers"],
    },
    {
        "label": "Intraday Boost Bullish/Bearish SGN signal overlay",
        "reason": "The source's separate signal filter depends on a different authenticated feed that is not fetched; no signal or score is invented.",
        "categories": ["intraday_boost"],
    },
]

DEFAULT_SORTS = {
    "breakout_beacon": ("sgn_pct", "desc"),
    "intraday_boost": ("rfac", "desc"),
    "top_level_stocks": ("diff", "asc"),
    "low_level_stocks": ("diff", "asc"),
    "top_gainers": ("change_pct", "desc"),
    "top_losers": ("change_pct", "asc"),
    "high_powered_stocks": ("turnover_cr", "desc"),
}

SCOPES = ("all", "fno")
SCOPE_LABELS = {"all": "All source stocks", "fno": "F&O stocks only"}

# ---------------------------------------------------------------------------
# Runtime settings (environment overrides; fixture/demo is the default)
# ---------------------------------------------------------------------------

def _parse_env_file(path=None):
    """Parse KEY=VALUE pairs from the local gitignored .env file."""
    p = Path(path) if path else ENV_FILE
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        out[key] = value
    return out


def _env_value(name, default=None):
    """Return a real environment variable first, then local .env value."""
    if name in os.environ:
        return os.environ[name]
    return _parse_env_file().get(name, default)


def cache_path_for_mode(mode):
    """Keep fixture/demo and live caches separate so one cannot mask the other."""
    return LIVE_CACHE_PATH if (mode or "").strip().lower() == "live" else CACHE_PATH


def env_source_mode():
    mode = str(_env_value("MARKET_PULSE_SOURCE", "fixture") or "fixture").strip().lower()
    return mode if mode in ("fixture", "live") else "fixture"


def env_token():
    return str(_env_value("MARKET_PULSE_API_TOKEN", "") or "").strip()


def env_api_url():
    return str(_env_value("MARKET_PULSE_API_URL", SOURCE_ENDPOINT) or SOURCE_ENDPOINT).strip() or SOURCE_ENDPOINT


def env_float(name, default):
    try:
        v = float(_env_value(name, default))
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def poll_interval_seconds():
    return env_float("MARKET_PULSE_POLL_SECONDS", 60.0)


def stale_after_seconds():
    return env_float("MARKET_PULSE_STALE_SECONDS", 300.0)


def field_definitions(category):
    """Public verified column definitions in source table order (no param_* names)."""
    symbol_def = {
        "key": "symbol",
        "label": "Symbol",
        "kind": "symbol",
        "unit": None,
        "sortable": True,
        "verified": True,
    }
    fields = []
    for key in CATEGORY_COLUMNS[category]:
        if key == "symbol":
            fields.append(dict(symbol_def))
            continue
        spec = FIELD_MAPPINGS[category][key]
        fields.append({
            "key": key,
            "label": spec["label"],
            "kind": spec["kind"],
            "unit": spec.get("unit"),
            "sortable": bool(spec.get("sortable")),
            "verified": bool(spec.get("verified")),
        })
    return fields


def meta_categories():
    out = []
    for cat in CATEGORIES:
        default_key, default_dir = DEFAULT_SORTS[cat]
        out.append({
            "id": cat,
            "label": CATEGORY_LABELS[cat],
            "note": CATEGORY_NOTES[cat],
            "fields": field_definitions(cat),
            "default_sort": {"key": default_key, "direction": default_dir},
        })
    return out


def verified_fields_meta():
    return {
        cat: [
            {
                "key": spec_key,
                "label": spec["label"],
                "kind": spec["kind"],
                "unit": spec.get("unit"),
                "sortable": bool(spec.get("sortable")),
                "confidence": spec.get("confidence", "high"),
            }
            for spec_key, spec in FIELD_MAPPINGS[cat].items()
        ]
        for cat in CATEGORIES
    }


def load_fno_universe():
    """Reuse the existing 218-symbol F&O universe used by the volatility layer."""
    try:
        from volatility.data_quality import universe as existing_universe
        syms = existing_universe()
        if syms:
            return sorted(str(s).strip().upper() for s in syms if str(s).strip())
    except Exception:
        pass
    try:
        data = json.loads(FNO_META_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return sorted(str(k).strip().upper() for k in data if str(k).strip())
    except Exception:
        pass
    return []


def schema_version():
    return SCHEMA_VERSION
