"""Live ORH_PB service.

Reads the shared Smart Money feed (``sm.feed``) and the existing leader
rankings (``leaders.service``); it never opens a second market-data connection.
For each of the top 20 bullish and top 20 bearish leaders it keeps a per-session
state machine, processes only completed 5-minute candles, records next-candle
entries and monitors the exits.

The screen is a decision-support tool: entries are simulated, no order is ever
placed, and no notification is sent in this build.
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from datetime import date, datetime, time as dtime
from pathlib import Path

import numpy as np
import pandas as pd

from lab import bars as B
from leaders import service as ML
from sm import feed as F
from sm import market as M
from sx import pivots as PV

from . import rankings as R
from . import session as S
from .config import EXITS, ORHConfig
from .events import EventLog

DATA = M.DATA / "vishal"
DATA.mkdir(parents=True, exist_ok=True)
STATE_PATH = DATA / "state.json"
TRADES_PATH = DATA / "trades.json"
HISTORY = DATA / "history"
LOCK = threading.RLock()
EVENTS = EventLog(DATA / "events.json")
CFG = ORHConfig()
TOP_N = 20
GRACE = 5                    # seconds after a 5-minute boundary before a candle is complete
STALE_AFTER = 120

STATE = {"date": None, "session_date": None, "rows": [], "trades": [], "updated": None,
         "market": None, "universe": {"bull": 0, "bear": 0, "total": 0, "source": "none"},
         "limitations": [], "error": None}
LAST = {"tick": 0.0, "rank": None, "snapshot": None, "market": None}
_PRECOMP = {}
_SESS = {}
_TRADES = {}
_ROW_CACHE = {}
_CAND = {}
_LAST_SESSION = None
FETCH_PER_TICK = 12          # keep Yahoo chart pulls spread across the 5-minute boundary


# --------------------------------------------------------------------------- data helpers
def _boundary(now=None):
    return int((now or time.time()) // 300)


def _needs_fetch(sym, now=None):
    hit = _CAND.get(sym)
    return hit is None or hit["boundary"] < _boundary(now)


def _candles(sym, fetch=True, now=None):
    """Completed 5m candles for one symbol.

    A boundary-aligned cache means all 40 leaders are pulled once per 5-minute
    candle, not on every UI refresh.  ``fetch=False`` returns the last cached
    frame (or nothing) so a tick can always make progress.
    """
    now = now or time.time()
    hit = _CAND.get(sym)
    if hit is not None and (not fetch or hit["boundary"] >= _boundary(now)):
        return hit["df"], hit["payload"]
    if not fetch:
        return (hit["df"], hit["payload"]) if hit else (None, None)
    try:
        payload = F.candles(sym, "5m", limit=460)
    except Exception:
        return (hit["df"], hit["payload"]) if hit else (None, None)
    bars = payload.get("candles") or []
    if not bars:
        _CAND[sym] = {"boundary": _boundary(now), "df": None, "payload": payload}
        return None, payload
    complete = []
    for b in bars:
        # a 5-minute candle is complete only after its close plus a small feed grace
        if b["time"] + 300 + GRACE <= now:
            complete.append(b)
    if not complete:
        _CAND[sym] = {"boundary": _boundary(now), "df": None, "payload": payload}
        return None, payload
    df = pd.DataFrame(complete)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(M.IST)
    df = df.set_index("time")
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    _CAND[sym] = {"boundary": _boundary(now), "df": df, "payload": payload}
    return df, payload


def _session_of(df):
    if df is None or not len(df):
        return None
    return df.index[-1].date()


def _live_quote(sym, payload):
    row = {}
    try:
        with F.LOCK:
            row = dict(F.STATE["stocks"].get(sym) or {})
    except Exception:
        row = {}
    ltp = row.get("ltp") or (payload or {}).get("ltp")
    pct = row.get("pct")
    if pct is None:
        prev = (payload or {}).get("prev")
        if ltp and prev:
            pct = (ltp / prev - 1) * 100
    return ltp, pct, row


def _pivot(sym, session_date, price, atr):
    try:
        daily = B.load(sym, "1d")
        if daily is None or not len(daily):
            return None
        now = datetime.combine(session_date, dtime(9, 15), tzinfo=M.IST)
        lv = PV.levels_for(sym, "daily", daily=daily, now=now)
        if not lv.get("available"):
            return None
        levels = lv["levels"]
        if not price or not levels:
            return {"levels": levels, "nearest": None, "level": None, "distance": None, "distance_atr": None}
        nearest = min(levels, key=lambda k: abs(levels[k] - float(price)))
        d = float(price) - float(levels[nearest])
        return {"levels": levels, "nearest": nearest, "level": round(float(levels[nearest]), 2),
                "distance": round(d, 2), "distance_atr": round(d / float(atr), 2) if atr and np.isfinite(atr) else None}
    except Exception:
        return None


def _universe():
    """Current top-N leaders, de-duplicated, with a persisted snapshot fallback."""
    try:
        ranks = ML.rankings()
    except Exception:
        ranks = {"bull": [], "bear": []}
    if ranks.get("bull") or ranks.get("bear"):
        try:
            R.live_snapshot(ranks)
        except Exception:
            pass
        rows = R.select(ranks, TOP_N, source="live")
        return rows, {"source": "live", "stamp": F.STATE.get("time"), "bull": len(ranks.get("bull", [])),
                      "bear": len(ranks.get("bear", []))}
    snap = R.snapshot_asof(M.now_ist(), include_equal=True)
    if snap:
        rows = R.select(snap, TOP_N, source="snapshot")
        return rows, {"source": "snapshot", "stamp": snap.get("timestamp"), "bull": len(snap.get("bull", [])),
                      "bear": len(snap.get("bear", []))}
    return [], {"source": "none", "stamp": None, "bull": 0, "bear": 0}


# --------------------------------------------------------------------------- persistence
def _save():
    try:
        payload = {"date": str(STATE.get("date")), "session_date": str(STATE.get("session_date")),
                   "updated": STATE.get("updated"), "rows": STATE.get("rows", []),
                   "trades": STATE.get("trades", []), "universe": STATE.get("universe", {}),
                   "limitations": STATE.get("limitations", [])}
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, default=float))
        tmp.replace(STATE_PATH)
        tmp = TRADES_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(STATE.get("trades", []), default=float))
        tmp.replace(TRADES_PATH)
    except Exception:
        pass


def _archive(session_date):
    if not session_date:
        return
    try:
        HISTORY.mkdir(parents=True, exist_ok=True)
        p = HISTORY / f"{session_date}.json"
        p.write_text(json.dumps({"date": str(session_date), "rows": STATE.get("rows", []),
                                 "trades": STATE.get("trades", [])}, default=float))
    except Exception:
        pass


# --------------------------------------------------------------------------- tick
def tick(force=False):
    """Process new completed candles.  Idempotent: events and trades de-duplicate.

    The tick never blocks a request thread: if the background loop is already
    fetching, callers simply get the last published state and poll again.
    """
    now_ts = time.time()
    if not LOCK.acquire(blocking=False):
        return STATE
    try:
        if not force and now_ts - LAST["tick"] < 8:
            return STATE
        LAST["tick"] = now_ts
        try:
            _tick(now_ts)
        except Exception as e:
            STATE["error"] = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        return STATE
    finally:
        LOCK.release()


def _tick(now_ts):
    global _LAST_SESSION
    today = M.now_ist().date()
    rows_universe, uni = _universe()
    # The session comes from the candle data; during the session it must be today.
    # After the close (and on a holiday) show the most recent completed session.
    dates = [v["df"].index[-1].date() for v in _CAND.values() if v.get("df") is not None and len(v["df"])]
    session_date = max(dates) if dates else today
    if (M.is_active() or M.is_open()) and today >= session_date:
        session_date = today
    if STATE.get("session_date") != session_date:
        if STATE.get("session_date"):
            _archive(STATE.get("session_date"))
        _PRECOMP.clear(); _SESS.clear(); _TRADES.clear(); _ROW_CACHE.clear(); _CAND.clear()
        STATE.update(session_date=session_date, rows=[], trades=[], error=None)
        _LAST_SESSION = session_date
    STATE["date"] = str(today)
    STATE["universe"] = {"bull": sum(1 for r in rows_universe if r["direction"] == "bull"),
                         "bear": sum(1 for r in rows_universe if r["direction"] == "bear"),
                         "total": len(rows_universe), **uni}
    market = M.market_status()
    STATE["market"] = {"status": market, "open": M.is_open(), "active": M.is_active(),
                       "now": int(now_ts), "ist": M.now_ist().isoformat(timespec="seconds")}
    STATE["limitations"] = [
        "Live leaders come from the existing Smart Money ranking; no second ranking algorithm is used.",
        "Only completed 5-minute candles are evaluated. The forming candle is never used for a signal.",
        "Entries are next-candle open, simulated with the existing cost/slippage convention. No order is placed.",
    ]
    if not rows_universe:
        STATE["rows"], STATE["trades"] = [], []
        STATE["error"] = "No leader rankings or snapshot available yet; the Smart Money feed may still be warming up."
        return
    STATE["error"] = None

    session_complete = now_ts >= datetime.combine(session_date, dtime(15, 30), tzinfo=M.IST).timestamp()
    out_rows = []
    budget = FETCH_PER_TICK
    for u in rows_universe:
        sym, direction = u["sym"], u["direction"]
        key = (session_date, sym, direction)
        fetch = budget > 0 and _needs_fetch(sym, now_ts)
        if fetch:
            budget -= 1
        df, payload = _candles(sym, fetch=fetch, now=now_ts)
        if df is None or not len(df) or df.index[-1].date() < session_date:
            # No completed candle for this session yet (before 09:20, or a
            # stale feed).  It is waiting, not invalidated, until the session
            # is over; a missing opening range never fabricates a setup.
            waiting = not session_complete
            code = "OPENING_RANGE_PENDING" if waiting else "OPENING_RANGE_MISSING"
            ltp0, pct0, live0 = _live_quote(sym, payload)
            row = {"symbol": sym, "direction": direction, "leader_rank": u.get("rank"),
                   "state": "WAITING_FOR_IMPULSE" if waiting else "INVALIDATED",
                   "reason_code": code, "reason_text": S.human(code),
                   "opening_condition": "PENDING" if waiting else "MISSING",
                   "opening_high": None, "opening_low": None, "opening_candle_time": None,
                   "checks": {"opening": "PENDING" if waiting else "MISSING", "impulse": "WAITING",
                              "pullback": "NONE", "volume": "WAITING", "breakout": "WAITING",
                              "entry": "—", "exit": "—"},
                   "levels": {}, "events": [], "trade": None, "session_date": str(session_date),
                   "ltp": round(float(ltp0), 2) if ltp0 else None,
                   "pct": round(float(pct0), 2) if pct0 is not None else None,
                   "sector": live0.get("sector") or "", "live": M.is_active() and not session_complete}
            out_rows.append(row)
            continue
        try:
            precomp = _PRECOMP.get(key)
            if precomp is None or len(precomp.get("c", ())) != len(df):
                precomp = S.prepare(df, CFG, direction)
                _PRECOMP[key] = precomp
            ltp, pct, live_row = _live_quote(sym, payload)
            price = ltp or float(df["close"].iloc[-1])
            atr = float(precomp["atr14"][-1]) if len(precomp["atr14"]) else None
            pivot = _pivot(sym, session_date, price, atr)
            r = S.evaluate(df, CFG, direction, session_date, symbol=sym, leader_rank=u.get("rank"),
                           pivot=pivot, session_complete=session_complete, precomp=precomp)
            r.update(ltp=round(float(price), 2) if price else None,
                     pct=round(float(pct), 2) if pct is not None else None,
                     sector=(live_row.get("sector") or ""), live=(M.is_active() and not session_complete))
            _ROW_CACHE[key] = r
            if r.get("trade"):
                _TRADES[r["trade"]["trade_id"]] = r["trade"]
            EVENTS.append(r.get("events", []))
            out_rows.append(r)
        except Exception as e:
            out_rows.append({"symbol": sym, "direction": direction, "leader_rank": u.get("rank"),
                             "state": "ERROR", "reason_code": "ENGINE_ERROR", "reason_text": str(e),
                             "checks": {}, "levels": {}, "events": [], "trade": None,
                             "session_date": str(session_date), "ltp": None, "pct": None})
    # keep an open simulated position on screen even if it drops out of today's leaders
    present = {(r.get("symbol"), r.get("direction")) for r in out_rows}
    for t in _TRADES.values():
        if t.get("status") != "CLOSED" and (t.get("symbol"), t.get("direction")) not in present:
            cached = _ROW_CACHE.get((session_date, t.get("symbol"), t.get("direction")))
            if cached:
                out_rows.append(cached)
    STATE["rows"] = sorted(out_rows, key=lambda r: (str(r.get("state")), r.get("leader_rank") or 999, r.get("symbol")))
    STATE["trades"] = sorted(_TRADES.values(), key=lambda t: t.get("entry_time", 0))
    STATE["updated"] = M.now_ist().isoformat(timespec="seconds")
    _save()


# --------------------------------------------------------------------------- payload
def _sections(rows):
    def has(r, *states):
        return r.get("state") in states

    return {
        "active": [r for r in rows if has(r, "WAITING_FOR_IMPULSE", "IMPULSE_DETECTED", "PULLBACK_DETECTED", "PULLBACK_CONFIRMED")],
        "breakout": [r for r in rows if has(r, "BREAKOUT_CONFIRMED")],
        "pending": [r for r in rows if has(r, "ENTRY_PENDING")],
        "open": [r for r in rows if has(r, "POSITION_OPEN")],
        "invalidated": [r for r in rows if has(r, "INVALIDATED")],
        "completed": [r for r in rows if has(r, "COMPLETED")],
    }


def payload():
    tick()
    # Best-effort snapshot: a long fetch holds LOCK, but the screen should still
    # render the last published state instead of waiting for Yahoo.
    got = LOCK.acquire(timeout=0.4)
    try:
        rows = list(STATE.get("rows", []))
        trades = list(STATE.get("trades", []))
        secs = _sections(rows)
        counts = {k: len(v) for k, v in secs.items()}
        counts["trades"] = len([t for t in trades if t.get("status") != "CLOSED"])
        counts["done"] = len([t for t in trades if t.get("status") == "CLOSED"])
        return {
            "date": STATE.get("date"), "session_date": str(STATE.get("session_date")),
            "updated": STATE.get("updated"), "market": STATE.get("market"), "universe": STATE.get("universe"),
            "counts": counts, "rows": rows, "sections": secs, "trades": trades,
            "events": EVENTS.rows(limit=300, session_date=STATE.get("session_date")),
            "limitations": STATE.get("limitations", []), "error": STATE.get("error"),
            "config": CFG.to_dict(), "exits": EXITS, "strategy": "orh_pb",
            "name": "Vishal's Strategy Live", "top_n": TOP_N,
        }
    finally:
        if got:
            LOCK.release()


def events(limit=300):
    return {"events": EVENTS.rows(limit=limit, session_date=STATE.get("session_date")),
            "session_date": str(STATE.get("session_date"))}


def reset():
    """Clear today's in-memory state (used by tests and a manual reset)."""
    with LOCK:
        _PRECOMP.clear(); _SESS.clear(); _TRADES.clear(); _ROW_CACHE.clear(); _CAND.clear()
        STATE.update(date=None, session_date=None, rows=[], trades=[], updated=None, error=None)
        LAST["tick"] = 0.0
        EVENTS.clear()


