"""Probe one symbol-day through detect_events under several config variants.

Reads data/bars (the daily-refreshed cache, through today) and falls back to the
zip only for symbols the cache doesn't have. The zip is a frozen snapshot that
ends 2026-12-11, so it cannot answer questions about later sessions.

Usage (from model/):
  python probe_day.py MPHASIS 2026-12-15
  python probe_day.py SWIGGY 2026-12-11 short

`short` (or `--short`) mirrors the session and reports the real short-side
prices.  Without it the probe is long-side, exactly as before.
"""
import sys
from datetime import date
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "model"))        # so it runs from anywhere

import orh_pb_pipeline as p                    # noqa: E402

BARS = ROOT / "data" / "bars"
SHORT_FLAGS = {"short", "--short", "-s"}


def load_symbol(sym):
    """Load one symbol from the cache; None if the cache doesn't have it."""
    out = {}
    for tf in ("5m", "1d"):
        f = BARS / tf / f"{sym}.pkl"
        if not f.exists():
            return None
        df = pd.read_pickle(f)
        idx = pd.to_datetime(df.index)
        idx = (idx.tz_localize("Asia/Kolkata") if idx.tz is None
               else idx.tz_convert("Asia/Kolkata"))
        df = df.reset_index(drop=True)
        df["timestamp"] = idx
        df["date"] = idx.date
        df["time"] = idx.time
        out[tf] = df
    return out


raw = sys.argv[1:]
side = -1 if any(a.lower() in SHORT_FLAGS for a in raw) else 1
args = [a for a in raw if a.lower() not in SHORT_FLAGS]
if len(args) < 2:
    raise SystemExit(f"usage: {Path(__file__).name} SYMBOL YYYY-MM-DD [short]")
sym, d = args[0], date.fromisoformat(args[1])

p.CFG.side = side

frames = load_symbol(sym)
if frames is None:
    print(f"{sym} not in data/bars -> falling back to the zip (ends 2026-12-11)")
    z = p.load_zip_data(p.CFG.DATA_ZIP)
    frames = {"5m": z["5m"][sym], "1d": z["1d"][sym]}

data = {"5m": {sym: frames["5m"]}, "1d": {sym: frames["1d"]}}
data = p.add_intraday_features(p.add_daily_features(data))

bars, day = p.prepare_session(data["5m"][sym], data["1d"][sym], d)
if bars is None:
    last = data["5m"][sym]["timestamp"].max()
    raise SystemExit(f"no session for {sym} on {d}; latest 5m bar in this source is {last}")

# For a short the detector runs on the mirrored session; bar 0's open is the
# mirror axis, so map levels back to real prices for display.
o0 = bars.loc[0, "open"]


def real(x):
    return 2 * o0 - x if side == -1 else x


side_name = "SHORT (real prices)" if side == -1 else "LONG"
print(f"{sym} {d}  {side_name}  ATR_d={day['atr']:.2f}  prev_close={real(day['prev_close']):.2f}  "
      f"open={bars.loc[0, 'open']:.2f}  bars={len(bars)}")

variants = {
    "as configured": {},
    "vwap_tol 0.5": {"vwap_tol_atr": 0.5},
    "flag vol gate off": {"pb_vol_max_mult": 99},
    "trigger vol 1.0x": {"trigger_vol_mult": 1.0},
    "extension 3 ATR": {"max_extension_atr": 3.0},
    "no re-arm": {"rearm_on_new_high": False},
}
keys = {k for v in variants.values() for k in v}
base = {k: getattr(p.CFG, k) for k in keys}

for name, ov in variants.items():
    for k, v in {**base, **ov}.items():
        setattr(p.CFG, k, v)
    ev = p.detect_events(bars, day, sym, d)
    if not ev:
        print(f"  {name:18s} no setup")
        continue
    for e in ev:
        print(f"  {name:18s} trigger {e['trigger_time'].strftime('%H:%M')} "
              f"close {real(e['trigger_close']):.2f}  entry {real(e['entry_price']):.2f}  "
              f"stop {real(e['sl_price']):.2f}  risk {e['risk_pct']:.2f}%  "
              f"ext {e['extension_atr']:.2f} ATR  flag {e['pullback_bars']}b")

for k, v in base.items():                      # leave CFG as we found it
    setattr(p.CFG, k, v)
p.CFG.side = 1
