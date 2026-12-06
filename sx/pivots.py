"""Traditional floor pivots from the last completed NSE session or week.

Daily pivots use the previous trading session's high, low and close; weekly
pivots use the previous completed trading week's high, low and close.  The
current (possibly partial) bar is never used.  The target follows the NSE
clock: the current day when it is a trading day, otherwise the next trading
day.

Daily bars are cached per Yahoo symbol, and the calculated levels per
symbol/timeframe until a new session or week begins.  Blocks are the standard
floor set only (P, R1, R2, S1, S2); R3/S3 are deliberately not calculated.
"""
from __future__ import annotations

import time
import urllib.parse
from datetime import timedelta

import numpy as np
import pandas as pd

from . import market as M

LEVELS = ("P", "R1", "R2", "S1", "S2")
BARS_TTL_ACTIVE = 300          # 5 minutes while the tape is live
BARS_TTL_CLOSED = 3600         # an hour once the session is over
_BARS = {}                     # yahoo symbol -> (fetched_at, frame)
_CACHE = {}                    # (symbol, kind, anchor) -> payload


class PivotDataError(ValueError):
    """The daily bars cannot produce a trustworthy pivot basis."""


def floor_pivots(high, low, close):
    """The standard floor set: P, R1, R2, S1, S2 (no R3/S3)."""
    h, l, c = float(high), float(low), float(close)
    if not all(np.isfinite(v) for v in (h, l, c)):
        raise PivotDataError("pivot basis has a non-finite price")
    if h < l:
        raise PivotDataError("pivot basis high is below low")
    p = (h + l + c) / 3.0
    return {"P": p, "R1": 2 * p - l, "R2": p + (h - l), "S1": 2 * p - h, "S2": p - (h - l)}


def _ist_dates(index):
    """Trading dates in IST.  A timezone is required: a naive index may be UTC."""
    if not isinstance(index, pd.DatetimeIndex):
        index = pd.DatetimeIndex(index)
    if index.tz is None:
        raise PivotDataError("daily bars need a timezone-aware index (UTC or IST)")
    return pd.Index(index.tz_convert(M.IST).date)


def _frame(daily):
    if daily is None:
        raise PivotDataError("no daily bars")
    missing = {"high", "low", "close"} - set(getattr(daily, "columns", []))
    if missing:
        raise PivotDataError(f"daily bars are missing {', '.join(sorted(missing))}")
    df = daily.loc[:, ["high", "low", "close"]].dropna(subset=["high", "low", "close"]).copy()
    if df.empty:
        raise PivotDataError("no completed daily bars")
    if not isinstance(df.index, pd.DatetimeIndex):
        raise PivotDataError("daily bars need a datetime index")
    if df.index.tz is None:
        raise PivotDataError("daily bars need a timezone-aware index (UTC or IST)")
    if not df.index.is_monotonic_increasing:
        df = df.sort_index()
    dates = _ist_dates(df.index)
    if dates.has_duplicates:                       # one bar per IST date, keep the latest
        df = df[~dates.duplicated(keep="last")]
        dates = _ist_dates(df.index)
    return df, dates


def _week_start(d):
    return d - timedelta(days=d.weekday())


def _as_ist(t):
    """Treat an injected clock as IST; aware datetimes in other zones are converted."""
    if t is not None and getattr(t, "tzinfo", None) is not None:
        return t.astimezone(M.IST)
    return t


def target_day(now=None, hol=None):
    """Today when it trades, else the next trading day.  Holidays are skipped."""
    t = _as_ist(now or M.now_ist())
    d = t.date() if hasattr(t, "date") else t
    hol = M.holidays() if hol is None else hol
    for _ in range(370):
        if M.is_trading_day(d, hol):
            return d
        d += timedelta(days=1)
    raise PivotDataError("no trading day in the next year")


def daily_basis(daily, target):
    """The most recent completed session strictly before ``target``.

    Bars on or after the target are ignored, so today's partial bar can never
    leak into today's pivots.
    """
    df, dates = _frame(daily)
    mask = np.array([d < target for d in dates], dtype=bool)
    if not mask.any():
        return None
    i = int(np.flatnonzero(mask)[-1])
    return {"date": dates[i].isoformat(), "high": float(df["high"].iloc[i]),
            "low": float(df["low"].iloc[i]), "close": float(df["close"].iloc[i])}


