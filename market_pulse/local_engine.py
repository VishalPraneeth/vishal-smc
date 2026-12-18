"""Local Market Pulse computation from local 5m/1d bar files and synced session bars.

This module is the primary Market Pulse engine.  It reads the project's own
cached 5m/1d bar pickles (and, on the live refresh path, current-session 5m
bars synced by :mod:`market_pulse.bar_sync`) and computes the seven scanner
tables in the same raw record shape as the TradeFinder reference source, so
the existing normalizer, schemas, sorting and UI contracts remain unchanged.

All values are documented local proxies, not TradeFinder vendor values:

* ``%`` = round((LTP - previous official close) / previous official close * 100, 2)
* Intraday cleaning: use only positive-volume 5m bars on the chosen session;
  the source feed's 09:15 5m bar has zero volume and anomalous OHLC.
* Low Level ``Diff`` = (LTP - day low) / day low * 100 (unrounded)
* Top Level ``Diff`` = round((day high - LTP) / day high * 100, 2)
* High Powered ``T.O.`` = round(sum(5m close * volume) / 1e7, 2) (rupees crore)
* R.Fac proxy = round(day range / mean absolute daily close change over up to
  40 prior sessions, 2).  The source R.Fac formula is not independently
  verified; ordering correlation against the observed snapshot is strong but
  values are not source-identical.
* Breakout Beacon = first opening-range break of the first 3 positive-volume
  5m bars, at most one BULL and one BEAR per symbol.  SGN % is the maximum
  favorable excursion from the event bar open to the remaining session
  extreme (BULL future high, BEAR future low), rounded to 2 decimals.

No network access is performed here.  Raw records keep the reference
``param_0..param_3`` slots internally; the public API never exposes those names.
"""
from __future__ import annotations

from datetime import date, datetime, time
import json
import math
from pathlib import Path
import threading
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import config as CFG

IST = ZoneInfo("Asia/Kolkata")
OHLCV = ("open", "high", "low", "close", "volume")
_DAILY_CACHE = {}
_DAILY_CACHE_LOCK = threading.Lock()

EXCLUDED_SYMBOLS = frozenset({"NIFTY"})
RFAC_LOOKBACK_SESSIONS = 40
BREAKOUT_OPENING_BARS = 3
TOP_GAINERS_LIMIT = 25
TOP_LOSERS_LIMIT = 25
TOP_LEVEL_LIMIT = 25
LOW_LEVEL_LIMIT = 25
HIGH_POWERED_LIMIT = 50
INTRADAY_BOOST_MIN_RFAC = 1.0


class LocalDataError(RuntimeError):
    """Raised when usable local bar data cannot be loaded."""


def _warning(code, message, symbol=None):
    return {"code": code, "message": message, "category": None, "symbol": symbol}


def _empty_bars():
    return pd.DataFrame(columns=list(OHLCV))


def _ist_index(idx):
    idx = pd.to_datetime(idx)
    if getattr(idx, "tz", None) is None:
        return idx.tz_localize(IST)
    return idx.tz_convert(IST)


def normalize_intraday(df):
    """Normalize 5m bars to IST-aware, sorted, deduplicated OHLCV."""
    if df is None or len(df) == 0:
        return None
    if any(c not in df.columns for c in OHLCV):
        return None
    d = df.copy()
    d.index = _ist_index(d.index)
    for c in OHLCV:
        d[c] = pd.to_numeric(d[c], errors="coerce").astype(float)
    d = d[~d.index.duplicated(keep="first")].sort_index()
    d = d[d.index.notna()]
    return d[list(OHLCV)]


def normalize_daily(df):
    """Normalize daily bars to unique, sorted IST trading dates."""
    if df is None or len(df) == 0:
        return None
    if any(c not in df.columns for c in OHLCV):
        return None
    d = df.copy()
    idx = _ist_index(d.index)
    d.index = idx
    for c in OHLCV:
        d[c] = pd.to_numeric(d[c], errors="coerce").to_numpy(dtype=float)
    local_idx = idx.tz_localize(None) if getattr(idx, "tz", None) is not None else idx
    dates = local_idx.normalize()
    dates_arr = dates.to_numpy()
    badvol = (d["volume"].to_numpy(dtype=float) <= 0).astype(np.int8)
    # Prefer a row with volume on duplicate dates, then the earliest stamp.
    order = np.lexsort((local_idx.asi8, badvol, dates.asi8))
    ordered_dates = dates_arr[order]
    keep = np.ones(len(order), dtype=bool)
    if len(order) > 1:
        keep[1:] = ordered_dates[1:] != ordered_dates[:-1]
    pos = order[keep]
    out = d.iloc[pos][list(OHLCV)].copy()
    out.index = pd.DatetimeIndex(dates_arr[pos], name="date")
    return out


