"""Market Leaders glue: existing Smart Money rankings + shared feed -> watchlist payloads.

The panel charts only need plain OHLCV, so they read ``sm.feed.candles`` (Yahoo's
5-minute history, cached) and ``sm.feed.live_bars`` (the current session rebuilt
from the one-minute spark feed the app already polls).  No new market-data
connection is opened and no second ranking algorithm exists.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from sm import feed as F
from sm import market as M
from sx import universe as U

from .watchlist import MAX_SLOTS, Watchlist

WATCH = Watchlist(M.DATA / "leaders.json")
LOCK = threading.RLock()
_LAST = {"rank": None}
STALE_AFTER = 90          # seconds without a feed cycle before LIVE becomes STALE


def rankings():
    """The existing Smart Money ranks, in their own order (no re-scoring)."""
    with F.LOCK:
        rows = [dict(r) for r in F.STATE["stocks"].values()]
    rows = [r for r in rows if r.get("sym") and r.get("ltp") and r.get("bars") and r.get("pct") is not None]
    bull = sorted([r for r in rows if r.get("side") == "bull"], key=lambda r: r.get("rank", 10 ** 6))
    bear = sorted([r for r in rows if r.get("side") == "bear"], key=lambda r: r.get("rank", 10 ** 6))

    def pack(items):
        return [{"sym": r["sym"], "rank": r["rank"], "disp": r.get("disp"), "pct": r.get("pct"),
                 "from_open": r.get("from_open"), "ltp": r.get("ltp")} for r in items]

    return {"bull": pack(bull), "bear": pack(bear)}


def feed_age(now=None):
    """Seconds since the Smart Money feed last completed a cycle (None if cold)."""
    stamp = F.STATE.get("time")
    if not stamp:
        return None
    try:
        ts = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    now = now or datetime.now(timezone.utc)
    return max(0.0, (now - ts).total_seconds())


def freshness(active, age, live=True, max_age=STALE_AFTER, session_open=True):
    """LIVE only when the strict session is open and the feed is genuinely fresh.

    ``active`` is the wider 09:00–15:45 polling window; ``session_open`` is the
    strict 09:15–15:30 session.  During the pre/post buffers the feed may still
    poll, but the market is closed, so the page must say CLOSED rather than LIVE.
    """
    if not active or not session_open:
        return "closed"
    if not live or age is None or age > max_age:
        return "stale"
    return "live"


def reconcile(force=False):
    """Fold a new ranking cycle into the watchlist (at most once per feed cycle)."""
    ranks = rankings()
    stamp = F.STATE.get("time")
    with LOCK:
        WATCH.roll()
        # A cold start has no stock rows yet.  Keep the persisted watchlist
        # instead of treating "the feed has not run" as "the rankings are empty".
        if not F.STATE.get("stocks"):
            return ranks
        if force or stamp is None or stamp != _LAST["rank"]:
            WATCH.reconcile(ranks)
            _LAST["rank"] = stamp
    return ranks


def configure(**kw):
    with LOCK:
        WATCH.configure(**kw)
        _LAST["rank"] = None
    reconcile(force=True)


def pin(sym, pinned=True):
    with LOCK:
        ok = WATCH.pin(sym, pinned)
        if ok:
            _LAST["rank"] = None
    if ok:
        reconcile(force=True)
    return ok


def reset():
    with LOCK:
        WATCH.unpin_all()
        _LAST["rank"] = None
    reconcile(force=True)


def payload():
    ranks = reconcile()
    now = datetime.now(timezone.utc)
    age = feed_age(now)
    active = M.is_active()
    session_open = M.is_open()
    market = M.market_status()
    state = WATCH.snapshot()
    with F.LOCK:
        rows = dict(F.STATE["stocks"])
    totals = {side: len(ranks.get(side, [])) for side in ("bull", "bear")}
    slots = []

    for side in ("bull", "bear"):
        for idx, slot in enumerate(state["slots"][side]):
            sym = slot["sym"]
            row = (rows.get(sym) or {}) if sym else {}
            cls = (U.U["cls"].get(sym) or {}) if sym else {}
            quote = (F.GOT.get(sym + ".NS") or {}) if sym else {}
            quote_age = (time.time() - quote["time"]) if quote.get("time") else None
            live = bool(row.get("ltp")) and (quote_age is None or quote_age <= 180)
            status = freshness(active, age, live, session_open=session_open) if sym else ("closed" if not active else "empty")
            # A pinned stock that flipped side is still shown in its pinned
            # direction; its ranking badge only counts while it ranks there.
            rank = row.get("rank") if sym and row.get("side") == side else None
            slots.append({
                "dir": side, "idx": idx, "sym": sym, "pinned": bool(slot["pinned"]),
                "name": cls.get("name") or row.get("name") or sym,
                "sector": row.get("sector") or cls.get("industry") or cls.get("sector"),
                "ltp": row.get("ltp"), "pct": row.get("pct"), "disp": row.get("disp"),
                "from_open": row.get("from_open"), "rank": rank, "of": totals[side],
                "now_side": row.get("side"), "live": live, "status": status,
                "quote_age": round(quote_age, 1) if quote_age is not None else None,
            })

    return {
        "session": state["session"],
        "config": state["config"],
        "slots": slots,
        "counts": {"bull": sum(1 for s in slots if s["dir"] == "bull" and s["sym"]),
                   "bear": sum(1 for s in slots if s["dir"] == "bear" and s["sym"]),
                   "total": sum(1 for s in slots if s["sym"])},
        "ranked": totals,
        "market": {"status": market, "active": active, "now": int(now.timestamp()),
                   "feed": F.STATE.get("time"), "age": round(age, 1) if age is not None else None},
        "freshness": freshness(active, age, session_open=session_open),
        "updated": state["updated"],
        "max_slots": MAX_SLOTS,
    }


def candles(sym):
    sym = str(sym or "").upper()[:24]
    if not sym:
        raise ValueError("sym is required")
    data = dict(F.candles(sym, "5m"))
    data["market"] = {"status": M.market_status(), "active": M.is_active()}
    return data


def bars(symbols, since=0):
    syms = []
    for s in symbols:
        s = str(s or "").upper()[:24]
        if s and s not in syms:
            syms.append(s)
    out = {}
    for s in syms[:24]:
        try:
            rows = F.live_bars(s)
        except Exception:
            rows = []
        out[s] = [r for r in rows if r["time"] >= since]
    return {"bars": out, "now": int(time.time()), "active": M.is_active(),
            "market": M.market_status()}
