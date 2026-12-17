"""Validation helpers and primitive normalizers for Market Pulse data.

No network access and no silent zero-filling: missing or malformed numeric
values become ``None`` and are reported as data-quality warnings.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import config as CFG

IST = ZoneInfo("Asia/Kolkata")


class ResponseValidationError(ValueError):
    """Raised when a source payload cannot be treated as a Market Pulse response."""

    def __init__(self, message, errors=None, warnings=None):
        super().__init__(message)
        self.errors = list(errors or [])
        self.warnings = list(warnings or [])


def warning(code, message, category=None, symbol=None):
    return {"code": code, "message": message, "category": category, "symbol": symbol}


def normalize_symbol(value):
    """Normalize an NSE symbol: trim, uppercase, drop NSE:/ .NS decoration."""
    if value is None or isinstance(value, (dict, list, tuple, bool)):
        return ""
    s = str(value).strip().upper()
    if s.startswith("NSE:"):
        s = s[4:].strip()
    if s.endswith(".NS"):
        s = s[:-3].strip()
    s = re.sub(r"\s+", "", s)
    return s


def parse_number(value):
    """Return a finite float or None.  Never converts missing values to zero."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, str):
        s = value.strip().replace(",", "")
        if not s:
            return None
        # Reject percent signs and arbitrary text; JSON numerics arrive as
        # numbers, while numeric strings are accepted only when plain.
        try:
            v = float(s)
        except ValueError:
            return None
        return v if math.isfinite(v) else None
    return None


def parse_text(value):
    if value is None or isinstance(value, (dict, list, tuple, bool)):
        return None
    s = str(value).strip()
    return s or None


def parse_direction(value, allowed=("BULL", "BEAR")):
    if value is None or isinstance(value, (dict, list, tuple, bool)):
        return None
    s = str(value).strip().upper()
    return s if s in allowed else None


def parse_timestamp(value):
    """Parse an ISO-like timestamp into an aware datetime, else None."""
    if value is None or isinstance(value, (dict, list, tuple, bool)):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def iso_now(clock=None):
    dt = clock() if clock else datetime.now(IST)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST).isoformat(timespec="seconds")


def validate_payload(payload):
    """Validate the unwrapped category container.

    Returns ``(valid, errors, warnings, report)``.  A partial payload with at
    least one recognized category key is valid; malformed categories become
    empty with warnings so valid categories are not hidden.
    """
    errors = []
    warnings = []
    report = {}
    if not isinstance(payload, dict):
        errors.append("response payload is not an object")
        return False, errors, warnings, report

    recognized = [c for c in CFG.CATEGORIES if c in payload]
    if not recognized:
        errors.append("response schema has no recognized Market Pulse categories")
        return False, errors, warnings, report

    for cat in CFG.CATEGORIES:
        if cat not in payload:
            warnings.append(warning("missing_category", f"{CFG.CATEGORY_LABELS[cat]} array is missing; treated as empty", cat))
            report[cat] = {"present": False, "raw_count": 0, "valid_rows": 0, "duplicate_symbols": [], "invalid_records": 0}
            continue
        rows = payload.get(cat)
        if not isinstance(rows, list):
            warnings.append(warning("category_not_list", f"{CFG.CATEGORY_LABELS[cat]} is not an array; treated as empty", cat))
            report[cat] = {"present": True, "raw_count": 0, "valid_rows": 0, "duplicate_symbols": [], "invalid_records": 0}
            continue
        seen = set()
        dups = []
        invalid = 0
        valid_rows = 0
        for idx, row in enumerate(rows):
            if not isinstance(row, dict):
                invalid += 1
                warnings.append(warning("invalid_record", f"{cat} record {idx} is not an object; skipped", cat))
                continue
            sym = normalize_symbol(row.get("Symbol"))
            if not sym:
                invalid += 1
                warnings.append(warning("invalid_symbol", f"{cat} record {idx} has no usable Symbol; skipped", cat))
                continue
            valid_rows += 1
            if sym in seen and sym not in dups:
                dups.append(sym)
                warnings.append(warning("duplicate_symbol", f"{cat} contains duplicate symbol {sym}", cat, sym))
            seen.add(sym)
        report[cat] = {
            "present": True,
            "raw_count": len(rows),
            "valid_rows": valid_rows,
            "duplicate_symbols": dups,
            "invalid_records": invalid,
        }
    return True, errors, warnings, report


def validate_category_value(cat, field_key, spec, raw_value):
    """Validate and convert one mapped field; return (value, warnings)."""
    kind = spec["kind"]
    src = spec["source_field"]
    if raw_value is None:
        return None, []
    if kind in ("percent", "number"):
        val = parse_number(raw_value)
        if val is None:
            return None, [warning("invalid_numeric", f"{cat} field {field_key} is not a finite number; value hidden", cat)]
        return val, []
    if kind == "enum":
        val = parse_direction(raw_value, spec.get("allowed", ("BULL", "BEAR")))
        if val is None:
            return None, [warning("invalid_enum", f"{cat} field {field_key} has an unexpected value; value hidden", cat)]
        return val, []
    if kind in ("time_text", "text"):
        return parse_text(raw_value), []
    return raw_value, []