def _valid_ohlc_mask(df, require_positive_volume=False):
    if df is None or len(df) == 0:
        return np.zeros(0, dtype=bool)
    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    v = df["volume"].to_numpy(dtype=float)
    finite = np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c) & np.isfinite(v)
    valid = (
        finite
        & (o > 0) & (h > 0) & (l > 0) & (c > 0)
        & (h >= l) & (h >= np.maximum(o, c)) & (l <= np.minimum(o, c))
        & (v > 0 if require_positive_volume else v >= 0)
    )
    return valid


def select_session_bars(intraday, as_of_date, cutoff=None):
    """Return cleaned positive-volume session bars for ``as_of_date``."""
    if intraday is None or len(intraday) == 0:
        return _empty_bars()
    idx = intraday.index
    try:
        session_ok = np.asarray(idx.date == as_of_date, dtype=bool)
    except Exception:
        session_ok = np.array([ts.date() == as_of_date for ts in idx], dtype=bool)
    mask = session_ok
    if cutoff is not None:
        cutoff_ts = pd.Timestamp(cutoff)
        if cutoff_ts.tzinfo is None:
            cutoff_ts = cutoff_ts.tz_localize(IST)
        else:
            cutoff_ts = cutoff_ts.tz_convert(IST)
        mask = mask & np.asarray(idx <= cutoff_ts, dtype=bool)
    day = intraday.loc[mask]
    if day is None or len(day) == 0:
        return _empty_bars()
    valid = _valid_ohlc_mask(day, require_positive_volume=True)
    day = day.loc[valid].sort_index()
    return day if len(day) else _empty_bars()


def previous_daily_bars(daily, as_of_date):
    """Return valid completed daily bars strictly before ``as_of_date``."""
    if daily is None or len(daily) == 0:
        return _empty_bars()
    cutoff = pd.Timestamp(as_of_date)
    prior = daily.loc[daily.index < cutoff]
    if len(prior) == 0:
        return _empty_bars()
    valid = _valid_ohlc_mask(prior, require_positive_volume=False)
    prior = prior.loc[valid]
    if len(prior) == 0:
        return _empty_bars()
    # Drop synthetic holiday rows: flat, zero-volume sessions.
    flat_zero = (prior["volume"] <= 0) & (prior["high"] == prior["low"])
    prior = prior.loc[~flat_zero]
    return prior if len(prior) else _empty_bars()


def compute_rfac_proxy(day_high, day_low, daily_closes, lookback=RFAC_LOOKBACK_SESSIONS):
    """Day range divided by mean absolute daily close change (up to lookback)."""
    closes = np.asarray(daily_closes, dtype=float)
    closes = closes[np.isfinite(closes) & (closes > 0)]
    if len(closes) < 2:
        return None
    window = closes[-(int(lookback) + 1):]
    changes = np.diff(window)
    if len(changes) == 0:
        return None
    denom = float(np.mean(np.abs(changes)))
    if not math.isfinite(denom) or denom <= 0:
        return None
    value = (float(day_high) - float(day_low)) / denom
    return round(value, 2) if math.isfinite(value) else None


