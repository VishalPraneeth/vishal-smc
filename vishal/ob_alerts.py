"""Live order-block touch monitor for the Smart Money top-20 leaders.

The monitor is deliberately separate from the live strategy and the Smart
Money ranking itself:

* rankings come from ``leaders.service.rankings`` (the existing live formula);
* order-block zones come from the existing ``sm.structure`` + ``sm.smc``
  implementation (no second detector);
* notification dispatch goes through the existing idempotent ``EventLog`` and
  pluggable ``Notifier`` seam.

Lifecycle per direction-aligned OB (bullish OB for a top-20 bull leader,
bearish OB for a top-20 bear leader):

    OB_TOUCHED            first subsequent 5m candle intersecting the zone
                          (a wick qualifies; a gap through the zone counts)
    OB_FULLY_MITIGATED    price reaches the far boundary of the zone
    OB_INVALIDATED        a completed 5m candle closes beyond the far boundary

Only ``OB_TOUCHED`` pages by default, once per OB on its first touch.  The
other transitions are persisted internally and can be enabled by configuration.
The OB formation candle is never eligible.  State and event keys are stable and
JSON-backed so a restart cannot duplicate an alert.
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from pathlib import Path

import pandas as pd

from leaders import service as ML
from sm import feed as F
from sm import market as M
from sm import smc
from sm import structure as ST

from . import rankings as R
from .events import EventLog
from .notify import build_notifier, load_env_file

TOP_N = 20
GRACE = 5                    # seconds after a 5m boundary before a bar is complete
FETCH_PER_TICK = 12          # spread Yahoo pulls over ticks (same budget idea as live.py)
DATA = M.DATA / "vishal"
STATE_PATH = DATA / "ob_state.json"
EVENTS_PATH = DATA / "ob_events.json"
SESSION_OPEN_MIN = 9 * 60 + 15      # 09:15 IST
SESSION_CLOSE_MIN = 15 * 60 + 30    # 15:30 IST


def _iso(ts):
    return pd.Timestamp(ts).isoformat()


def _epoch(ts):
    return int(pd.Timestamp(ts).timestamp())


def _in_session(ts):
    t = pd.Timestamp(ts)
    m = t.hour * 60 + t.minute
    return SESSION_OPEN_MIN <= m < SESSION_CLOSE_MIN


def ob_id(sym, ob):
    """Stable identifier for one OB zone, independent of feed refreshes."""
    return "{sym}:{d}:{origin}:{formed}:{lo:.4f}:{hi:.4f}".format(
        sym=str(sym).upper(), d=int(ob["dir"]),
        origin=_epoch(ob["time"]), formed=_epoch(ob["formed"]),
        lo=float(ob["lo"]), hi=float(ob["hi"]))


def notify_events_from_env(env=None):
    if env is None:
        load_env_file()
        env = os.environ
    raw = str(env.get("OB_ALERT_EVENTS") or "OB_TOUCHED")
    return tuple(x.strip().upper() for x in raw.split(",") if x.strip())


def _touches(ob, bar_open, bar_high, bar_low, prev_close):
    """First range intersection, including a gap from outside into/across the zone."""
    lo, hi = float(ob["lo"]), float(ob["hi"])
    if bar_low <= hi and bar_high >= lo:
        return True
    if prev_close is not None:
        if prev_close > hi and bar_open <= hi:
            return True
        if prev_close < lo and bar_open >= lo:
            return True
    return False


def _fully_mitigated(ob, bar_open, bar_high, bar_low, prev_close):
    """Price reaches the far boundary: lower for bull OB, upper for bear OB."""
    lo, hi = float(ob["lo"]), float(ob["hi"])
    if int(ob["dir"]) > 0:
        if bar_low <= lo:
            return True
        if prev_close is not None and min(prev_close, bar_open) <= lo <= max(prev_close, bar_open):
            return True
    else:
        if bar_high >= hi:
            return True
        if prev_close is not None and min(prev_close, bar_open) <= hi <= max(prev_close, bar_open):
            return True
    return False


def _invalidated(ob, bar_close):
    """A completed candle closes strictly beyond the far boundary."""
    lo, hi = float(ob["lo"]), float(ob["hi"])
    return bar_close < lo if int(ob["dir"]) > 0 else bar_close > hi


class OBMonitor:
    """Idempotent top-20 OB lifecycle monitor.

    All I/O seams (ranking, bars, clock, market status, detector, notifier)
    are injectable so tests never touch the network.
    """

    def __init__(self, state_path=None, event_log=None, notifier=None, top_n=TOP_N,
                 rank_provider=None, bars_provider=None, ob_detector=None, clock=None,
                 market_status=None, notify_events=None, fetch_per_tick=FETCH_PER_TICK):
        self.state_path = Path(state_path) if state_path else STATE_PATH
        self.top_n = int(top_n)
        self.rank_provider = rank_provider or ML.rankings
        self.bars_provider = bars_provider
        self.ob_detector = ob_detector or self._detect_obs
        self.clock = clock or M.now_ist
        self.market_status = market_status or M.market_status
        self.notify_events = {str(x).upper() for x in (notify_events or notify_events_from_env())}
        self.fetch_per_tick = fetch_per_tick
        if event_log is None:
            ev_path = self.state_path.with_name("ob_events.json") if state_path else EVENTS_PATH
            event_log = EventLog(ev_path, notifier=notifier or build_notifier())
        self.event_log = event_log
        self.lock = threading.RLock()
        self._bars_cache = {}
        self._state = self._load_state()

    # ------------------------------------------------------------------ persistence
    def _load_state(self):
        try:
            data = json.loads(self.state_path.read_text())
            if isinstance(data, dict) and isinstance(data.get("symbols"), dict):
                return data
        except Exception:
            pass
        return {"version": 1, "symbols": {}}

    def _save_state(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(self._state, default=float))
        tmp.replace(self.state_path)

    # ------------------------------------------------------------------ data seams
    def _detect_obs(self, sym, df):
        if df is None or len(df) < 10:
            return []
        a = ST.analyse(df)
        ev = a.get("events")
        if ev is None or not len(ev):
            return []
        return smc.order_blocks(a["df"], ev)

    def _default_bars(self, sym, now_ts):
        payload = F.candles(sym, "5m", limit=460)
        bars = (payload or {}).get("candles") or []
        complete = [b for b in bars if b["time"] + 300 + GRACE <= now_ts]
        if not complete:
            return None, payload
        df = pd.DataFrame(complete)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(M.IST)
        df = df.set_index("time")
        df["volume"] = pd.to_numeric(df.get("volume", 0), errors="coerce").fillna(0)
        df = df[~df.index.duplicated(keep="last")].sort_index()
        return df, payload

    def _bars_for(self, sym, now_ts, boundary, budget):
        if self.bars_provider is not None:
            try:
                return self.bars_provider(sym, now_ts)
            except Exception:
                return None, None
        hit = self._bars_cache.get(sym)
        if hit and hit["boundary"] == boundary:
            return hit["df"], hit["payload"]
        # Do not cache a fetch made before the just-closed candle is complete.
        if now_ts % 300 < GRACE:
            return None, None
        if self.fetch_per_tick is not None and budget["left"] <= 0:
            return None, None
        if self.fetch_per_tick is not None:
            budget["left"] -= 1
        try:
            df, payload = self._default_bars(sym, now_ts)
        except Exception:
            return None, None
        self._bars_cache[sym] = {"boundary": boundary, "df": df, "payload": payload}
        return df, payload

    def _rows(self):
        ranks = self.rank_provider() or {}
        rows = R.select(ranks, self.top_n, source="live")
        totals = {side: len((ranks or {}).get(side, [])) for side in ("bull", "bear")}
        out = []
        for r in rows:
            row = dict(r)
            row["rank_total"] = totals.get(row.get("direction"))
            out.append(row)
        return out

    # ------------------------------------------------------------------ lifecycle
    def _advance(self, state, ob, df, i, prev_close):
        """Advance one OB through bar ``i``; returns lifecycle event types."""
        if state.get("invalidated_at"):
            return []
        row = df.iloc[i]
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        ts = df.index[i]
        ts_epoch = _epoch(ts)
        ts_iso = _iso(ts)
        made = []
        if state.get("touched_at") is None and _touches(ob, o, h, l, prev_close):
            state["touched_at"] = ts_iso
            state["touched_bar"] = {"time": ts_epoch, "open": o, "high": h, "low": l, "close": c}
            made.append("OB_TOUCHED")
        if state.get("fully_mitigated_at") is None and _fully_mitigated(ob, o, h, l, prev_close):
            state["fully_mitigated_at"] = ts_iso
            state["fully_mitigated_bar_time"] = ts_epoch
            made.append("OB_FULLY_MITIGATED")
        if state.get("invalidated_at") is None and _invalidated(ob, c):
            state["invalidated_at"] = ts_iso
            state["invalidated_bar_time"] = ts_epoch
            made.append("OB_INVALIDATED")
        return made

    def _event(self, sym, side, row, ob, key, etype, df, i, notify):
        ts = df.index[i]
        b = df.iloc[i]
        return {
            "event_key": f"{key}:{etype}",
            "event_type": etype,
            "time": _epoch(ts),
            "session_date": str(ts.date()),
            "symbol": sym,
            "direction": side,
            "rank": int(row["rank"]) if row.get("rank") is not None else None,
            "rank_total": row.get("rank_total"),
            "rank_source": "live",
            "disp": row.get("disp"),
            "from_open": row.get("from_open"),
            "ltp": row.get("ltp") if row.get("ltp") is not None else float(b["close"]),
            "ob_id": key,
            "ob_dir": "bull" if int(ob["dir"]) > 0 else "bear",
            "ob_lo": float(ob["lo"]),
            "ob_hi": float(ob["hi"]),
            "ob_origin_time": _iso(ob["time"]),
            "ob_formed_time": _iso(ob["formed"]),
            "candle_time": _iso(ts),
            "candle_open": float(b["open"]),
            "candle_high": float(b["high"]),
            "candle_low": float(b["low"]),
            "candle_close": float(b["close"]),
            "notify": bool(notify),
        }

    def _process_symbol(self, sym, side, row, df, now_dt):
        if df is None or not len(df):
            return [], False
        df = df[~df.index.duplicated(keep="last")].sort_index()
        epochs = [_epoch(t) for t in df.index]
        ns = f"{sym}:{side}"
        sym_state = self._state["symbols"].get(ns)
        dirty = False
        if sym_state is None:
            sym_state = {"last_bar": None, "obs": {}}
            self._state["symbols"][ns] = sym_state
            dirty = True
        last_cursor = sym_state.get("last_bar")
        new_idx = list(range(len(df))) if last_cursor is None else [
            i for i, e in enumerate(epochs) if e > int(last_cursor)]
        if not new_idx:
            return [], dirty

        # Notification-worthy bars: the newest completed bar on cold start, all
        # new bars after a normal 5-minute gap, or only the newest bar after a
        # larger gap (missed bars update lifecycle state silently).
        if last_cursor is None:
            live_idx = [new_idx[-1]]
        else:
            gap = epochs[new_idx[0]] - int(last_cursor)
            live_idx = list(new_idx) if gap <= 300 else [new_idx[-1]]
        live_ts = {epochs[i] for i in live_idx
                   if df.index[i].date() == now_dt.date() and _in_session(df.index[i])}
        live_values = set(live_ts)
        seed_cutoff = max((e for e in epochs if e not in live_values), default=None)

        want_dir = 1 if side == "bull" else -1
        obs = [ob for ob in (self.ob_detector(sym, df) or [])
               if int(ob.get("dir", 0)) == want_dir]
        obs_state = sym_state.setdefault("obs", {})
        emitted = []
        for ob in obs:
            key = ob_id(sym, ob)
            st = obs_state.get(key)
            formed_ts = _epoch(ob["formed"])
            if st is None:
                st = {
                    "ob_id": key,
                    "dir": int(ob["dir"]),
                    "lo": float(ob["lo"]),
                    "hi": float(ob["hi"]),
                    "origin_time": _iso(ob["time"]),
                    "formed_time": _iso(ob["formed"]),
                    "touched_at": None,
                    "fully_mitigated_at": None,
                    "invalidated_at": None,
                    "last_bar": formed_ts,
                }
                obs_state[key] = st
                dirty = True
                cutoff = seed_cutoff if seed_cutoff is not None else formed_ts
                for i, e in enumerate(epochs):
                    if formed_ts < e <= cutoff:
                        prev = float(df["close"].iloc[i - 1]) if i > 0 else None
                        self._advance(st, ob, df, i, prev)
                st["last_bar"] = max(formed_ts, cutoff)
                dirty = True
            start_after = int(st.get("last_bar") or formed_ts)
            for i, e in enumerate(epochs):
                if e <= start_after:
                    continue
                prev = float(df["close"].iloc[i - 1]) if i > 0 else None
                types = self._advance(st, ob, df, i, prev)
                st["last_bar"] = e
                dirty = True
                if e in live_ts:
                    for etype in types:
                        emitted.append(self._event(
                            sym, side, row, ob, key, etype, df, i,
                            notify=(etype in self.notify_events)))
        if last_cursor is None or epochs[-1] > int(last_cursor):
            sym_state["last_bar"] = epochs[-1]
            dirty = True
        return emitted, dirty

    def _session_open_for_tick(self, now_dt):
        if self.market_status(now_dt) == "open":
            return True
        # The 15:25-15:30 candle only completes at 15:30 plus feed grace;
        # allow a short post-close window to process that final in-session bar.
        if (now_dt.hour * 60 + now_dt.minute == SESSION_CLOSE_MIN
                and now_dt.second < 60 and M.is_trading_day(now_dt.date())):
            return True
        return False

    # ------------------------------------------------------------------ tick
    def tick(self, now_ts=None):
        """Process new completed 5m candles during NSE regular market hours."""
        with self.lock:
            now_dt = self.clock()
            if now_ts is None:
                now_ts = now_dt.timestamp()
            if not self._session_open_for_tick(now_dt):
                return {"status": "closed", "events": [], "errors": []}
            boundary = int(now_ts // 300)
            budget = {"left": self.fetch_per_tick}
            try:
                rows = self._rows()
            except Exception as e:
                return {"status": "error", "events": [], "errors": [f"rankings: {e}"]}
            emitted, errors, dirty = [], [], False
            for row in rows:
                sym = str(row.get("sym") or "").upper()
                side = row.get("direction")
                if not sym or side not in ("bull", "bear"):
                    continue
                try:
                    df, _ = self._bars_for(sym, now_ts, boundary, budget)
                    events, changed = self._process_symbol(sym, side, row, df, now_dt)
                    emitted.extend(events)
                    dirty = dirty or changed
                except Exception as e:
                    errors.append(f"{sym}: {type(e).__name__}: {e}")
            added = self.event_log.append(emitted)
            if dirty:
                self._save_state()
            return {"status": "ok", "events": added, "errors": errors}


def run(log=print):
    """Background loop: evaluate after every completed 5m candle while open."""
    monitor = OBMonitor(notify_events=notify_events_from_env())
    while True:
        try:
            if M.is_active():
                res = monitor.tick()
                if res.get("events"):
                    log(f"ob_alerts: {len(res['events'])} event(s) recorded")
                if res.get("errors"):
                    log(f"ob_alerts errors: {res['errors']}")
        except Exception as e:
            log(f"ob_alerts loop error: {e}\n{traceback.format_exc()}")
        time.sleep(10 if M.is_active() else 60)


if __name__ == "__main__":
    import sys
    if "--once" in sys.argv:
        print(json.dumps(OBMonitor().tick(), default=float))
    else:
        run()
