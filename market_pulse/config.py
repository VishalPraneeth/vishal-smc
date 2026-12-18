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
LOCAL_CACHE_PATH = DATA_DIR / "market_pulse" / "local_cache.json"
LOCAL_INTRADAY_SYNC_PATH = DATA_DIR / "market_pulse" / "intraday_sync.pkl"
REFERENCE_CACHE_PATH = DATA_DIR / "market_pulse" / "reference_cache.json"
# Backwards-compatible name for the manual TradeFinder reference cache.
LIVE_CACHE_PATH = REFERENCE_CACHE_PATH
FNO_META_PATH = DATA_DIR / "fno_meta.json"
ENV_FILE = PROJECT_DIR / ".env"
BARS_DIR = DATA_DIR / "bars"

MODES = ("local", "fixture", "reference")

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
    "breakout_beacon": "Columns match the source layout: SGN, Symbol, %, SGN %, Time. Local mode is a non-live proxy: % = round((LTP - prev close)/prev close*100, 2); BULL/BEAR is the first break of the first 3 positive-volume 5m bars' range; SGN % is the favorable excursion from event-bar open to the session extreme (BULL future high, BEAR future low); Time is the event 5m bar timestamp. The source event rule is not fully verified.",
    "intraday_boost": "Columns: Symbol, %, R.Fac. Local mode is a non-live proxy: % = round((LTP - prev close)/prev close*100, 2); R.Fac = day range divided by mean absolute daily close change over up to 40 prior sessions (source formula/units are not verified). Rows are local symbols with proxy R.Fac > 1.0.",
    "top_level_stocks": "Columns: Symbol, %, Diff. Local mode is a non-live proxy: % = round((LTP - prev close)/prev close*100, 2); Diff = round((day high - LTP)/day high*100, 2), the 25 nearest local highs. Source values are also tiny two-decimal differences.",
    "low_level_stocks": "Columns: Symbol, %, Diff. Local mode is a non-live proxy: % = round((LTP - prev close)/prev close*100, 2); Diff = unrounded (LTP - day low)/day low*100, the 25 nearest local lows (displayed at 2 decimals by the UI). Formula verified against observed source rows.",
    "top_gainers": "Columns: Symbol, %, R.Fac. Local mode is a non-live proxy: % = round((LTP - prev close)/prev close*100, 2); R.Fac = day range divided by mean absolute daily close change over up to 40 prior sessions (source formula/units not verified). Top 25 local symbols by % descending.",
    "top_losers": "Columns: Symbol, %, R.Fac. Local mode is a non-live proxy: % = round((LTP - prev close)/prev close*100, 2); R.Fac = day range divided by mean absolute daily close change over up to 40 prior sessions (source formula/units not verified). Top 25 local symbols by % ascending.",
    "high_powered_stocks": "Columns: Symbol, %, T.O. Local mode is a non-live proxy: % = round((LTP - prev close)/prev close*100, 2); T.O. = round(sum(5m close * volume)/1e7, 2) in rupees crore, the 50 highest local turnover rows. Local volume feeds differ from the source, so T.O. is approximate.",
}

SOURCE_NAME = "TradeFinder Market Pulse"
SOURCE_PAGE = "https://tradefinder.in/marketPulse"
SOURCE_ENDPOINT = "https://tradefinder.in/api_be/data/market_pulse"

LOCAL_SOURCE_NAME = "Market Pulse local engine (5m synced local bars)"
LOCAL_DATA_LABEL = "LOCAL COMPUTED — NON-LIVE (today's local 5m bars)"
LOCAL_DATA_NOTE = "Calculated by Market Pulse's local engine from Yahoo-derived local 5m/1d bar files, with current-session 5m bars synced on refresh. Scanner columns are documented local proxies, not TradeFinder vendor values; no trade signals or recommendations."
LOCAL_TIMESTAMP_NOTE = "Local snapshot timestamp is the latest included completed positive-volume 5m bar timestamp (bar start); it is not a TradeFinder source timestamp."
REFERENCE_LABEL = "TRADEFINDER REFERENCE — MANUAL ONLY"
REFERENCE_NOTE = "Manual reference/calibration fetch from TradeFinder using the user's own token; never used by the default runtime and not refreshed automatically."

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
        "reason": "Kept internal/raw for formula cross-checks; the scanner tables do not expose these as displayed columns, in either source-reference or local-proxy mode.",
        "categories": ["intraday_boost", "top_level_stocks", "low_level_stocks", "top_gainers", "top_losers", "high_powered_stocks"],
    },
    {
        "label": "Exact source formulas for score values",
        "reason": "Exact source R.Fac, Top Level Diff, breakout event detection and SGN % magnitude are not fully verified. Local mode uses the documented proxy formulas in each panel and never claims they are source-identical.",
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


def normalize_mode(value, default="local"):
    """Map mode names to the three supported runtime modes.

    ``local`` is the product default (local 5m/1d bar computation).
    ``fixture`` is the clearly labelled synthetic/observed demo mode.
    ``reference`` is the explicit manual-only TradeFinder reference mode;
    legacy ``live``/``tradefinder``/``demo`` spellings are mapped for safety.
    """
    mode = str(value or "").strip().lower()
    aliases = {
        "local": "local",
        "fixture": "fixture",
        "demo": "fixture",
        "observed": "fixture",
        "reference": "reference",
        "live": "reference",
        "tradefinder": "reference",
    }
    return aliases.get(mode, default)


def cache_path_for_mode(mode):
    """Keep local, fixture/demo and manual-reference caches separate."""
    mode = normalize_mode(mode)
    if mode == "local":
        return LOCAL_CACHE_PATH
    if mode == "reference":
        return REFERENCE_CACHE_PATH
    return CACHE_PATH


def env_source_mode():
    mode = normalize_mode(_env_value("MARKET_PULSE_SOURCE", "local"))
    return mode if mode in MODES else "local"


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
