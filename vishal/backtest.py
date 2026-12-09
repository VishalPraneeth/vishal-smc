"""Historical backtest adapter for ORH_PB.

The existing Lab engine is built around daily bars and a strategy function that
returns ``(signal, stop)`` arrays.  ORH_PB needs a session state machine and
next-open execution, so this module is a thin intraday adapter around the same
data, cost and reporting conventions rather than a second engine.

Run it from the command line::

    .venv/Scripts/python -m vishal.backtest

or through ``/api/vishal/backtest``.  It reports date coverage explicitly and
never fabricates a trade when the 5m data or the point-in-time ranking is
missing.
"""
from __future__ import annotations

import json
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from lab import bars as B
from lab.engine import cost_frac
from sm import market as M
from sx import pivots as PV

from . import session as S
from . import rankings as R
from .config import EXPERIMENTS, ORHConfig, experiment_config, exit_mult

OUT = M.DATA / "vishal" / "backtests"
BACKTEST_NAME = "Vishal's Strategy — ORH Pullback Breakout"
RANK_BUCKETS = ((1, 5), (6, 10), (11, 15), (16, 20))


# --------------------------------------------------------------------------- data
def available_symbols():
    root = B.ROOT / "5m"
    if not root.exists():
        return []
    return sorted(p.stem for p in root.glob("*.pkl") if p.stem not in B.INDICES)


def candidate_symbols(allow_download=False):
    """Cached 5m symbols, or the local F&O list when the cache is empty and a
    download was explicitly allowed.  Nothing is fetched here."""
    syms = available_symbols()
    if syms or not allow_download:
        return syms
    try:
        meta = json.loads((M.DATA / "fno_meta.json").read_text())
        syms = sorted(k for k in meta if k not in B.INDICES)
    except Exception:
        try:
            from sm import feed as F
            syms = sorted(s for s in F.fno_list() if s not in B.INDICES)
        except Exception:
            syms = []
    return syms


def _load(sym, tf="5m", allow_download=False):
    df = B.load(sym, tf)
    if df is None and allow_download:
        try:
            df = B.download(sym, tf)
            B.save(sym, tf, df)
        except Exception:
            return None
    return df


def _session_map(df):
    if df is None or not len(df):
        return {}
    idx = df.index.tz_convert(M.IST) if df.index.tz is not None else df.index
    out = {}
    for d in np.unique(np.array([x.date() for x in idx])):
        part = df[np.array([x.date() for x in idx]) == d]
        out[d] = part
    return out


def _prev_ranges(df, daily=None):
    """symbol -> {session_date: previous session's high-low range}."""
    out = {}
    if daily is not None and len(daily):
        d = daily.copy()
        idx = d.index.tz_convert(M.IST) if d.index.tz is not None else d.index
        d["_d"] = [x.date() for x in idx]
        g = d.groupby("_d").agg(h=("high", "max"), l=("low", "min")).sort_index()
        dates = list(g.index)
        for i in range(1, len(dates)):
            out[dates[i]] = float(g["h"].iloc[i - 1] - g["l"].iloc[i - 1])
        # a session with no daily bar still gets the last known range
        last = None
        for dd in dates:
            if dd in out:
                last = out[dd]
            elif last is not None:
                out[dd] = last
        return out
    if df is None or not len(df):
        return out
    idx = df.index.tz_convert(M.IST) if df.index.tz is not None else df.index
    g = df.groupby([x.date() for x in idx]).agg(h=("high", "max"), l=("low", "min")).sort_index()
    dates = list(g.index)
    for i in range(1, len(dates)):
        out[dates[i]] = float(g["h"].iloc[i - 1] - g["l"].iloc[i - 1])
    return out


def _sector_map():
    try:
        cls = json.loads((M.DATA / "classification.json").read_text())
        return {s: (v or {}).get("sector") or (v or {}).get("industry") or "Other" for s, v in cls.items()}
    except Exception:
        return {}


def _bucket_rank(r):
    if r is None:
        return "All / unranked"
    for lo, hi in RANK_BUCKETS:
        if lo <= int(r) <= hi:
            return f"{lo}-{hi}"
    return "21+"


def _time_bucket(ts):
    t = datetime.fromtimestamp(int(ts), M.IST)
    m = t.hour * 60 + t.minute
    for lo, hi, label in ((555, 615, "09:15-10:15"), (615, 675, "10:15-11:15"),
                          (675, 735, "11:15-12:15"), (735, 840, "12:15-14:00"), (840, 930, "14:00-15:30")):
        if lo <= m < hi:
            return label
    return "outside"