def weekly_basis(daily, target):
    """The most recent complete trading week strictly before ``target``'s week."""
    df, dates = _frame(daily)
    target_week = _week_start(target)
    groups = {}
    for i, d in enumerate(dates):
        if d < target_week:
            groups.setdefault(_week_start(d), []).append(i)
    if not groups:
        return None
    ws = max(groups)
    idx = sorted(groups[ws], key=lambda i: dates[i])
    h = df["high"].to_numpy(dtype=float)[idx]
    l = df["low"].to_numpy(dtype=float)[idx]
    closes = df["close"].to_numpy(dtype=float)[idx]
    return {"week_start": ws.isoformat(), "from": dates[idx[0]].isoformat(),
            "to": dates[idx[-1]].isoformat(), "high": float(np.max(h)),
            "low": float(np.min(l)), "close": float(closes[-1])}


def fetch_daily(yahoo_symbol, rng="3mo", timeout=20):
    """Daily OHLCV from Yahoo, UTC-indexed (three months covers the prior week)."""
    d = M.get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/"
                   f"{urllib.parse.quote(yahoo_symbol)}?interval=1d&range={rng}", timeout)["chart"]["result"][0]
    o = d["indicators"]["quote"][0]
    return pd.DataFrame({k: o[k] for k in ("open", "high", "low", "close", "volume")},
                        index=pd.to_datetime(d["timestamp"], unit="s", utc=True)).dropna(subset=["close"])


def bars_for(yahoo_symbol, now=None):
    """Daily bars with a short cache; today's partial bar is filtered later."""
    now = _as_ist(now or M.now_ist())
    ttl = BARS_TTL_ACTIVE if M.is_active(now) else BARS_TTL_CLOSED
    hit = _BARS.get(yahoo_symbol)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    df = fetch_daily(yahoo_symbol)
    _BARS[yahoo_symbol] = (time.time(), df)
    return df


def _yahoo(symbol):
    s = str(symbol)
    return s if s.startswith("^") or "." in s else s + ".NS"


def _prune(symbol, kind, keep):
    s = str(symbol).upper()
    for k in [k for k in _CACHE if k[0] == s and k[1] == kind and k != keep]:
        _CACHE.pop(k, None)


def levels_for(symbol, kind="daily", *, yahoo=None, daily=None, now=None, hol=None):
    """Cached pivot payload for one symbol and ``daily``/``weekly`` timeframe.

    ``daily`` may inject bars (useful for tests and for reusing a chart's own
    daily frame).  Results are keyed by target session (daily) or target week
    (weekly), so nothing is recalculated until that boundary moves.
    """
    kind = str(kind).lower()
    if kind not in ("daily", "weekly"):
        raise PivotDataError(f"unknown pivot timeframe {kind!r}")
    now = _as_ist(now or M.now_ist())
    hol = M.holidays() if hol is None else hol
    target = target_day(now, hol)
    anchor = target if kind == "daily" else _week_start(target)
    key = (str(symbol).upper(), kind, anchor.isoformat())
    hit = _CACHE.get(key)
    if hit is not None:
        return hit
    try:
        df = daily if daily is not None else bars_for(yahoo or _yahoo(symbol), now)
        basis = daily_basis(df, target) if kind == "daily" else weekly_basis(df, target)
        if basis is None:
            out = {"kind": kind, "available": False, "target": target.isoformat(),
                   "basis": None, "levels": None,
                   "reason": f"no completed {'session' if kind == 'daily' else 'week'} in the bars"}
        else:
            lv = floor_pivots(basis["high"], basis["low"], basis["close"])
            out = {"kind": kind, "available": True, "target": target.isoformat(),
                   "basis": basis, "levels": {k: round(v, 2) for k, v in lv.items()}}
    except Exception as e:
        # A missing/short/bad daily series must not break the chart endpoint.
        out = {"kind": kind, "available": False, "target": target.isoformat(),
               "basis": None, "levels": None, "reason": str(e)}
        return out
    _CACHE[key] = out
    _prune(symbol, kind, key)
    return out


def both(symbol, *, yahoo=None, daily=None, now=None, hol=None):
    """The additive response block both chart endpoints expose."""
    hol = M.holidays() if hol is None else hol
    return {"daily": levels_for(symbol, "daily", yahoo=yahoo, daily=daily, now=now, hol=hol),
            "weekly": levels_for(symbol, "weekly", yahoo=yahoo, daily=daily, now=now, hol=hol)}


def clear_cache():
    """Drop bars and calculated levels (tests, or a manual refresh)."""
    _BARS.clear()
    _CACHE.clear()