def compute_symbol_metrics(symbol, day_bars, prior_daily):
    """Compute local scanner metrics for one cleaned symbol session."""
    if day_bars is None or len(day_bars) == 0:
        return None
    if prior_daily is None or len(prior_daily) == 0:
        return None
    try:
        ltp = float(day_bars["close"].iloc[-1])
        day_high = float(day_bars["high"].max())
        day_low = float(day_bars["low"].min())
        day_open = float(day_bars["open"].iloc[0])
        prev_close = float(prior_daily["close"].iloc[-1])
        closes = prior_daily["close"].to_numpy(dtype=float)
        volume = day_bars["volume"].to_numpy(dtype=float)
        close_arr = day_bars["close"].to_numpy(dtype=float)
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    values = (ltp, day_high, day_low, day_open, prev_close)
    if not all(math.isfinite(v) and v > 0 for v in values):
        return None
    change_pct = round((ltp - prev_close) / prev_close * 100.0, 2)
    low_diff = (ltp - day_low) / day_low * 100.0
    top_diff = round((day_high - ltp) / day_high * 100.0, 2)
    turnover_cr = round(float(np.sum(close_arr * volume)) / 1e7, 2)
    rfac = compute_rfac_proxy(day_high, day_low, closes)
    return {
        "symbol": symbol,
        "ltp": ltp,
        "prev_close": prev_close,
        "change_pct": change_pct,
        "day_open": day_open,
        "day_high": day_high,
        "day_low": day_low,
        "low_diff": low_diff,
        "top_diff": top_diff,
        "turnover_cr": turnover_cr,
        "rfac": rfac,
    }


def detect_breakouts(day_bars, change_pct, opening_bars=BREAKOUT_OPENING_BARS):
    """Opening-range proxy: first break of first N positive-volume bars.

    At most one BULL and one BEAR event per symbol.  SGN % is measured from
    the event bar open to the remaining session extreme.
    """
    if day_bars is None or len(day_bars) <= int(opening_bars):
        return []
    bars = day_bars.sort_index()
    n = int(opening_bars)
    highs = bars["high"].to_numpy(dtype=float)
    lows = bars["low"].to_numpy(dtype=float)
    opens = bars["open"].to_numpy(dtype=float)
    index = bars.index
    or_high = float(np.nanmax(highs[:n]))
    or_low = float(np.nanmin(lows[:n]))
    if not (math.isfinite(or_high) and math.isfinite(or_low)):
        return []
    rows = []
    bull_done = False
    bear_done = False
    for i in range(n, len(bars)):
        event_open = float(opens[i])
        if not math.isfinite(event_open) or event_open <= 0:
            continue
        event_time = pd.Timestamp(index[i]).strftime("%H:%M")
        if not bull_done and float(highs[i]) > or_high:
            future_high = float(np.nanmax(highs[i:]))
            sgn_pct = round((future_high / event_open - 1.0) * 100.0, 2)
            rows.append({
                "Symbol": None,  # filled by scanner_rows/caller
                "param_0": change_pct,
                "param_1": sgn_pct,
                "param_2": "BULL",
                "param_3": event_time,
            })
            bull_done = True
        if not bear_done and float(lows[i]) < or_low:
            future_low = float(np.nanmin(lows[i:]))
            sgn_pct = round((future_low / event_open - 1.0) * 100.0, 2)
            rows.append({
                "Symbol": None,
                "param_0": change_pct,
                "param_1": sgn_pct,
                "param_2": "BEAR",
                "param_3": event_time,
            })
            bear_done = True
        if bull_done and bear_done:
            break
    return rows


def _select_top(metrics, field, limit, descending):
    pool = [
        m for m in metrics
        if m.get(field) is not None and isinstance(m.get(field), (int, float))
        and math.isfinite(float(m[field]))
    ]
    if descending:
        pool.sort(key=lambda m: (-float(m[field]), m["symbol"]))
    else:
        pool.sort(key=lambda m: (float(m[field]), m["symbol"]))
    return pool[:int(limit)]


def _generic_row(metric, field):
    return {
        "Symbol": metric["symbol"],
        "param_0": metric["ltp"],
        "param_1": metric["prev_close"],
        "param_2": metric["change_pct"],
        "param_3": metric[field],
    }


def scanner_rows(metrics, breakout_rows=None):
    """Select the seven scanner inputs from computed local metrics."""
    metrics = list(metrics or [])
    gainers = _select_top(metrics, "change_pct", TOP_GAINERS_LIMIT, True)
    losers = _select_top(metrics, "change_pct", TOP_LOSERS_LIMIT, False)
    top_level = _select_top(metrics, "top_diff", TOP_LEVEL_LIMIT, False)
    low_level = _select_top(metrics, "low_diff", LOW_LEVEL_LIMIT, False)
    high_powered = _select_top(metrics, "turnover_cr", HIGH_POWERED_LIMIT, True)
    boost = [
        m for m in metrics
        if m.get("rfac") is not None and math.isfinite(float(m["rfac"]))
        and float(m["rfac"]) > INTRADAY_BOOST_MIN_RFAC
    ]
    boost.sort(key=lambda m: (-float(m["rfac"]), m["symbol"]))

    breakout = []
    for row in breakout_rows or []:
        out = dict(row)
        breakout.append(out)

    return {
        "breakout_beacon": breakout,
        "intraday_boost": [_generic_row(m, "rfac") for m in boost],
        "top_level_stocks": [_generic_row(m, "top_diff") for m in top_level],
        "low_level_stocks": [_generic_row(m, "low_diff") for m in low_level],
        "top_gainers": [_generic_row(m, "rfac") for m in gainers],
        "top_losers": [_generic_row(m, "rfac") for m in losers],
        "high_powered_stocks": [_generic_row(m, "turnover_cr") for m in high_powered],
    }