# --------------------------------------------------------------------------- chart / lab bridge
def trades_for(sym, exit_mode=None, tf="5m", start=None, end=None):
    """Trades + annotations for the existing chart modal.

    The response keeps the chart's expected fields (``p_in``, ``stop``, ``t_in``,
    ``R`` …) and adds ``orh``, ``markers`` and ``lines`` for the additive
    overlay branch in ``web/smart.html``.
    """
    from . import backtest as BT

    sym = str(sym or "").upper()
    cfg = CFG.with_(exit_mode=exit_mode) if exit_mode in EXITS else CFG
    # The user explicitly opened this chart: allow a one-symbol 5m backfill if
    # the Lab cache does not have it yet.  No other symbol is fetched.
    rep = BT.run(symbols=[sym], start=start, end=end, cfg=cfg, universe="all",
                 allow_download=True, save=False, name="chart")
    raw = rep.get("trades", [])
    trades = []
    for t in raw:
        trades.append({**t, "t_in": t["entry_time"], "t_out": t["exit_time"],
                       "p_in": t["entry_price"], "p_out": t["exit_price"],
                       "stop": t["initial_stop"], "target": None, "R": t["net_r"],
                       "status": t["status"], "reason": t["exit_text"]})
    closed = [t for t in trades if t["status"] == "CLOSED"]
    rs = [t["R"] for t in closed]
    summary = {"n": len(closed), "win": round(100 * float(np.mean([x > 0 for x in rs])), 1) if rs else None,
               "avgR": round(float(np.mean(rs)), 3) if rs else None,
               "totR": round(float(np.sum(rs)), 1) if rs else 0}
    markers, lines = [], []
    for t in trades:
        side = t["side"]
        pos = "belowBar" if side > 0 else "aboveBar"
        opos = "aboveBar" if side > 0 else "belowBar"
        markers.append({"time": t["breakout_time"], "position": pos, "color": "#7c3aed", "shape": "circle", "text": "BO"})
        markers.append({"time": t["t_in"], "position": pos, "color": "#2563eb",
                        "shape": "arrowUp" if side > 0 else "arrowDown", "text": "ENTRY"})
        if t["status"] == "CLOSED" and t["t_out"]:
            markers.append({"time": t["t_out"], "position": opos, "color": "#22a05a" if t["R"] > 0 else "#dc3f54",
                            "shape": "circle", "text": ("+" if t["R"] > 0 else "") + f"{t['R']:.2f}R"})
        lo = t["breakout_time"] - 1800
        hi = t["t_out"] or t["t_in"]
        if t.get("opening_extreme"):
            lines.append({"price": t["opening_extreme"], "from_t": lo, "to_t": hi, "color": "#64748b",
                          "dash": [3, 3], "label": "Opening extreme"})
        if t.get("breakout_level"):
            lines.append({"price": t["breakout_level"], "from_t": lo, "to_t": hi, "color": "#7c3aed",
                          "dash": [5, 3], "label": "Pullback breakout level"})
        if t.get("initial_stop"):
            lines.append({"price": t["initial_stop"], "from_t": t["t_in"], "to_t": hi, "color": "#dc3f54",
                          "dash": [2, 3], "label": "Initial stop"})
    return {"sym": sym, "tf": tf, "strat": "orh_pb", "exit": cfg.exit_mode, "candidate": False,
            "orh": True, "cost_pct": round(float(BT.cost_frac(sym)) * 100, 3),
            "trades": trades, "summary": summary, "markers": markers, "lines": lines,
            "coverage": rep.get("coverage"), "limitations": rep.get("limitations", [])}


def summary():
    p = payload()
    return {"name": "Vishal's Strategy — ORH Pullback Breakout", "list": ["orh_pb"],
            "exits": EXITS, "config": CFG.to_dict(), "live": p}


def run(log=print):
    """Background loop.  Reads the shared caches; no second data connection."""
    while True:
        try:
            tick()
        except Exception as e:
            log(f"vishal loop error: {e}\n{traceback.format_exc()}")
        time.sleep(20 if M.is_active() else 120)
