"""Sync current-session 5-minute bars for the local Market Pulse engine.

The local engine only needs the current session's 5-minute bars to compute
today's snapshot; the full multi-year history remains in ``data/bars`` for the
strategy lab.  This module fetches the current/latest session for the stock
symbols already present in the local Market Pulse universe using Yahoo's chart
endpoint (the same public bar source used by ``lab.bars``), normalizes the
frames, and writes a compact atomic cache keyed by symbol.

Network access happens only when :func:`sync_latest_5m` is called.  Unit tests
inject ``fetch_fn`` so the module stays completely offline under test.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from . import config as CFG
from . import local_engine as LE

IST = ZoneInfo("Asia/Kolkata")
CHART_URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    "?interval=5m&range=1d"
)
USER_AGENT = "Mozilla/5.0"
DEFAULT_WORKERS = 8
DEFAULT_TIMEOUT = 20.0
SYNC_VERSION = 1


class BarSyncError(RuntimeError):
    """Raised when current-session bars cannot be fetched at all."""


def _resolve_now(now=None):
    if now is None:
        return datetime.now(IST)
    if isinstance(now, pd.Timestamp):
        now = now.to_pydatetime()
    if isinstance(now, datetime):
        dt = now
    else:
        dt = datetime.fromisoformat(str(now).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _resolve_session_date(value):
    if value is None:
        return None
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, datetime):
        return value.astimezone(IST).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def fetch_latest_5m(symbol, *, timeout=DEFAULT_TIMEOUT, opener=None, time_ms=None):
    """Fetch the latest session of 5-minute bars for one NSE stock symbol."""
    ysym = urllib.parse.quote(f"{str(symbol).strip().upper()}.NS")
    url = CHART_URL.format(symbol=ysym)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        raise BarSyncError(f"Yahoo 5m chart returned HTTP {e.code} for {symbol}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise BarSyncError(f"Yahoo 5m chart request failed for {symbol}: {e}") from e
    try:
        data = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
        result = (data.get("chart") or {}).get("result") or []
        res = result[0]
    except Exception as e:
        raise BarSyncError(f"Yahoo 5m chart returned invalid JSON for {symbol}") from e
    timestamps = res.get("timestamp") or []
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    if not timestamps:
        return LE._empty_bars()
    missing = [c for c in LE.OHLCV if c not in quote]
    if missing:
        raise BarSyncError(f"Yahoo 5m chart response for {symbol} is missing columns")
    idx = pd.to_datetime(timestamps, unit="s", utc=True).tz_convert(IST)
    df = pd.DataFrame(
        {c: quote.get(c) for c in LE.OHLCV},
        index=idx,
        columns=list(LE.OHLCV),
    )
    df = df.dropna(subset=["open", "high", "low", "close"])
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = df[c].astype(float)
    # Regular NSE session only, matching lab.bars (09:15 <= t < 15:30 IST).
    minutes = df.index.hour * 60 + df.index.minute
    df = df[(minutes >= 555) & (minutes < 930)]
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df[list(LE.OHLCV)]


def load_sync_cache(cache_path=None):
    """Load the compact synced-session cache, returning ``None`` when invalid."""
    p = Path(cache_path or CFG.LOCAL_INTRADAY_SYNC_PATH)
    if not p.exists():
        return None
    try:
        data = pd.read_pickle(p)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    bars = data.get("bars")
    if not isinstance(bars, dict) or not data.get("session_date"):
        return None
    clean = {}
    for sym, df in bars.items():
        normalized = LE.normalize_intraday(df)
        if normalized is not None and len(normalized):
            clean[str(sym).strip().upper()] = normalized
    if not clean:
        return None
    return {
        "version": data.get("version", SYNC_VERSION),
        "session_date": str(data.get("session_date")),
        "synced_at": data.get("synced_at"),
        "bars": clean,
    }


def _save_sync_cache(cache_path, store):
    path = Path(cache_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    os.close(fd)
    try:
        pd.to_pickle(store, tmp)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _frame_session_date(df):
    if df is None or len(df) == 0:
        return None
    try:
        return df.index.max().date()
    except Exception:
        return None


def _session_slice(df, session_date):
    if df is None or len(df) == 0:
        return LE._empty_bars()
    try:
        mask = df.index.date == session_date
        day = df.loc[mask]
    except Exception:
        day = LE._empty_bars()
    return day if len(day) else LE._empty_bars()


def sync_latest_5m(symbols, *, session_date=None, cache_path=None, fetch_fn=None,
                   max_workers=DEFAULT_WORKERS, timeout=DEFAULT_TIMEOUT, now=None):
    """Fetch and cache the latest session of 5-minute bars for ``symbols``.

    Returns a summary dict plus a ``bars`` mapping (symbol -> session DataFrame)
    for immediate computation by the local engine.  Existing cached bars for
    the same session are preserved for symbols whose fetch failed.
    """
    started = time.time()
    now_ist = _resolve_now(now)
    target_date = _resolve_session_date(session_date)
    symbols = sorted({
        str(s).strip().upper() for s in (symbols or [])
        if str(s).strip() and str(s).strip().upper() not in LE.EXCLUDED_SYMBOLS
    })
    if not symbols:
        raise BarSyncError("no stock symbols available for 5m sync")

    path = Path(cache_path or CFG.LOCAL_INTRADAY_SYNC_PATH)
    previous = load_sync_cache(path)
    fetch = fetch_fn or (lambda sym: fetch_latest_5m(sym, timeout=timeout))

    frames = {}
    errors = {}
    workers = max(1, min(int(max_workers or 1), len(symbols)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch, sym): sym for sym in symbols}
        for fut in as_completed(futures):
            sym = futures[fut]
            try:
                raw = fut.result()
                normalized = LE.normalize_intraday(raw)
                if normalized is None or len(normalized) == 0:
                    errors[sym] = "empty 5m response"
                    continue
                frames[sym] = normalized
            except Exception as e:
                errors[sym] = str(e)[:160]

    if not frames:
        if previous and previous.get("bars"):
            return {
                "ok": False,
                "error": "no symbols returned 5m bars; previous synced session preserved",
                "session_date": previous.get("session_date"),
                "synced_at": previous.get("synced_at"),
                "source": "yahoo_chart_5m",
                "requested": len(symbols),
                "updated": 0,
                "preserved": len(previous["bars"]),
                "failed": len(errors),
                "duration_seconds": round(time.time() - started, 2),
                "bars": previous["bars"],
            }
        raise BarSyncError("no symbols returned 5m bars for the current session")

    # Determine the effective session date.  During a trading session this is
    # the requested/current date; before the open / on a holiday Yahoo returns
    # the latest completed session, which we keep clearly labelled by as_of.
    available_dates = {}
    for sym, df in frames.items():
        d = _frame_session_date(df)
        if d is not None:
            available_dates.setdefault(d, []).append(sym)
    if target_date is not None and target_date in available_dates:
        effective_date = target_date
    else:
        effective_date = max(available_dates)

    bars = {}
    updated = 0
    for sym, df in frames.items():
        day = _session_slice(df, effective_date)
        if len(day):
            bars[sym] = day
            updated += 1
        else:
            errors[sym] = f"no 5m bars on {effective_date.isoformat()}"

    preserved = 0
    if previous and str(previous.get("session_date")) == effective_date.isoformat():
        for sym, old_df in (previous.get("bars") or {}).items():
            if sym in symbols and sym not in bars:
                bars[sym] = old_df
                preserved += 1

    if not bars:
        raise BarSyncError("no 5m bars available for the effective session")

    synced_at = now_ist.isoformat(timespec="seconds")
    summary = {
        "ok": True,
        "error": None,
        "session_date": effective_date.isoformat(),
        "synced_at": synced_at,
        "source": "yahoo_chart_5m",
        "requested": len(symbols),
        "updated": updated,
        "preserved": preserved,
        "failed": len(errors),
        "duration_seconds": round(time.time() - started, 2),
    }
    store = {
        "version": SYNC_VERSION,
        "session_date": effective_date.isoformat(),
        "synced_at": synced_at,
        "bars": bars,
    }
    _save_sync_cache(path, store)
    return {**summary, "bars": bars}