def _vol_bucket(x):
    if x is None:
        return "Unknown"
    for hi, label in ((0.4, "< 0.4% ATR"), (0.8, "0.4-0.8% ATR"), (1.5, "0.8-1.5% ATR"), (99, "> 1.5% ATR")):
        if x < hi:
            return label
    return "> 1.5% ATR"


# --------------------------------------------------------------------------- metrics
def _summary(trades):
    n = len(trades)
    if not n:
        return {"n": 0, "win_rate": None, "net_pnl": 0.0, "net_r": 0.0, "profit_factor": None,
                "expectancy_r": None, "avg_winner_r": None, "avg_loser_r": None, "max_dd_r": None,
                "avg_hold_min": None, "avg_mae_r": None, "avg_mfe_r": None, "mfe_captured": None,
                "return_3_pct": None, "return_5_pct": None, "trades_per_day": None, "max_consec_losses": None}
    net = np.array([t.get("net_pnl", 0.0) for t in trades], float)
    r = np.array([t.get("net_r", 0.0) for t in trades], float)
    wins, losses = net[net > 0], net[net <= 0]
    eq = np.cumsum(r)
    dd = eq - np.maximum.accumulate(eq) if len(eq) else np.array([0.0])
    r3 = [t["return_3"] for t in trades if t.get("return_3") is not None]
    r5 = [t["return_5"] for t in trades if t.get("return_5") is not None]
    mfe = [t["mfe_r"] for t in trades if t.get("mfe_r") is not None]
    mae = [t["mae_r"] for t in trades if t.get("mae_r") is not None]
    # Capture is aggregated across trades: of all the favourable excursion the
    # trades offered, how much the realised rules actually kept.  Averaging the
    # per-trade ratio would explode when a single trade had a tiny MFE.
    cap_mfe = sum(t["mfe_r"] for t in trades if (t.get("mfe_r") or 0) > 0)
    cap_net = sum(t.get("net_r", 0.0) for t in trades if (t.get("mfe_r") or 0) > 0)
    days = len({t.get("session_date") for t in trades})
    # longest losing run
    run = worst = 0
    for x in r:
        if x <= 0:
            run += 1
            worst = max(worst, run)
        else:
            run = 0
    pf = float(wins.sum() / abs(losses.sum())) if len(losses) and losses.sum() != 0 else None
    return {
        "n": n, "win_rate": round(float((r > 0).mean() * 100), 1),
        "net_pnl": round(float(net.sum()), 2), "net_r": round(float(r.sum()), 2),
        "profit_factor": round(pf, 2) if pf is not None else None,
        "expectancy_r": round(float(r.mean()), 3), "avg_winner_r": round(float(r[r > 0].mean()), 3) if (r > 0).any() else None,
        "avg_loser_r": round(float(r[r <= 0].mean()), 3) if (r <= 0).any() else None,
        "max_dd_r": round(float(dd.min()), 2), "avg_hold_min": round(float(np.mean([t.get("hold_minutes", 0) for t in trades])), 1),
        "avg_mae_r": round(float(np.mean(mae)), 3) if mae else None,
        "avg_mfe_r": round(float(np.mean(mfe)), 3) if mfe else None,
        "mfe_captured": round(float(cap_net / cap_mfe) * 100, 1) if cap_mfe > 0 else None,
        "return_3_pct": round(float(np.mean(r3)) * 100, 3) if r3 else None,
        "return_5_pct": round(float(np.mean(r5)) * 100, 3) if r5 else None,
        "trades_per_day": round(n / days, 2) if days else None,
        "max_consec_losses": int(worst),
    }


def _group(trades, key, label):
    buckets = {}
    for t in trades:
        buckets.setdefault(key(t), []).append(t)
    rows = [{"bucket": str(k), **{kk: vv for kk, vv in _summary(v).items() if kk in ("n", "win_rate", "net_r", "expectancy_r")}} for k, v in buckets.items()]
    return sorted(rows, key=lambda x: -x["n"])