def _discover_symbols(data_dir):
    bars_5m = Path(data_dir) / "bars" / "5m"
    if not bars_5m.exists():
        return []
    return sorted(
        p.stem.strip().upper()
        for p in bars_5m.glob("*.pkl")
        if p.stem.strip() and p.stem.strip().upper() not in EXCLUDED_SYMBOLS
    )


def discover_symbols(data_dir=None):
    """Public helper: stock symbols available in the local 5m bar store."""
    return _discover_symbols(Path(data_dir or CFG.DATA_DIR))


def _read_pickle(path):
    try:
        return pd.read_pickle(path)
    except Exception:
        return None


def _load_daily_cached(path):
    """Read/normalize a daily pickle, reusing it while its mtime is unchanged."""
    p = str(path)
    try:
        mtime = Path(path).stat().st_mtime_ns
    except OSError:
        return normalize_daily(_read_pickle(path))
    key = (p, mtime)
    with _DAILY_CACHE_LOCK:
        hit = _DAILY_CACHE.get(key)
    if hit is not None:
        return hit
    value = normalize_daily(_read_pickle(path))
    with _DAILY_CACHE_LOCK:
        if len(_DAILY_CACHE) > 2000:
            _DAILY_CACHE.clear()
        _DAILY_CACHE[key] = value
    return value


def _latest_session_date(data_dir, symbols):
    bars_5m = Path(data_dir) / "bars" / "5m"
    latest = None
    for sym in symbols:
        df = _read_pickle(bars_5m / f"{sym}.pkl")
        if df is None or len(df) == 0:
            continue
        try:
            idx = _ist_index(df.index)
            d = idx.max().date()
        except Exception:
            continue
        if latest is None or d > latest:
            latest = d
    return latest


def _resolve_as_of(as_of, data_dir, symbols):
    if as_of is None:
        latest = _latest_session_date(data_dir, symbols)
        if latest is None:
            raise LocalDataError("no local 5m bar files are available")
        return latest, None
    if isinstance(as_of, pd.Timestamp):
        as_of = as_of.to_pydatetime()
    if isinstance(as_of, datetime):
        dt = as_of.replace(tzinfo=IST) if as_of.tzinfo is None else as_of.astimezone(IST)
        if dt.time() == time(0, 0):
            return dt.date(), None
        return dt.date(), dt
    if isinstance(as_of, date):
        return as_of, None
    s = str(as_of).strip()
    if not s:
        latest = _latest_session_date(data_dir, symbols)
        if latest is None:
            raise LocalDataError("no local 5m bar files are available")
        return latest, None
    try:
        return date.fromisoformat(s), None
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as e:
        raise LocalDataError(f"invalid as_of date/time: {as_of!r}") from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    else:
        dt = dt.astimezone(IST)
    return dt.date(), dt


