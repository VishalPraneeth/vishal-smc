"""Point-in-time leader selection.

Two sources, in order of preference:

1. **Persisted snapshots** - the live app writes the Smart Money rankings it
   actually saw (``data/vishal_rankings/*.json``).  A backtest picks the latest
   snapshot strictly before the session's selection time.
2. **Exact reconstruction** - when no snapshot exists, the same formula used by
   ``sm.feed.cycle`` is applied to 5m bars available at the selection time:
   ``from_open = last/open - 1`` and ``disp = from_open / previous_day_range``.
   Only bars at or before ``as_of`` are ever read, so there is no future data.

This module never invents a different ranking and never uses today's ranking
for a historical session.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, time as dtime
from pathlib import Path

import numpy as np
import pandas as pd

from sm import market as M

DIR = M.DATA / "vishal_rankings"
LOCK = threading.RLock()
TOP_N = 20


def _stamp(when=None) -> datetime:
    if when is None:
        return M.now_ist()
    if isinstance(when, datetime):
        return when.astimezone(M.IST) if when.tzinfo else when.replace(tzinfo=M.IST)
    if isinstance(when, date):
        return datetime.combine(when, dtime(9, 15), tzinfo=M.IST)
    return pd.Timestamp(when).tz_localize(M.IST) if pd.Timestamp(when).tzinfo is None else pd.Timestamp(when).tz_convert(M.IST)


def _pack(items):
    out = []
    for r in items:
        sym = str(r.get("sym") or "").upper()
        if not sym:
            continue
        out.append({"sym": sym, "rank": int(r.get("rank") or len(out) + 1),
                    "disp": r.get("disp"), "from_open": r.get("from_open"), "pct": r.get("pct"), "ltp": r.get("ltp")})
    return out


def save_snapshot(rankings, when=None, source="live"):
    """Persist one ranking cycle.  Safe to call repeatedly: last write wins."""
    ts = _stamp(when)
    payload = {"timestamp": ts.isoformat(timespec="seconds"), "date": ts.date().isoformat(), "source": source,
               "bull": _pack((rankings or {}).get("bull", [])),
               "bear": _pack((rankings or {}).get("bear", []))}
    DIR.mkdir(parents=True, exist_ok=True)
    name = ts.strftime("%Y-%m-%dT%H%M%S") + ".json"
    p = DIR / name
    with LOCK:
        p.write_text(json.dumps(payload))
        (DIR / "latest.json").write_text(json.dumps(payload))
    return payload


def snapshots():
    """All persisted snapshots, oldest first."""
    DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for p in sorted(DIR.glob("*.json")):
        if p.name == "latest.json":
            continue
        try:
            out.append(json.loads(p.read_text()))
        except Exception:
            continue
    return out


def snapshot_asof(when, include_equal=False):
    """Latest snapshot strictly before ``when`` (or at/before when include_equal)."""
    ts = _stamp(when)
    best = None
    for s in snapshots():
        try:
            t = datetime.fromisoformat(s["timestamp"])
        except Exception:
            continue
        if t.tzinfo is None:
            t = t.replace(tzinfo=M.IST)
        if (t <= ts) if include_equal else (t < ts):
            if best is None or t > best[0]:
                best = (t, s)
    return best[1] if best else None


def select(rankings, top_n=TOP_N, source="unknown"):
    """Top-N per side, de-duplicated, preserving the source's rank and direction.

    If a symbol appears on both sides, the better (lower) rank wins; ties keep
    the bullish slot.
    """
    chosen = {}
    for side in ("bull", "bear"):
        for r in (rankings or {}).get(side, []):
            sym = str(r.get("sym") or "").upper()
            if not sym:
                continue
            rank = int(r.get("rank") or 10 ** 6)
            cur = chosen.get(sym)
            if cur is None or rank < cur["rank"] or (rank == cur["rank"] and side == "bull" and cur["direction"] != "bull"):
                chosen[sym] = {"sym": sym, "rank": rank, "direction": side, "disp": r.get("disp"),
                               "from_open": r.get("from_open"), "ltp": r.get("ltp")}
    rows = sorted(chosen.values(), key=lambda x: (x["rank"], x["sym"]))
    return [r for side in ("bull", "bear") for r in rows if r["direction"] == side and r["rank"] <= top_n]


def _prev_range(df, session_date):
    if df is None or not len(df):
        return None
    try:
        idx = df.index.tz_convert(M.IST) if df.index.tz is not None else df.index
    except Exception:
        idx = df.index
    d = np.array([x.date() for x in idx])
    prev = d[d < session_date]
    if not len(prev):
        return None
    p = prev[-1]
    part = df[d == p]
    if not len(part):
        return None
    return float(part["high"].max() - part["low"].min())


def reconstruct(bars_by_sym, session_date, as_of, top_n=TOP_N, prev_ranges=None):
    """Recreate the Smart Money ranking from bars at or before ``as_of``.

    ``bars_by_sym`` maps symbol -> 5m DataFrame; ``prev_ranges`` optionally maps
    symbol -> previous session's high-low range.  Returns the same shape as the
    live ranking plus a ``source`` marker.
    """
    if isinstance(session_date, str):
        session_date = date.fromisoformat(session_date)
    ts = _stamp(as_of)
    rows = []
    for sym, df in (bars_by_sym or {}).items():
        if df is None or not len(df):
            continue
        idx = df.index.tz_convert(M.IST) if df.index.tz is not None else df.index
        mask = np.array([x.date() == session_date for x in idx])
        if not mask.any():
            continue
        today = df.loc[mask]
        # A bar carries its start time.  At 09:20 the 09:15 bar is complete.
        # A bar starting exactly at the selection time is not, so use a strict
        # bound: no future bar can ever enter the ranking.
        today = today[today.index < ts] if today.index.tz is not None else today[today.index < ts.replace(tzinfo=None)]
        if not len(today):
            continue
        opn = float(today["open"].iloc[0])
        last = float(today["close"].iloc[-1])
        if not (opn and np.isfinite(opn) and np.isfinite(last)):
            continue
        rng = (prev_ranges or {}).get(sym)
        if not rng or not np.isfinite(rng) or rng <= 0:
            rng = _prev_range(df, session_date) or 2.0
        fo = (last / opn - 1) * 100.0
        rows.append({"sym": sym, "ltp": round(last, 2), "from_open": round(fo, 2),
                     "disp": round(fo / rng, 2), "prev_range": round(float(rng), 2)})
    bull = sorted([r for r in rows if r["from_open"] > 0], key=lambda r: -r["disp"])
    bear = sorted([r for r in rows if r["from_open"] <= 0], key=lambda r: r["disp"])
    for i, r in enumerate(bull):
        r["rank"] = i + 1
    for i, r in enumerate(bear):
        r["rank"] = i + 1
    out = {"bull": bull, "bear": bear, "source": "reconstructed@09:20",
           "as_of": ts.isoformat(timespec="seconds"), "available": bool(rows)}
    return out


def universe_for(session_date, source="auto", top_n=TOP_N, bars_by_sym=None, prev_ranges=None,
                 selection_time="09:20", allow_reconstruct=True):
    """Resolve the universe for one historical session.

    Returns ``(rows, info)``.  ``rows`` is empty when the source cannot supply a
    point-in-time ranking; ``info`` explains why.
    """
    if isinstance(session_date, str):
        session_date = date.fromisoformat(session_date)
    hh, mm = (selection_time.split(":") + ["0"])[:2]
    as_of = datetime.combine(session_date, dtime(int(hh), int(mm)), tzinfo=M.IST)
    if source in ("snapshot", "auto"):
        snap = snapshot_asof(as_of)
        if snap:
            return select(snap, top_n, source="snapshot"), {
                "source": "snapshot", "as_of": snap["timestamp"], "available": True,
                "note": "Persisted leader snapshot from the live app.",
            }
        if source == "snapshot":
            return [], {"source": "snapshot", "as_of": as_of.isoformat(), "available": False,
                        "note": "No persisted ranking snapshot exists before this session. "
                                "The backtest does not substitute today's ranking."}
    if source in ("all",):
        return None, {"source": "all", "available": True,
                      "note": "All symbols with 5m bars (experiment E4); no leader filter."}
    if allow_reconstruct and bars_by_sym:
        rec = reconstruct(bars_by_sym, session_date, as_of, top_n, prev_ranges)
        return select(rec, top_n, source="reconstructed"), {
            "source": "reconstructed", "as_of": rec["as_of"], "available": rec["available"],
            "note": "No snapshot found; the existing Smart Money formula was reconstructed from "
                    "5m bars at or before the selection time (no future data).",
        }
    return [], {"source": source, "as_of": as_of.isoformat(), "available": False,
                "note": "No point-in-time leader ranking is available for this session."}


def live_snapshot(rankings, dedupe_seconds=60):
    """Called by the live service; writes at most one snapshot a minute."""
    DIR.mkdir(parents=True, exist_ok=True)
    latest = DIR / "latest.json"
    try:
        old = json.loads(latest.read_text())
        t = datetime.fromisoformat(old["timestamp"])
        if t.tzinfo is None:
            t = t.replace(tzinfo=M.IST)
        if (M.now_ist() - t).total_seconds() < dedupe_seconds:
            return old
    except Exception:
        pass
    return save_snapshot(rankings, source="live")
