"""Forward paper harness for the frozen first-hour rally rule.

This is a *paper* recorder. It never places an order, never touches
``data/vishal/state.json`` or ``trades.json``, and does not import the live
service. It reads the daily-refreshed bar cache under ``data/bars`` and writes
only under ``data/vishal/forward``.

Frozen rule (rally-v1, frozen 2026-12-14, do not edit without a new version):
  first hour 09:15-10:15, all required:
      first-hour return      >= +1.0%   (10:15 close / 09:15 open - 1)
      efficiency ratio       >= 0.35    (|net| / sum|bar-to-bar close|)
      close position         >= 0.70    ((C - minL) / (maxH - minL))
  rally_high = highest high before the pullback (re-based while the rally extends)
  pullback: <= 3 candles, depth <= 0.50 x daily ATR(14, previous day),
            retrace <= 0.382 of (rally_high - first-hour low), opening low
            (0.1% tolerance) never broken
  confirmation: bullish candle, low >= pullback_low * 0.998
  breakout: close > rally_high, close > open, volume > 1.2 x prior-20 SMA,
            breakout bar between 10:15 and 11:00
  entry: next bar open.  stop: pullback low.  risk cap 4% of previous close.
  one trade per symbol-day.
  exits recorded both ways: shipped 2R / stop / 12:30, and hold to 15:25.

ATR is lagged by one session. The research backtest used the same-day daily ATR,
which is not known at 10:15; the forward recorder uses yesterday's ATR.

The 09:15 bar is repaired with the daily open: Yahoo's 5m endpoint truncates that
bar (opens after the auction, zero volume), which would bias the first-hour
return upward. On complete data the repair is a no-op.

CLI
  python -m vishal.rally_forward scan    [--date YYYY-MM-DD]
  python -m vishal.rally_forward resolve [--date YYYY-MM-DD]
  python -m vishal.rally_forward run     [--date YYYY-MM-DD]
  python -m vishal.rally_forward report
  python -m vishal.rally_forward verify  --date YYYY-MM-DD
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date as _date
from datetime import datetime, time as dtime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lab import bars as B  # noqa: E402
from lab.engine import cost_frac  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "vishal" / "forward"
SIGNALS = OUT / "signals.jsonl"
OUTCOMES = OUT / "outcomes.jsonl"
FREEZE = OUT / "freeze.json"
BARS = ROOT / "data" / "bars"

VERSION = "rally-v1"
FROZEN = {
    "first_hour_end": "10:15",
    "rally_ret_min": 0.010,
    "rally_er_min": 0.35,
    "rally_cpos_min": 0.70,
    "pullback_max_candles": 3,
    "pullback_max_depth_atr": 0.50,
    "pullback_max_retrace": 0.382,
    "volume_mult": 1.2,
    "volume_sma": 20,
    "opening_tolerance": 0.001,
    "entry_start": "10:15",
    "entry_end": "11:00",
    "entry_fill": "next_open",
    "stop": "pullback_low",
    "max_risk_pct": 4.0,
    "tp_r": 2.0,
    "time_barrier": "12:30",
    "session_end": "15:30",
    "atr": "daily ATR(14), lagged one session",
    "first_bar": "09:15 bar repaired with the daily open (Yahoo truncates it)",
    "one_trade_per_symbol_day": True,
}


def config_hash() -> str:
    return hashlib.sha256(json.dumps(FROZEN, sort_keys=True).encode()).hexdigest()[:16]


SEC = lambda t: t.hour * 3600 + t.minute * 60 + t.second  # noqa: E731
FH_END = 10 * 3600 + 15 * 60
ENTRY_START = 10 * 3600 + 15 * 60
ENTRY_END = 11 * 3600
BARRIER = 12 * 3600 + 30 * 60
SESSION_END = 15 * 3600 + 30 * 60


# --------------------------------------------------------------------------- data
_CACHE = {}
_DAILY = {}


def _frame(sym, tf):
    key = (sym, tf)
    if key in _CACHE:
        return _CACHE[key]
    df = B.load(sym, tf)
    if df is None or df.empty:
        _CACHE[key] = None
        return None
    idx = pd.to_datetime(df.index)
    idx = idx.tz_localize("Asia/Kolkata") if idx.tz is None else idx.tz_convert("Asia/Kolkata")
    df = df.copy()
    df["date"] = idx.date
    df["time"] = idx.time
    if tf != "1d":
        df = df[(df["time"] >= dtime(9, 15)) & (df["time"] <= dtime(15, 30))]
    df = df.sort_values(["date", "time"]).reset_index(drop=True)
    _CACHE[key] = df
    return df


def symbols():
    return sorted(p.stem for p in (BARS / "5m").glob("*.pkl") if p.stem != "NIFTY")


def daily_table(sym):
    if sym in _DAILY:
        return _DAILY[sym]
    d1 = _frame(sym, "1d")
    if d1 is None:
        _DAILY[sym] = None
        return None
    d1 = d1.drop_duplicates("date").sort_values("date").reset_index(drop=True)
    hl = d1["high"] - d1["low"]
    hc = (d1["high"] - d1["close"].shift()).abs()
    lc = (d1["low"] - d1["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    d1["atr"] = tr.rolling(14).mean()
    d1["atr_prev"] = d1["atr"].shift(1)      # lagged: no same-day leak
    d1["prev_close"] = d1["close"].shift(1)
    _DAILY[sym] = d1.set_index("date")
    return _DAILY[sym]


def session(sym, dt):
    df = _frame(sym, "5m")
    if df is None:
        return None
    s = df[df["date"] == dt]
    return None if len(s) < 8 else s.reset_index(drop=True)


def repair_first_bar(bars, day_open):
    """Yahoo's 5m endpoint truncates the 09:15 bar.

    The bar starts after the opening auction (open systematically below the
    official open) and carries zero volume. The daily open is the true session
    open, is known at 09:15, and matches the complete 09:15 bar exactly
    (verified on 180 symbol-days), so fold it into the first bar. On complete
    data this is a no-op, which is why the research backtest is unaffected.
    The intra-bar extreme between the auction and the first print cannot be
    recovered; the residual bias is small and documented in
    docs/vishal-forward-freeze.md.
    """
    if bars is None or not np.isfinite(day_open) or day_open <= 0:
        return bars
    i = bars.index[0]
    if abs(float(bars.at[i, "open"]) - day_open) / day_open < 1e-6:
        return bars
    bars.at[i, "open"] = day_open
    bars.at[i, "high"] = max(float(bars.at[i, "high"]), day_open)
    bars.at[i, "low"] = min(float(bars.at[i, "low"]), day_open)
    return bars


# --------------------------------------------------------------------------- detector
def detect_rally(O, H, L, C, V, T, atr, prev):
    n = len(H)
    if n < 8 or not np.isfinite(atr) or atr <= 0 or not np.isfinite(prev) or prev <= 0:
        return None
    fh = np.flatnonzero(T <= FH_END)
    if len(fh) < 6:
        return None
    last = fh[-1]
    o0, cfh = O[0], C[last]
    hh, ll = H[:last + 1].max(), L[:last + 1].min()
    if hh <= ll:
        return None
    ret = cfh / o0 - 1.0
    path = np.abs(np.diff(C[:last + 1])).sum()
    er = abs(cfh - o0) / path if path > 0 else 0.0
    cpos = (cfh - ll) / (hh - ll)
    if ret < FROZEN["rally_ret_min"] or er < FROZEN["rally_er_min"] or cpos < FROZEN["rally_cpos_min"]:
        return None

    rally_high, rally_low = hh, ll
    idx_high = int(np.argmax(H[:last + 1]))
    tol = L[0] * (1 - FROZEN["opening_tolerance"])
    i = idx_high + 1
    state = 0
    pbl = None
    pbn = 0
    while i < n:
        t = T[i]
        if t > SESSION_END:
            break
        lo, hi, c, o = L[i], H[i], C[i], O[i]
        if state == 0:
            if lo <= tol:
                return None
            if hi > rally_high:
                rally_high = hi
                i += 1
                continue
            if lo < rally_high:
                state, pbl, pbn = 1, lo, 1
                # apply the depth/retrace limits to the FIRST pullback bar too;
                # otherwise a single deep bar escapes the check entirely
                depth = (rally_high - pbl) / atr
                retr = (rally_high - pbl) / (rally_high - rally_low)
                if depth > FROZEN["pullback_max_depth_atr"]:
                    return None
                if retr > FROZEN["pullback_max_retrace"]:
                    return None
                if c > o:
                    state = 2
        elif state == 1:
            if lo <= tol:
                return None
            pbn += 1
            pbl = min(pbl, lo)
            depth = (rally_high - pbl) / atr
            retr = (rally_high - pbl) / (rally_high - rally_low)
            if pbn > FROZEN["pullback_max_candles"] or depth > FROZEN["pullback_max_depth_atr"] or retr > FROZEN["pullback_max_retrace"]:
                return None
            if c > o and lo >= pbl * 0.998:
                state = 2
        else:
            if lo <= tol:
                return None
            if c > rally_high and c > o:
                window = V[max(0, i - FROZEN["volume_sma"]):i]
                window = window[window > 0]           # Yahoo reports 0 for the 09:15 bar
                vs = window.mean() if len(window) else V[max(0, i - FROZEN["volume_sma"]):i].mean()
                if V[i] > FROZEN["volume_mult"] * vs:
                    if ENTRY_START <= t <= ENTRY_END:
                        if i + 1 >= n:
                            return None
                        entry = O[i + 1]
                        risk = entry - pbl
                        if risk <= 0:
                            return None
                        if risk / prev * 100 > FROZEN["max_risk_pct"]:
                            return None
                        return {
                            "breakout_idx": i, "entry_idx": i + 1,
                            "breakout_time": bars_time(T[i]), "entry_time": bars_time(T[i + 1]),
                            "entry": float(entry), "sl": float(pbl), "risk": float(risk),
                            "risk_pct": float(risk / prev * 100),
                            "rally_high": float(rally_high), "rally_low": float(rally_low),
                            "rally_ret_pct": float(ret * 100), "rally_er": float(er),
                            "rally_cpos": float(cpos), "pullback_candles": int(pbn),
                            "pb_depth_atr": float(depth), "pb_retrace": float(retr),
                            "breakout_vol_x": float(V[i] / vs),
                        }
                    return None
        i += 1
    return None


def bars_time(sec):
    return f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}"


# --------------------------------------------------------------------------- journal
def _read(path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _append(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def _write_freeze():
    payload = {
        "version": VERSION,
        "frozen_on": "2026-12-14",
        "config": FROZEN,
        "config_hash": config_hash(),
        "detector_sha256": hashlib.sha256(
            Path(__file__).read_text(encoding="utf-8").encode()).hexdigest(),
    }
    FREEZE.parent.mkdir(parents=True, exist_ok=True)
    if FREEZE.exists():
        old = json.loads(FREEZE.read_text(encoding="utf-8"))
        if old.get("detector_sha256") == payload["detector_sha256"] and \
                old.get("config_hash") == payload["config_hash"]:
            return
        revs = old.get("revisions", [])
        revs.append({
            "detector_sha256": old.get("detector_sha256"),
            "config_hash": old.get("config_hash"),
            "superseded_at": datetime.now().isoformat(timespec="seconds"),
            "signals_under_previous_hash": len(_read(SIGNALS)),
            "outcomes_under_previous_hash": len(_read(OUTCOMES)),
            "reason": "detector/config code changed; see docs/vishal-forward-freeze.md",
        })
        payload["revisions"] = revs
    FREEZE.write_text(json.dumps(payload, indent=1), encoding="utf-8")


# --------------------------------------------------------------------------- commands
def scan(dt, quiet=False, dry=False):
    _write_freeze()
    have = {(s["date"], s["symbol"]) for s in _read(SIGNALS)}
    added = []
    for sym in symbols():
        bars = session(sym, dt)
        if bars is None:
            continue
        row = daily_table(sym)
        if row is None or dt not in row.index:
            continue
        r = row.loc[dt]
        bars = repair_first_bar(bars, float(r["open"]))
        O = bars["open"].to_numpy(float)
        H = bars["high"].to_numpy(float)
        L = bars["low"].to_numpy(float)
        C = bars["close"].to_numpy(float)
        V = bars["volume"].to_numpy(float)
        T = np.array([SEC(t) for t in bars["time"]])
        ev = detect_rally(O, H, L, C, V, T, r["atr_prev"], r["prev_close"])
        if ev is None or (str(dt), sym) in have:
            continue
        ev.update({"date": str(dt), "symbol": sym, "version": VERSION,
                   "config_hash": config_hash(), "recorded_at": datetime.now().isoformat(timespec="seconds"),
                   "prev_close": float(r["prev_close"]), "atr_prev": float(r["atr_prev"])})
        added.append(ev)
    if added and not dry:
        _append(SIGNALS, added)
    if not quiet:
        print(f"{dt}: {len(added)} new signal(s)")
        for e in added:
            print(f"  {e['symbol']:12s} breakout {e['breakout_time']} entry {e['entry']:.2f} "
                  f"stop {e['sl']:.2f} risk {e['risk_pct']:.2f}% vol {e['breakout_vol_x']:.2f}x")
    return added


def resolve(dt, quiet=False):
    done = {(o["date"], o["symbol"]) for o in _read(OUTCOMES)}
    rows = []
    for s in _read(SIGNALS):
        if s["date"] != str(dt) or (s["date"], s["symbol"]) in done:
            continue
        bars = session(s["symbol"], dt)
        if bars is None:
            continue
        T = np.array([SEC(t) for t in bars["time"]])
        if T[-1] < 15 * 3600 + 25 * 60:
            if not quiet:
                print(f"  {s['symbol']}: session incomplete (last bar {bars_time(int(T[-1]))}), "
                      f"not resolved; run again after 15:30")
            continue
        i0 = int(np.flatnonzero(T == SEC(datetime.strptime(s["entry_time"], "%H:%M").time()))[0])
        H = bars["high"].to_numpy(float)
        L = bars["low"].to_numpy(float)
        C = bars["close"].to_numpy(float)
        entry, sl, risk = s["entry"], s["sl"], s["risk"]
        tp = entry + FROZEN["tp_r"] * risk
        px, reason = None, "SESSION_END"
        for j in range(i0, len(H)):
            if L[j] <= sl:
                px, reason = sl, "STOP_HIT"
                break
            if H[j] >= tp:
                px, reason = tp, "TARGET_HIT"
                break
            if T[j] >= BARRIER:
                px, reason = C[j], "TIME_BARRIER_POSITIVE" if C[j] > entry else "TIME_BARRIER_NEGATIVE"
                break
        if px is None:
            px = C[-1]
        hold_px = sl if L[i0:].min() <= sl else C[-1]
        cf = cost_frac(s["symbol"]) / (risk / entry)
        rows.append({
            "date": s["date"], "symbol": s["symbol"], "version": VERSION,
            "entry": entry, "sl": sl, "risk": risk,
            "exit_reason": reason, "exit_price": float(px),
            "gross_r": float((px - entry) / risk),
            "cost_r": float(cf),
            "net_r": float((px - entry) / risk - cf),
            "hold_r": float((hold_px - entry) / risk),
            "hold_net_r": float((hold_px - entry) / risk - cf),
            "mfe_r": float((H[i0:].max() - entry) / risk),
            "mae_r": float((entry - L[i0:].min()) / risk),
            "resolved_at": datetime.now().isoformat(timespec="seconds"),
        })
    if rows:
        _append(OUTCOMES, rows)
    if not quiet:
        print(f"{dt}: {len(rows)} outcome(s)")
        for r in rows:
            print(f"  {r['symbol']:12s} {r['exit_reason']:22s} gross {r['gross_r']:+.2f}R net {r['net_r']:+.2f}R")
    return rows


def _boot(vals, days):
    df = pd.DataFrame({"d": days, "v": vals})
    g = df.groupby("d")["v"].agg(["sum", "size"])
    s, n = g["sum"].to_numpy(), g["size"].to_numpy()
    if len(g) < 3:
        return (np.nan, np.nan)
    rng = np.random.default_rng(42)
    b = np.array([s[p].sum() / n[p].sum() for p in (rng.integers(0, len(g), len(g)) for _ in range(2000))])
    return tuple(np.percentile(b, [5, 95]))


def report():
    outs = _read(OUTCOMES)
    if not outs:
        print("no resolved outcomes yet")
        return
    df = pd.DataFrame(outs)
    print(f"resolved signals: {len(df)}  sessions: {df['date'].nunique()}  "
          f"symbols: {df['symbol'].nunique()}")
    for col, name in (("net_r", "shipped 2R/stop/12:30"), ("hold_net_r", "hold to 15:25")):
        lo, hi = _boot(df[col].to_numpy(), df["date"].to_numpy())
        ci = f"CI90 [{lo:+.3f}, {hi:+.3f}]" if np.isfinite(lo) else "CI90 n/a (needs 3+ sessions)"
        print(f"{name:24s} mean {df[col].mean():+.3f}R  {ci}  "
              f"win {100*(df[col] > 0).mean():.1f}%")
    print(f"cost drag {df['cost_r'].mean():.3f}R   median risk {df['risk'].div(df['entry']).median()*100:.2f}%")
    df["month"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m")
    print("\nby month")
    print(df.groupby("month").agg(n=("net_r", "size"), gross=("gross_r", "mean"),
                                  net=("net_r", "mean"), hold=("hold_net_r", "mean"),
                                  win=("net_r", lambda s: (s > 0).mean() * 100)).round(3).to_string())
    print(f"\njournal: {OUT}")


def verify(dt):
    """Replay a historical date and show what the harness would have recorded."""
    sigs = scan(dt, quiet=True, dry=True)
    print(f"{dt}: {len(sigs)} signal(s) from the forward harness")
    for s in sigs:
        print(f"  {s['symbol']:12s} {s['breakout_time']}->{s['entry_time']} entry {s['entry']:.2f} "
              f"stop {s['sl']:.2f} risk {s['risk_pct']:.2f}% rally {s['rally_ret_pct']:.2f}% "
              f"er {s['rally_er']:.2f} pb {s['pullback_candles']} vol {s['breakout_vol_x']:.2f}x")
    ref = ROOT / "data" / "vishal" / "research" / "rally_variant.csv"
    if ref.exists():
        r = pd.read_csv(ref)
        n = len(r[r["date"] == str(dt)])
        print(f"research file has {n} event(s) for {dt}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["scan", "resolve", "run", "report", "verify"])
    ap.add_argument("--date", default=None)
    a = ap.parse_args()
    dt = _date.fromisoformat(a.date) if a.date else datetime.now().date()
    if a.cmd == "scan":
        scan(dt)
    elif a.cmd == "resolve":
        resolve(dt)
    elif a.cmd == "run":
        scan(dt)
        resolve(dt)
        report()
    elif a.cmd == "verify":
        verify(dt)
    else:
        report()


if __name__ == "__main__":
    main()