def build_local_payload(as_of=None, data_dir=None, symbols=None, *, session_bars=None,
                        sync_summary=None, extra_warnings=None):
    """Build raw TradeFinder-shaped scanner rows from local bar caches.

    ``session_bars`` optionally supplies already-synced current-session 5m
    frames (symbol -> DataFrame) so the hot refresh path avoids re-reading the
    large historical 5m pickles.  Unavailable symbols fall back to the on-disk
    5m pickles as before.
    """
    data_dir = Path(data_dir or CFG.DATA_DIR)
    if symbols is None:
        universe = _discover_symbols(data_dir)
    else:
        universe = sorted({
            str(s).strip().upper() for s in symbols
            if str(s).strip() and str(s).strip().upper() not in EXCLUDED_SYMBOLS
        })
    if not universe:
        raise LocalDataError(f"no local 5m stock bar files found under {data_dir}")

    synced = session_bars if isinstance(session_bars, dict) else {}
    as_of_date, cutoff = _resolve_as_of(as_of, data_dir, universe)
    warnings = []
    for item in extra_warnings or []:
        if isinstance(item, dict):
            warnings.append({
                "code": str(item.get("code") or "local_warning"),
                "message": str(item.get("message") or ""),
                "category": item.get("category"),
                "symbol": item.get("symbol"),
            })
    metrics = []
    breakout_rows = []
    last_bar_ts = None
    synced_used = 0
    bars_5m = data_dir / "bars" / "5m"
    bars_1d = data_dir / "bars" / "1d"

    for sym in universe:
        session = None
        if sym in synced:
            session = select_session_bars(normalize_intraday(synced[sym]), as_of_date, cutoff=cutoff)
            if len(session):
                synced_used += 1
            else:
                warnings.append(_warning(
                    "local_missing_session_bars",
                    f"{sym} skipped: no valid positive-volume 5m bars on {as_of_date.isoformat()}",
                    sym,
                ))
                continue
        path_5m = bars_5m / f"{sym}.pkl"
        if session is None:
            if not path_5m.exists():
                warnings.append(_warning(
                    "local_missing_5m_file",
                    f"{sym} skipped: local 5m bar file is missing",
                    sym,
                ))
                continue
            intraday = normalize_intraday(_read_pickle(path_5m))
            session = select_session_bars(intraday, as_of_date, cutoff=cutoff)
            if len(session) == 0:
                warnings.append(_warning(
                    "local_missing_session_bars",
                    f"{sym} skipped: no valid positive-volume 5m bars on {as_of_date.isoformat()}",
                    sym,
                ))
                continue
        path_1d = bars_1d / f"{sym}.pkl"
        if not path_1d.exists():
            warnings.append(_warning(
                "local_missing_daily_file",
                f"{sym} skipped: local 1d bar file is missing",
                sym,
            ))
            continue
        daily = _load_daily_cached(path_1d)
        prior = previous_daily_bars(daily, as_of_date)
        if len(prior) < 2:
            warnings.append(_warning(
                "local_missing_daily_history",
                f"{sym} skipped: insufficient valid daily history before {as_of_date.isoformat()}",
                sym,
            ))
            continue
        m = compute_symbol_metrics(sym, session, prior)
        if m is None or m.get("rfac") is None:
            warnings.append(_warning(
                "local_invalid_metrics",
                f"{sym} skipped: local metrics could not be computed from valid bars",
                sym,
            ))
            continue
        metrics.append(m)
        for row in detect_breakouts(session, m["change_pct"]):
            row["Symbol"] = sym
            breakout_rows.append(row)
        ts = session.index.max()
        if last_bar_ts is None or ts > last_bar_ts:
            last_bar_ts = ts

    if not metrics:
        raise LocalDataError(
            f"no usable local stock bars on {as_of_date.isoformat()} under {data_dir}"
        )

    categories = scanner_rows(metrics, breakout_rows)
    timestamp = (
        pd.Timestamp(last_bar_ts).tz_convert(IST).isoformat(timespec="seconds")
        if last_bar_ts is not None else None
    )
    sync_meta = None
    if isinstance(sync_summary, dict):
        sync_meta = {k: v for k, v in sync_summary.items() if k != "bars"}
    categories["_local_meta"] = {
        "label": CFG.LOCAL_DATA_LABEL,
        "note": CFG.LOCAL_DATA_NOTE,
        "source_timestamp": timestamp,
        "source_timestamp_note": CFG.LOCAL_TIMESTAMP_NOTE,
        "as_of": as_of_date.isoformat(),
        "snapshot_bar_timestamp": timestamp,
        "bar_source": "5m_sync" if synced else "cached_files",
        "synced_symbols": synced_used,
        "synced_at": (sync_meta or {}).get("synced_at"),
        "sync": sync_meta,
        "symbols_considered": len(universe),
        "symbols_included": len(metrics),
        "symbols_skipped": len(universe) - len(metrics),
        "formula_notes": {
            "change_pct": "round((LTP - previous official close) / previous official close * 100, 2)",
            "low_diff": "(LTP - session day low) / session day low * 100 (unrounded)",
            "top_diff": "round((session day high - LTP) / session day high * 100, 2)",
            "turnover_cr": "round(sum(5m close * volume) / 1e7, 2)",
            "rfac_proxy": "round((day high - day low) / mean absolute daily close change over up to 40 prior sessions, 2)",
            "breakout": "first break of the first 3 positive-volume 5m bars' range; SGN % from event-bar open to remaining session extreme",
        },
        "warnings": warnings,
    }
    return categories