def _breakdowns(trades, sectors):
    return {
        "direction": _group(trades, lambda t: "Bullish" if t.get("direction") == "bull" else "Bearish", "direction"),
        "symbol": sorted(_group(trades, lambda t: t.get("symbol"), "symbol"), key=lambda x: -x["n"])[:30],
        "leader_rank": _group(trades, lambda t: _bucket_rank(t.get("leader_rank")), "rank"),
        "sector": _group(trades, lambda t: sectors.get(t.get("symbol"), "Other"), "sector"),
        "entry_time": _group(trades, lambda t: _time_bucket(t.get("entry_time")), "time"),
        "month": _group(trades, lambda t: str(t.get("session_date"))[:7], "month"),
        "volatility": _group(trades, lambda t: _vol_bucket(t.get("atr_pct")), "volatility"),
    }


# --------------------------------------------------------------------------- universe helpers
def _rank_at(session_date, ts, frames, ranges, top_n):
    """The ranking the live screen would have shown when the signal candle closed.

    ``ts`` is the breakout candle's *start*; it completes ``tf_min`` later, so the
    complete-through boundary is ``ts + 300``.  Only bars starting before that
    boundary are used (the breakout candle itself is included, never the next).
    """
    rows = []
    asof = pd.Timestamp(int(ts) + 300, unit="s", tz="UTC").tz_convert(M.IST)
    for sym, df in frames.items():
        if df is None or not len(df):
            continue
        idx = df.index.tz_convert(M.IST) if df.index.tz is not None else df.index
        mask = np.array([x.date() == session_date for x in idx])
        if not mask.any():
            continue
        part = df.loc[mask]
        part = part[part.index < asof]
        if not len(part):
            continue
        opn, last = float(part["open"].iloc[0]), float(part["close"].iloc[-1])
        rng = ranges.get(sym) or 2.0
        fo = (last / opn - 1) * 100 if opn else 0.0
        rows.append({"sym": sym, "from_open": fo, "disp": fo / rng if rng else fo / 2.0})
    bull = sorted([r for r in rows if r["from_open"] > 0], key=lambda r: -r["disp"])
    bear = sorted([r for r in rows if r["from_open"] <= 0], key=lambda r: r["disp"])
    out = {}
    for i, r in enumerate(bull[:top_n]):
        out[r["sym"]] = ("bull", i + 1)
    for i, r in enumerate(bear[:top_n]):
        out[r["sym"]] = ("bear", i + 1)
    return out


def _coverage(frames, sessions):
    dates = sorted(sessions)
    bars = sum(len(df) for df in frames.values())
    return {"symbols": len(frames), "sessions": len(dates),
            "first_session": dates[0].isoformat() if dates else None,
            "last_session": dates[-1].isoformat() if dates else None,
            "bars": int(bars)}


