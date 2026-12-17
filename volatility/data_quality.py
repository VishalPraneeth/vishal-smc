"""Data loading and quality controls for the volatility layer.

Read-only use of ``lab.bars.load``; no network calls.  Every cleaning decision
follows ``docs/volatility-methodology.md`` and is deterministic for a given
cache and configuration.
"""
from datetime import datetime, time
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .config import DEFAULT

IST = ZoneInfo("Asia/Kolkata")
DATA = Path(__file__).resolve().parent.parent / "data"
UNIVERSE_FILE = DATA / "fno_meta.json"
HOLIDAYS_FILE = DATA / "holidays.json"
VOL_DATA = DATA / "volatility"
ACTIONS_FILE = VOL_DATA / "corporate_actions.json"
SPECIAL_SESSIONS_FILE = VOL_DATA / "special_sessions.json"

OHLCV = ("open", "high", "low", "close", "volume")


def now_ist():
    return datetime.now(IST)


def universe():
    """Sorted 218-symbol F&O universe from the existing metadata file."""
    try:
        syms = json.loads(UNIVERSE_FILE.read_text(encoding="utf-8"))
        return sorted(str(k).upper() for k in syms.keys())
    except Exception:
        return []


def holidays():
    try:
        d = json.loads(HOLIDAYS_FILE.read_text(encoding="utf-8"))
        days = d.get("days") if isinstance(d, dict) else d
        return {str(x)[:10] for x in (days or [])}
    except Exception:
        return set()


def _bars_load(sym, tf):
    try:
        from lab import bars as B
        return B.load(sym, tf)
    except Exception:
        p = DATA / "bars" / tf / f"{sym}.pkl"
        return pd.read_pickle(p) if p.exists() else None


def load_raw_daily(sym):
    return _bars_load(str(sym).upper(), "1d")


def load_raw_intraday(sym, tf="5m"):
    return _bars_load(str(sym).upper(), tf)


def _ist_index(idx):
    idx = pd.to_datetime(idx)
    if getattr(idx, "tz", None) is not None:
        return idx.tz_convert(IST)
    return idx.tz_localize(IST)


def _date_index(dates):
    return pd.DatetimeIndex([pd.Timestamp(d).normalize() for d in dates])


def normalize_daily(df):
    """Normalize a raw daily frame to unique, sorted IST trading dates."""
    if df is None or len(df) == 0:
        return None
    missing = [c for c in OHLCV if c not in df.columns]
    if missing:
        return None
    d = df.copy()
    idx = _ist_index(d.index)
    d["_ts"] = idx
    d["_date"] = pd.DatetimeIndex([pd.Timestamp(t.date()) for t in idx])
    for c in OHLCV:
        d[c] = pd.to_numeric(d[c], errors="coerce").astype(float)
    # For duplicate dates prefer a row with volume, then the earliest stamp.
    d["_badvol"] = (d["volume"] <= 0).astype(int)
    d = d.sort_values(["_date", "_badvol", "_ts"])
    d = d[~d["_date"].duplicated(keep="first")]
    d = d.set_index("_date").sort_index()
    d = d[list(OHLCV)]
    d.index.name = "date"
    return d


def normalize_intraday(df):
    """Normalize 5m/60m bars to IST timestamps, sorted and deduped."""
    if df is None or len(df) == 0:
        return None
    missing = [c for c in OHLCV if c not in df.columns]
    if missing:
        return None
    d = df.copy()
    d.index = _ist_index(d.index)
    for c in OHLCV:
        d[c] = pd.to_numeric(d[c], errors="coerce").astype(float)
    d = d[~d.index.duplicated(keep="first")].sort_index()
    d = d[d.index.notna()]
    return d