# ---------------------------------------------------------------------------
# Optional offline calibration helper (never used by the runtime service)
# ---------------------------------------------------------------------------

def _summary_stats(values):
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if not vals:
        return {"n": 0, "mae": None, "median_abs_error": None, "max_abs_error": None}
    arr = np.asarray(vals, dtype=float)
    abs_arr = np.abs(arr)
    return {
        "n": len(vals),
        "mae": round(float(np.mean(abs_arr)), 6),
        "median_abs_error": round(float(np.median(abs_arr)), 6),
        "max_abs_error": round(float(np.max(abs_arr)), 6),
    }


def _symbol_value_map(rows, symbol_key="Symbol", value_key="param_3"):
    out = {}
    for row in rows or []:
        sym = row.get(symbol_key)
        if sym and sym not in out:
            out[sym] = row.get(value_key)
    return out


def calibration_report(local_payload=None, observed_payload=None, *,
                       observed_path=None, data_dir=None, as_of=None):
    """Compare a local payload with the static observed TradeFinder snapshot.

    This is an offline accuracy check over the observed fixture; it does not
    fetch TradeFinder and its output is calibration/reference data only.
    """
    if local_payload is None:
        local_payload = build_local_payload(as_of=as_of, data_dir=data_dir)
    if observed_payload is None:
        path = Path(observed_path or CFG.OBSERVED_FIXTURE_PATH)
        observed_payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(observed_payload, dict) and isinstance(observed_payload.get("data"), dict):
        obs = observed_payload["data"]
    else:
        obs = observed_payload or {}

    local_meta = local_payload.get("_local_meta") or {}
    report = {
        "as_of": local_meta.get("as_of"),
        "label": "OFFLINE CALIBRATION ONLY — local proxy vs static observed fixture (non-live)",
        "local_symbols": local_meta.get("symbols_included"),
        "categories": {},
        "metrics": {},
    }
    for cat in CFG.CATEGORIES:
        local_rows = local_payload.get(cat) or []
        obs_rows = obs.get(cat) or []
        local_syms = {r.get("Symbol") for r in local_rows if r.get("Symbol")}
        obs_syms = {r.get("Symbol") for r in obs_rows if r.get("Symbol")}
        report["categories"][cat] = {
            "local_rows": len(local_rows),
            "observed_rows": len(obs_rows),
            "local_unique_symbols": len(local_syms),
            "observed_unique_symbols": len(obs_syms),
            "symbol_overlap": len(local_syms & obs_syms),
            "local_only_symbols": len(local_syms - obs_syms),
            "observed_only_symbols": len(obs_syms - local_syms),
        }

    # Generic change % and score comparisons on overlapping symbols.
    for cat in ("intraday_boost", "top_level_stocks", "low_level_stocks",
                "top_gainers", "top_losers", "high_powered_stocks"):
        lmap = _symbol_value_map(local_payload.get(cat) or [], value_key="param_2")
        omap = _symbol_value_map(obs.get(cat) or [], value_key="param_2")
        common = sorted(set(lmap) & set(omap))
        chg_errors = [float(lmap[s]) - float(omap[s]) for s in common
                      if isinstance(lmap.get(s), (int, float)) and isinstance(omap.get(s), (int, float))]
        report["metrics"][cat] = {"change_pct_error": _summary_stats(chg_errors)}
        if cat == "high_powered_stocks":
            lto = _symbol_value_map(local_payload.get(cat) or [], value_key="param_3")
            oto = _symbol_value_map(obs.get(cat) or [], value_key="param_3")
            to_common = sorted(set(lto) & set(oto))
            to_err = [float(lto[s]) - float(oto[s]) for s in to_common
                      if isinstance(lto.get(s), (int, float)) and isinstance(oto.get(s), (int, float))]
            ratios = [float(lto[s]) / float(oto[s]) for s in to_common
                      if isinstance(lto.get(s), (int, float)) and isinstance(oto.get(s), (int, float)) and float(oto[s]) != 0]
            report["metrics"][cat]["turnover_error"] = _summary_stats(to_err)
            report["metrics"][cat]["turnover_median_ratio"] = round(float(np.median(ratios)), 4) if ratios else None
        elif cat in ("top_level_stocks", "low_level_stocks"):
            ldiff = _symbol_value_map(local_payload.get(cat) or [], value_key="param_3")
            odiff = _symbol_value_map(obs.get(cat) or [], value_key="param_3")
            diff_common = sorted(set(ldiff) & set(odiff))
            diff_err = [float(ldiff[s]) - float(odiff[s]) for s in diff_common
                        if isinstance(ldiff.get(s), (int, float)) and isinstance(odiff.get(s), (int, float))]
            report["metrics"][cat]["diff_error"] = _summary_stats(diff_err)
        elif cat in ("intraday_boost", "top_gainers", "top_losers"):
            lrf = _symbol_value_map(local_payload.get(cat) or [], value_key="param_3")
            orf = _symbol_value_map(obs.get(cat) or [], value_key="param_3")
            rf_common = sorted(set(lrf) & set(orf))
            rf_err = [float(lrf[s]) - float(orf[s]) for s in rf_common
                      if isinstance(lrf.get(s), (int, float)) and isinstance(orf.get(s), (int, float))]
            report["metrics"][cat]["rfac_error"] = _summary_stats(rf_err)

    # Breakout event-by-direction comparison.
    def _breakout_map(rows):
        out = {}
        for row in rows or []:
            key = (row.get("Symbol"), row.get("param_2"))
            if key not in out:
                out[key] = row
        return out
    lb = _breakout_map(local_payload.get("breakout_beacon") or [])
    ob = _breakout_map(obs.get("breakout_beacon") or [])
    common_keys = sorted(set(lb) & set(ob), key=lambda k: (str(k[0]), str(k[1])))
    sgn_err = [float(lb[k]["param_1"]) - float(ob[k]["param_1"]) for k in common_keys
               if isinstance(lb[k].get("param_1"), (int, float)) and isinstance(ob[k].get("param_1"), (int, float))]
    exact_time = sum(1 for k in common_keys if lb[k].get("param_3") == ob[k].get("param_3"))
    def _minutes(v):
        try:
            h, m = str(v).split(":")
            return int(h) * 60 + int(m)
        except Exception:
            return None
    within10 = 0
    for k in common_keys:
        lt, ot = _minutes(lb[k].get("param_3")), _minutes(ob[k].get("param_3"))
        if lt is not None and ot is not None and abs(lt - ot) <= 10:
            within10 += 1
    report["metrics"]["breakout_beacon"] = {
        "matched_symbol_direction": len(common_keys),
        "sgn_pct_error": _summary_stats(sgn_err),
        "exact_event_time": exact_time,
        "event_time_within_10_minutes": within10,
    }

    # Cross-sectional R.Fac proxy correlation over observed symbols.
    rfac_pairs = []
    seen = set()
    for cat in ("intraday_boost", "top_gainers", "top_losers"):
        lmap = _symbol_value_map(local_payload.get(cat) or [], value_key="param_3")
        omap = _symbol_value_map(obs.get(cat) or [], value_key="param_3")
        for sym in set(lmap) & set(omap):
            if sym in seen:
                continue
            seen.add(sym)
            if isinstance(lmap.get(sym), (int, float)) and isinstance(omap.get(sym), (int, float)):
                rfac_pairs.append((float(lmap[sym]), float(omap[sym])))
    if len(rfac_pairs) >= 3:
        la = np.asarray([p[0] for p in rfac_pairs])
        oa = np.asarray([p[1] for p in rfac_pairs])
        corr = float(np.corrcoef(la, oa)[0, 1]) if np.std(la) > 0 and np.std(oa) > 0 else None
        ratios = oa / la
        report["metrics"]["rfac_proxy"] = {
            "n": len(rfac_pairs),
            "correlation": round(corr, 4) if corr is not None else None,
            "median_observed_over_local": round(float(np.median(ratios[np.isfinite(ratios)])), 4)
            if np.any(np.isfinite(ratios)) else None,
        }
    return report


def main():
    print(json.dumps(calibration_report(), indent=2))


if __name__ == "__main__":
    main()