# --------------------------------------------------------------------------- run
def run(symbols: Iterable[str] | None = None, start=None, end=None, cfg: ORHConfig | None = None,
        exit_mode=None, universe="auto", top_n=20, selection_time="09:20",
        allow_download=False, max_symbols=None, include_incomplete=False,
        name=None, save=True, base_cfg: ORHConfig | None = None) -> dict:
    cfg = cfg or base_cfg or ORHConfig()
    if exit_mode:
        cfg = cfg.with_(exit_mode=exit_mode, st_mult=exit_mult(exit_mode))
    cfg = cfg.with_(st_mult=exit_mult(cfg.exit_mode) if cfg.exit_mode in ("st2", "st25") else cfg.st_mult)
    today = M.now_ist().date()
    now = M.now_ist()

    syms = list(symbols) if symbols is not None else candidate_symbols(allow_download)
    syms = [s for s in syms if s not in B.INDICES]
    if max_symbols:
        syms = syms[:int(max_symbols)]
    frames, daily, missing = {}, {}, []
    for s in syms:
        df = _load(s, "5m", allow_download)
        if df is None or not len(df):
            missing.append(s)
            continue
        frames[s] = df
        try:
            daily[s] = _load(s, "1d", allow_download=False)
        except Exception:
            daily[s] = None

    all_sessions = set()
    for df in frames.values():
        idx = df.index.tz_convert(M.IST) if df.index.tz is not None else df.index
        all_sessions.update(x.date() for x in idx)
    lo = date.fromisoformat(start) if isinstance(start, str) else start
    hi = date.fromisoformat(end) if isinstance(end, str) else end
    sessions = sorted(d for d in all_sessions if (lo is None or d >= lo) and (hi is None or d <= hi))
    if not include_incomplete:
        sessions = [d for d in sessions if d < today or (d == today and now.time() >= dtime(15, 30))]
    session_set = set(sessions)

    ranges = {s: _prev_ranges(df, daily.get(s)) for s, df in frames.items()}
    sectors = _sector_map()
    precomp = {}
    trades, states, skipped = [], [], []

    def pc(sym, direction):
        key = (sym, direction, cfg.st_mult, cfg.volume_sma)
        if key not in precomp:
            precomp[key] = S.prepare(frames[sym], cfg, direction)
        return precomp[key]

    pv_cache = {}

    def pivot_for(sym, d):
        """Previous-session floor pivots, computed strictly before ``d``.

        Only used as context in the baseline; E8 makes proximity mandatory.  The
        evaluator measures the distance at the breakout candle itself.
        """
        key = (sym, d)
        if key not in pv_cache:
            dfd = daily.get(sym)
            if dfd is None or not len(dfd):
                pv_cache[key] = None          # never trigger a network fetch here
            else:
                try:
                    now = datetime.combine(d, dtime(9, 15), tzinfo=M.IST)
                    pv = PV.levels_for(sym, "daily", daily=dfd, now=now)
                    pv_cache[key] = {"levels": pv.get("levels")} if pv.get("available") else None
                except Exception:
                    pv_cache[key] = None
        return pv_cache[key]

    def evaluate(sym, direction, d, rank=None):
        try:
            return S.evaluate(frames[sym], cfg, direction, d, symbol=sym, leader_rank=rank,
                              pivot=pivot_for(sym, d), session_complete=True,
                              precomp=pc(sym, direction))
        except Exception as e:
            return {"symbol": sym, "session_date": str(d), "direction": direction, "state": "ERROR",
                    "reason_code": "ENGINE_ERROR", "reason_text": str(e), "trade": None, "events": []}

    snapshots_exist = bool(R.snapshots())
    for d in sessions:
        try:
            if universe in ("auto", "snapshot", "reconstruct"):
                rows, info = R.universe_for(d, source=("auto" if universe == "auto" else universe), top_n=top_n,
                                            bars_by_sym=frames, prev_ranges={s: ranges[s].get(d) for s in frames},
                                            selection_time=selection_time, allow_reconstruct=True)
                if not rows:
                    skipped.append({"session_date": str(d), "reason": info.get("note")})
                    continue
                for row in rows:
                    r = evaluate(row["sym"], row["direction"], d, row.get("rank"))
                    if r.get("trade"):
                        t = {**r["trade"], "leader_rank": row.get("rank"), "leader_side": row["direction"],
                             "sector": sectors.get(row["sym"], "Other")}
                        trades.append(t)
                    states.append(r)
            elif universe == "reconstruct_signal":
                candidates = []
                for sym in frames:
                    for direction in ("bull", "bear"):
                        r = evaluate(sym, direction, d)
                        states.append(r)
                        if r.get("trade"):
                            candidates.append(r)
                for r in candidates:
                    t = r["trade"]
                    boot = pd.Timestamp(int(t["breakout_time"]), unit="s", tz="UTC").astimezone(M.IST)
                    # the ranking uses bars up to the breakout candle's close
                    ranks = _rank_at(d, t["breakout_time"], frames, {s: ranges[s].get(d) for s in frames}, top_n)
                    side, rank = ranks.get(t["symbol"], (None, None))
                    if side == t["direction"] and rank:
                        trades.append({**t, "leader_rank": rank, "leader_side": side,
                                       "sector": sectors.get(t["symbol"], "Other")})
            elif universe == "all":
                for sym in frames:
                    for direction in ("bull", "bear"):
                        r = evaluate(sym, direction, d)
                        states.append(r)
                        if r.get("trade"):
                            trades.append({**r["trade"], "leader_rank": None, "leader_side": direction,
                                           "sector": sectors.get(sym, "Other")})
            else:
                skipped.append({"session_date": str(d), "reason": f"unknown universe {universe}"})
        except Exception as e:
            skipped.append({"session_date": str(d), "reason": f"{type(e).__name__}: {e}"})

    # one trade per symbol/session/direction, latest wins
    dedup = {}
    for t in trades:
        dedup[t["trade_id"]] = t
    trades = sorted(dedup.values(), key=lambda t: (t["session_date"], t["entry_time"]))

    # temporal out-of-sample split (no parameter fitting is performed here)
    trade_dates = sorted({t["session_date"] for t in trades})
    split = trade_dates[int(len(trade_dates) * 0.7)] if len(trade_dates) > 2 else None
    oos = [t for t in trades if split is None or t["session_date"] > split]
    ins = [t for t in trades if split is None or t["session_date"] <= split]

    # Walk-forward stability: no parameter is fitted here, so this reports how
    # the fixed rules behave across consecutive time folds rather than tuning
    # them.  Each fold is out-of-sample with respect to every earlier fold.
    walk_forward = []
    if len(trade_dates) >= 6:
        folds = 3
        size = max(1, len(trade_dates) // folds)
        for f in range(folds):
            a = f * size
            b = len(trade_dates) if f == folds - 1 else (f + 1) * size
            ds = set(trade_dates[a:b])
            part = [t for t in trades if t["session_date"] in ds]
            if part:
                walk_forward.append({"fold": f + 1, "from": min(ds), "to": max(ds),
                                     "metrics": _summary(part)})

    limitations = []
    if not snapshots_exist:
        limitations.append("No persisted leader snapshots exist. Historical selection used the existing Smart Money "
                           "formula reconstructed from 5m bars at or before the selection time; it is not the live "
                           "intraday ranking, and no future data was used.")
    if universe == "snapshot" and not snapshots_exist:
        limitations.append("Snapshot-only selection was requested but no snapshot exists, so no trades were produced.")
    if universe in ("auto", "snapshot", "reconstruct") and not snapshots_exist and len(frames) < 150:
        limitations.append(
            f"Only {len(frames)} symbols had 5-minute data in this run, so a reconstructed leader ranking is drawn "
            "from those symbols rather than the full F&O universe. Populate the 5m cache (or raise the symbol cap) "
            "for a faithful top-20 selection."
        )
    limitations += [
        "Yahoo's 5m history is roughly 60 days; the on-disk cache may extend it. Coverage is reported below.",
        "Results are per share, before position sizing. Costs use lab.engine.cost_frac (brokerage, STT, exchange, "
        "SEBI, stamp, GST and slippage).",
        "The ranking is reconstructed at 09:20 by default (auto/snapshot/reconstruct). The live screen monitors "
        "the current ranking continuously; use universe=reconstruct_signal for a breakout-time check.",
        "Entries are the next 5m candle's open. A missing next candle produces no fill. Same-candle stop and exit "
        "ambiguity is resolved in favour of the stop.",
        "This is a research measurement of fixed rules, not a claim of profitability.",
    ]
    report = {
        "name": name or BACKTEST_NAME, "built": M.now_ist().isoformat(timespec="seconds"),
        "strategy": "orh_pb", "config": cfg.to_dict(), "universe": universe, "top_n": top_n,
        "selection_time": selection_time,
        "coverage": _coverage(frames, session_set),
        "missing_symbols": missing[:100], "sessions_skipped": len(skipped), "skip_examples": skipped[:5],
        "metrics": _summary(trades), "is": _summary(ins), "oos": _summary(oos), "split_session": str(split) if split else None,
        "walk_forward": walk_forward,
        "breakdowns": _breakdowns(trades, sectors),
        "limitations": limitations,
        "trades": trades[:2000],
    }
    if save:
        save_report(report, name)
    return report


def save_report(report, name=None):
    OUT.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (name or report.get("name") or "orh_pb"))[:80]
    p = OUT / f"{safe}.json"
    p.write_text(json.dumps(report, default=float))
    latest = OUT / "latest.json"
    latest.write_text(json.dumps(report, default=float))
    return p


def latest_report():
    p = OUT / "latest.json"
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def experiments(symbols=None, start=None, end=None, base: ORHConfig | None = None,
                top_n=20, selection_time="09:20", max_symbols=None, allow_download=False):
    """E0 baseline + E1..E8, stored individually and as one comparison file."""
    out = {}
    for key, spec in EXPERIMENTS.items():
        cfg = experiment_config(key, base)
        rep = run(symbols=symbols, start=start, end=end, cfg=cfg, universe=spec.get("universe", "auto"),
                  top_n=top_n, selection_time=selection_time, max_symbols=max_symbols,
                  allow_download=allow_download, name=f"exp_{key}", save=True)
        out[key] = {"label": spec["label"], "config": cfg.to_dict(), "universe": spec.get("universe", "auto"),
                    "metrics": rep["metrics"], "coverage": rep["coverage"], "limitations": rep["limitations"]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "experiments.json").write_text(json.dumps({"built": M.now_ist().isoformat(timespec="seconds"), "results": out}, default=float))
    return out


if __name__ == "__main__":
    rep = run()
    print(json.dumps({"coverage": rep["coverage"], "metrics": rep["metrics"],
                      "sessions_skipped": rep["sessions_skipped"]}, indent=2, default=float))