def validated_special_sessions():
    """Official special sessions that are explicitly validated and retained.

    Expected shape:: ``{"days": [{"date": "YYYY-MM-DD", "source": "...", "verified": true}]}``
    (a plain list of date strings is also accepted).  Without this file all
    weekend dates are treated as fixtures and excluded.
    """
    try:
        d = json.loads(SPECIAL_SESSIONS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return set()
    items = d.get("days", []) if isinstance(d, dict) else d
    out = set()
    for it in items or []:
        try:
            if isinstance(it, dict):
                if not it.get("verified"):
                    continue
                day = str(it["date"])[:10]
            else:
                day = str(it)[:10]
            pd.Timestamp(day)
            out.add(day)
        except Exception:
            continue
    return out


def _is_session_date(d, special=None):
    ts = pd.Timestamp(d)
    if ts.weekday() < 5:
        return True
    special = validated_special_sessions() if special is None else special
    return ts.strftime("%Y-%m-%d") in special


def market_calendar():
    """Official daily session dates from the NIFTY 1d cache.

    NIFTY lacks the synthetic 2026-01-15 holiday row and includes real special
    sessions, so it is the cleanest calendar available locally.  Unverified
    weekend fixture rows are excluded; only validated special sessions are
    retained.
    """
    n = normalize_daily(load_raw_daily("NIFTY"))
    if n is not None and len(n):
        special = validated_special_sessions()
        dates = [d for d in n.index if _is_session_date(d, special)]
        return pd.DatetimeIndex(dates)
    # Fallback: union of universe daily dates.
    dates = set()
    for s in universe():
        d = normalize_daily(load_raw_daily(s))
        if d is not None:
            dates.update(x for x in d.index if _is_session_date(x))
    return _date_index(sorted(dates))


def latest_completed_session(calendar=None, now=None, cap=None):
    """Last session whose daily bar is complete.

    Today's bar is excluded until 15:35 IST.  The approved analysis cap
    (default ``DEFAULT.as_of_cap``, currently 2026-12-16) is applied as well,
    so a partially cached 2026-12-17 can never enter completed-session metrics.
    """
    cal = market_calendar() if calendar is None else calendar
    if cal is None or len(cal) == 0:
        return None
    now = now or now_ist()
    today = pd.Timestamp(now.date())
    after_close = now.time() >= time(15, 35)
    eligible = [d for d in cal if d < today or (d == today and after_close)]
    cap = DEFAULT.as_of_cap if cap is None else cap
    if cap not in (None, ""):
        try:
            cap_ts = pd.Timestamp(str(cap)[:10])
            eligible = [d for d in eligible if pd.Timestamp(d) <= cap_ts]
        except Exception:
            pass
    return max(eligible) if eligible else None


def _valid_ohlc(d):
    o, h, l, c, v = (d[k] for k in OHLCV)
    ok = (
        np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c)
        & (o > 0) & (h > 0) & (l > 0) & (c > 0)
        & (h >= l) & (h >= np.maximum(o, c)) & (l <= np.minimum(o, c))
        & (v >= 0)
    )
    return ok


def load_actions():
    """Verified corporate actions, if an authoritative file has been supplied.

    Expected shape::

        {"symbols": {"GPIL": [{"ex_date": "2024-01-01", "factor": 4.9924,
                               "type": "split", "source": "...", "verified": true}]}}
    """
    try:
        d = json.loads(ACTIONS_FILE.read_text(encoding="utf-8"))
        return d.get("symbols", {}) if isinstance(d, dict) else {}
    except Exception:
        return {}


def verified_actions_for(sym, actions=None):
    actions = load_actions() if actions is None else actions
    out = []
    for a in (actions.get(str(sym).upper()) or []):
        try:
            if not a.get("verified"):
                continue
            ex = pd.Timestamp(str(a["ex_date"])[:10])
            f = float(a["factor"])
            if f > 0:
                out.append({"ex_date": ex, "factor": f, "type": a.get("type", "action"),
                            "source": a.get("source", "")})
        except Exception:
            continue
    return sorted(out, key=lambda x: x["ex_date"])


def apply_actions(raw, actions):
    """Back-adjust OHLC for verified actions; volume is left untouched.

    Prices strictly before an ex-date are divided by the action factor.
    """
    if not actions:
        return raw.copy()
    adj = raw.copy()
    for a in actions:
        ex = pd.Timestamp(a["ex_date"])
        f = float(a["factor"])
        if not (f > 0) or f == 1.0:
            continue
        mask = adj.index < ex
        for c in ("open", "high", "low", "close"):
            adj.loc[mask, c] = adj.loc[mask, c] / f
    return adj


def detect_suspect_gaps(raw, verified, max_gap=0.20):
    """Flag unverified large negative overnight gaps (likely corporate actions).

    We only flag negative gaps: splits/bonuses reduce price.  Genuine large
    intraday moves are left alone, and verified actions are not flagged.
    """
    if raw is None or len(raw) < 2:
        return []
    known = {pd.Timestamp(a["ex_date"]) for a in verified}
    prev = raw["close"].shift(1)
    gap = np.log(raw["open"] / prev)
    out = []
    for d, g in gap.items():
        if pd.isna(g):
            continue
        if g < -abs(max_gap) and pd.Timestamp(d) not in known:
            out.append(pd.Timestamp(d))
    return out


def clean_daily(raw, config=None, calendar=None, cutoff=None):
    """Apply the approved cleaning rules to one normalized symbol frame.

    Returns the cleaned raw frame (display prices).  No adjustment happens here.
    """
    cfg = config or DEFAULT
    if raw is None or len(raw) == 0:
        return None, {"status": "missing", "dropped": 0}
    d = raw.copy()
    n0 = len(d)
    if calendar is not None and len(calendar):
        d = d[d.index.isin(calendar)]
    else:
        cal = market_calendar()
        if len(cal):
            d = d[d.index.isin(cal)]
    # Keep only completed sessions through the cutoff.
    if cutoff is not None:
        d = d[d.index <= pd.Timestamp(cutoff)]

    # Drop weekend fixture rows unless explicitly validated special sessions.
    special = validated_special_sessions()
    if len(d):
        keep = np.array([_is_session_date(x, special) for x in d.index], dtype=bool)
        d = d[keep]

    # Drop synthetic holiday rows: flat, zero-volume bars on listed holidays.
    hol = holidays()
    if hol and len(d):
        is_hol = np.array([pd.Timestamp(x).strftime("%Y-%m-%d") in hol for x in d.index], dtype=bool)
        flat_zero = ((d["volume"] <= 0) & (d["high"] == d["low"])).to_numpy()
        d = d[~(is_hol & flat_zero)]

    # Drop invalid OHLC rows.
    d = d[_valid_ohlc(d)]

    # Stale/suspended flat zero-volume rows are not genuine zero-vol sessions.
    if cfg.zero_volume_policy == "exclude_flat":
        d = d[~((d["volume"] <= 0) & (d["high"] == d["low"]))]

    # Drop stale rows whose price is unchanged from prior with zero volume.
    if len(d) > 1:
        unchanged = (d["close"] == d["close"].shift(1)) & (d["volume"] <= 0)
        d = d[~unchanged.fillna(False)]

    if len(d) == 0:
        return None, {"status": "empty", "dropped": int(n0)}
    meta = {
        "status": "ok",
        "rows": int(len(d)),
        "dropped": int(n0 - len(d)),
        "first_date": d.index[0].strftime("%Y-%m-%d"),
        "last_date": d.index[-1].strftime("%Y-%m-%d"),
    }
    return d, meta


def load_symbol(sym, config=None, cutoff=None, calendar=None, actions=None):
    """Load, clean and adjust one symbol's daily bars."""
    cfg = config or DEFAULT
    sym = str(sym).upper()
    raw = normalize_daily(load_raw_daily(sym))
    if raw is None:
        return None, None, {"status": "missing"}
    acts = verified_actions_for(sym, load_actions() if actions is None else actions)
    d, meta = clean_daily(raw, cfg, calendar=calendar, cutoff=cutoff)
    if d is None:
        return None, None, meta
    suspect = detect_suspect_gaps(d, acts, cfg.max_suspect_gap)
    adj = apply_actions(d, acts)
    meta["suspect_dates"] = [pd.Timestamp(x).strftime("%Y-%m-%d") for x in suspect]
    meta["verified_actions"] = len(acts)
    meta["corporate_action_status"] = "verified_adjusted" if acts else (
        "suspect_unadjusted" if suspect else "raw_no_action_detected")
    return d, adj, meta


def load_intraday(sym):
    return normalize_intraday(load_raw_intraday(str(sym).upper(), "5m"))


def raw_coverage(sym, config=None, calendar=None, cutoff=None):
    """Coverage metadata for one symbol (raw cache counts and cleaned counts)."""
    cfg = config or DEFAULT
    sym = str(sym).upper()
    raw_d = normalize_daily(load_raw_daily(sym))
    raw_5 = normalize_intraday(load_raw_intraday(sym))
    clean, adj, meta = load_symbol(sym, cfg, cutoff=cutoff, calendar=calendar)
    out = {
        "symbol": sym,
        "raw_first_daily": raw_d.index[0].strftime("%Y-%m-%d") if raw_d is not None and len(raw_d) else None,
        "raw_last_daily": raw_d.index[-1].strftime("%Y-%m-%d") if raw_d is not None and len(raw_d) else None,
        "raw_daily_rows": int(len(raw_d)) if raw_d is not None else 0,
        "clean_daily_rows": int(len(clean)) if clean is not None else 0,
        "valid_daily_obs": int(len(clean)) if clean is not None else 0,
        "first_daily_date": meta.get("first_date"),
        "last_daily_date": meta.get("last_date"),
        "first_5m_date": raw_5.index[0].date().isoformat() if raw_5 is not None and len(raw_5) else None,
        "last_5m_date": raw_5.index[-1].date().isoformat() if raw_5 is not None and len(raw_5) else None,
        "five_m_sessions": int(len({x.date() for x in raw_5.index})) if raw_5 is not None and len(raw_5) else 0,
        "five_m_bars": int(len(raw_5)) if raw_5 is not None else 0,
        "corporate_action_status": meta.get("corporate_action_status"),
        "suspect_dates": meta.get("suspect_dates", []),
    }
    return out
