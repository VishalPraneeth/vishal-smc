#!/usr/bin/env python3
"""
ORH_PB Momentum Flag Pipeline (v5)
Processes 5m/1D OHLCV data to detect, label, and model "pole + shallow flag" setups.

Setup in one line: a stock trending up since the open pauses 1-3 bars in a shallow,
low-volume pullback; the trigger is the first 5m close above the pullback high on
expanding volume while the trend is still young.  Entry = next bar open,
stop = pullback low.

Bar timestamps are bar START times (a bar stamped 09:45 closes at 09:50).
"""

import os
import zipfile
import warnings
from datetime import time
from pathlib import Path

import numpy as np
import pandas as pd

warnings.filterwarnings('ignore')

# ══════════════════════════════════════════════════════════════════════════════
# CONFIGURATION
# ══════════════════════════════════════════════════════════════════════════════

class CFG:
    # Data paths
    # One zip holding two roots: nfo-5m/ (2024-10 → now) and nfo-5m-holdout/ (2022-01
    # → 2024-10). load_zip_data merges the two for each symbol.
    DATA_ZIP = str(Path(__file__).resolve().with_name("nfo-5m.zip"))
    OUTPUT_DIR = "orh_pb_output"

    # ── Session trend (checked on the trigger bar) ──
    trend_min_net = 0.008          # net move since open >= +0.8%
    trend_min_er = 0.35            # efficiency ratio: net / total path of closes

    # ── Pole (impulse leg: lowest low since open -> highest high before the flag) ──
    pole_min_atr = 0.60            # pole height >= 0.6 prior-day ATR ...
    pole_min_pct = 0.008           # ... and >= 0.8% of prev close (the larger applies)
    pole_min_bars = 3              # pole high must be >= this many bars after the open
                                   # (rejects opening-bar / single-bar spikes)

    # ── Pullback (flag) ──
    pullback_max_bars = 8
    pb_max_depth_atr = 0.75        # depth <= min(0.75 ATR, 1/2 of pole)
    pb_max_depth_frac = 0.50
    pb_vol_max_mult = 0.80         # mean flag volume <= 0.8 x VMA20 (taken at flag start)
    trigger_lookback = 3           # close above the highest high of the LAST 3 flag bars
    vwap_tol_atr = 0.0             # flag low may sit this many ATR below VWAP (0 = must hold above)

    # ── Trigger ──
    vol_sma = 20                   # VMA20 = mean volume of the prior 20 bars
    trigger_vol_mult = 1.20
    max_extension_atr = 2.0        # (close - day open) / ATR_d at trigger
    trigger_start = time(9, 45)
    trigger_end = time(14, 0)

    # ── Day-level gates ──
    max_gap_atr = 3.0              # |open gap| > 3 ATR = gap-and-go, skip (None = off)
    opening_tolerance = 0.0        # undercut of the opening low kills the day
    repair_first_bar = True        # force bar-0 open to the daily open (and widen H/L)

    # ── Scan behaviour ──
    rearm_on_new_high = True       # a failed flag does not kill the day; a fresh session
                                   # high starts a new pole. False = literal "skip symbol-day"
    max_events_per_day = 1         # per symbol
    side = 1                       # 1 = long, -1 = short (run `python orh_pb_pipeline.py short`)

    # ── Optional context filters (None = off; the values are always logged as features) ──
    min_rvol_tod = None            # time-of-day cumulative volume vs 20-session average, e.g. 2.0
    min_rs_vs_nifty = None         # stock net% minus NIFTY net% at trigger, e.g. 0.5
    rvol_days = 20

    # ── Risk limits ──
    max_risk_pct = 0.04            # 4% of prev close max risk per trade
    min_risk_atr = 0.0             # optional floor on stop distance in ATR (e.g. 0.15)

    # ── Exits / labels ──
    tp_r = 2.0                     # fixed-target label: +2R vs stop (-1R = pullback low)
    time_barrier = time(15, 15)    # entries run to 14:00, so the old 12:30 barrier is gone
    session_end = time(15, 30)
    trail_activate_r = 1.0         # trailing-stop label: arms after +1R ...
    trail_bars = 3                 # ... then trails the lowest low of the last N bars
    cost_pct = 0.0                 # round-trip cost as a fraction of entry price (e.g. 0.0006)

    # ── Model ──
    target_col = 'good_trade'      # or 'good_trade_trail'
    train_start = "2022-01-01"
    train_end = "2024-12-31"
    test_start = "2025-01-01"
    test_end = "2026-12-31"


FEATURE_COLS = [
    # day structure / context
    'gap_pct', 'gap_atr', 'opening_range_pct', 'opening_range_atr', 'atr_pct', 'trigger_minutes',
    # session trend
    'net_return_pct', 'session_efficiency', 'extension_atr', 'dist_from_vwap_pct',
    # pole
    'pole_bars', 'pole_height_pct', 'pole_height_atr', 'pole_efficiency', 'pole_vol_x',
    # pullback
    'pullback_bars', 'pullback_depth_atr', 'pullback_retrace_frac', 'pullback_vol_x', 'hold_margin_atr',
    # trigger / risk
    'trigger_vol_x', 'trigger_strength_pct', 'trigger_body_frac', 'risk_pct', 'risk_atr',
    # location
    'dist_to_prev_high_pct', 'dist_to_prev_low_pct', 'dist_to_swing_high_5d_pct',
    # volume / market
    'rvol_tod', 'rs_vs_nifty', 'nifty_move_from_open', 'nifty_above_vwap',
    # stock personality (previous days only)
    'hist_follow_through_rate', 'hist_avg_r', 'hist_fakeout_rate', 'hist_momentum_days',
]

# ══════════════════════════════════════════════════════════════════════════════
# DATA LOADING
# ══════════════════════════════════════════════════════════════════════════════

def load_zip_data(zip_path):
    """Load all CSVs from zip into dict of DataFrames."""
    print(f"Loading data from {zip_path}...")
    data = {'5m': {}, '1d': {}}

    with zipfile.ZipFile(zip_path) as z:
        csv_files = [n for n in z.namelist() if n.endswith('.csv')]
        print(f"  Found {len(csv_files)} CSV files")

        for idx, n in enumerate(csv_files, 1):
            if idx % 50 == 0:
                print(f"  Loading {idx}/{len(csv_files)}...")

            symbol = n.split('/')[-1].replace('.csv', '')
            tf = '1d' if '/1d/' in n else '5m'

            with z.open(n) as f:
                df = pd.read_csv(f)

            if tf == '5m':
                df['timestamp'] = pd.to_datetime(df['timestamp'], utc=True).dt.tz_convert('Asia/Kolkata')
                df['date'] = df['timestamp'].dt.date
                df['time'] = df['timestamp'].dt.time
            else:
                df['timestamp'] = pd.to_datetime(df['timestamp'])
                df['date'] = df['timestamp'].dt.date

            # The zip holds two roots with the same names: nfo-5m/ (2024-10 onwards)
            # and nfo-5m-holdout/ (2022-01 to 2024-10).  Keying by symbol alone would
            # make the second root overwrite the first, so concatenate instead.
            if symbol in data[tf]:
                df = (pd.concat([data[tf][symbol], df], ignore_index=True)
                        .drop_duplicates(subset='timestamp')
                        .sort_values('timestamp')
                        .reset_index(drop=True))
            data[tf][symbol] = df

    print(f"  Loaded {len(data['5m'])} symbols 5m, {len(data['1d'])} symbols 1d")
    return data


def compute_atr(df, period=14):
    """ATR on 1d data."""
    high_low = df['high'] - df['low']
    high_close = np.abs(df['high'] - df['close'].shift())
    low_close = np.abs(df['low'] - df['close'].shift())
    ranges = pd.concat([high_low, high_close, low_close], axis=1)
    true_range = ranges.max(axis=1)
    return true_range.rolling(period).mean()


def add_daily_features(data):
    """Add ATR, prev close, swing levels to 1d data."""
    print("Computing daily features...")
    for sym, df in data['1d'].items():
        df = df.sort_values('timestamp').reset_index(drop=True)
        if 'date' not in df.columns:
            df['date'] = pd.to_datetime(df['timestamp']).dt.date
        # Some 1d stores hold two vintages per trading date (a canonical 00:00
        # row and a later 09:15 row stamped at the session open).  Keeping the
        # earliest timestamp keeps the 00:00 row (which matches the official
        # close and the research zip) and stops duplicate dates halving every
        # rolling window (ATR14, swing 5d, prev_close).
        df = df.drop_duplicates('date', keep='first').reset_index(drop=True)
        # ATR_d is the PREVIOUS session's ATR(14).  Unshifted, today's own range leaks
        # into the thresholds (and into the model) on exactly the big days.
        df['atr'] = compute_atr(df, 14).shift(1)
        df['prev_close'] = df['close'].shift(1)
        df['prev_high'] = df['high'].shift(1)
        df['prev_low'] = df['low'].shift(1)
        df['swing_high_5d'] = df['high'].rolling(5).max().shift(1)
        df['swing_low_5d'] = df['low'].rolling(5).min().shift(1)
        data['1d'][sym] = df
    return data


def add_intraday_features(data):
    """VMA20 = mean volume of the prior 20 bars (continuous across sessions)."""
    print("Computing intraday features...")
    for sym, df in data['5m'].items():
        df = df.sort_values('timestamp').reset_index(drop=True)
        df['vma20'] = df['volume'].rolling(CFG.vol_sma).mean().shift(1)
        data['5m'][sym] = df
    return data

# ══════════════════════════════════════════════════════════════════════════════
# SESSION PREPARATION
# ══════════════════════════════════════════════════════════════════════════════

_DATE_BOUNDS = {}
_DATE_LISTS = {}


def _mirror_session(bars, day_row):
    o0 = bars.loc[0, 'open']
    m = bars.copy()
    m['open'], m['close'] = 2 * o0 - bars['open'], 2 * o0 - bars['close']
    m['high'], m['low'] = 2 * o0 - bars['low'], 2 * o0 - bars['high']
    d = day_row.copy()
    d['prev_close'] = 2 * o0 - day_row['prev_close']
    d['prev_high'], d['prev_low'] = 2 * o0 - day_row['prev_low'], 2 * o0 - day_row['prev_high']
    d['swing_high_5d'], d['swing_low_5d'] = 2 * o0 - day_row['swing_low_5d'], 2 * o0 - day_row['swing_high_5d']
    return m, d


def _mirror_nifty(nb):
    o0 = nb.iloc[0]['open']
    m = nb.copy()
    m['open'], m['close'] = 2 * o0 - nb['open'], 2 * o0 - nb['close']
    m['high'], m['low'] = 2 * o0 - nb['low'], 2 * o0 - nb['high']
    return m


def _date_bounds(df):
    """Positions of each session in a timestamp-sorted frame, computed once per frame."""
    hit = _DATE_BOUNDS.get(id(df))
    if hit is not None and hit[0] is df:
        return hit[1]
    days = df['date'].to_numpy()
    bounds = {}
    if len(days):
        cuts = np.flatnonzero(days[1:] != days[:-1]) + 1
        a = 0
        for b in list(cuts) + [len(days)]:
            bounds[days[a]] = (int(a), int(b))
            a = b
    _DATE_BOUNDS[id(df)] = (df, bounds)
    return bounds


def prepare_session(df_5m, df_1d, date):
    """Get 5m bars for a session with context from 1d."""
    span = _date_bounds(df_5m).get(date)
    if span is None or span[1] - span[0] < 20:
        return None, None

    day_span = _date_bounds(df_1d).get(date)
    if day_span is None:
        return None, None
    day_row = df_1d.iloc[day_span[0]]

    bars = df_5m.iloc[span[0]:span[1]].reset_index(drop=True)

    # The first 5m bar is often truncated (the opening auction print is missing), so
    # anchor the session open to the daily open and widen the bar's range to include it.
    if CFG.repair_first_bar:
        d_open = day_row.get('open', np.nan)
        if d_open is not None and np.isfinite(d_open) and d_open > 0:
            bars.loc[0, 'open'] = d_open
            bars.loc[0, 'high'] = max(bars.loc[0, 'high'], d_open)
            bars.loc[0, 'low'] = min(bars.loc[0, 'low'], d_open)

    if CFG.side == -1:
        bars, day_row = _mirror_session(bars, day_row)

    return bars, day_row


def _rvol_tod(df_5m, date, i):
    """Cumulative volume through bar i today / mean of the same figure over the prior
    `rvol_days` sessions.  Causal stand-in for 'daily volume >= 2x average': the full-day
    volume bar you see on a 1D chart is not known at 10:25."""
    bounds = _date_bounds(df_5m)
    cache = _DATE_LISTS.get(id(df_5m))
    if cache is None or cache[0] is not df_5m:
        dates = list(bounds.keys())
        cache = (df_5m, dates, {d: k for k, d in enumerate(dates)}, df_5m['volume'].to_numpy(dtype=float))
        _DATE_LISTS[id(df_5m)] = cache
    _, dates, pos, vol = cache
    k = pos.get(date)
    if k is None:
        return np.nan
    a, b = bounds[date]
    if b - a <= i:
        return np.nan
    today = vol[a:a + i + 1].sum()
    prev = []
    for d in dates[max(0, k - CFG.rvol_days):k]:
        a2, b2 = bounds[d]
        if b2 - a2 > i:
            prev.append(vol[a2:a2 + i + 1].sum())
    if len(prev) < 5:
        return np.nan
    m = float(np.mean(prev))
    return today / m if m > 0 else np.nan

# ══════════════════════════════════════════════════════════════════════════════
# FLAG DETECTION
# ══════════════════════════════════════════════════════════════════════════════

def _efficiency(closes, open0):
    """Kaufman efficiency ratio from the session open: net move / total path travelled."""
    path = abs(closes[0] - open0) + np.abs(np.diff(closes)).sum()
    return float((closes[-1] - open0) / path) if path > 0 else 0.0


def detect_events(bars, day_row, symbol, date):
    """
    Scan one session bar by bar (no look-ahead).

      pole      lowest low since open -> highest high, before any pullback
      pullback  bars after the pole high that do not make a new high (<= 3)
      trigger   first CLOSE above the pullback high, with volume / freshness / time gates
      entry     next bar open;  stop = pullback low

    Pullback failures (too long, too deep, breaks the pole midpoint, tiny pole) stop
    that flag; with rearm_on_new_high the next fresh session high starts a new pole.
    An undercut of the opening low ends the day.
    """
    atr = day_row['atr']
    prev_close = day_row['prev_close']
    if not (np.isfinite(atr) and atr > 0 and np.isfinite(prev_close) and prev_close > 0):
        return []

    n = len(bars)
    if n < 5:
        return []

    o = bars['open'].to_numpy(float)
    h = bars['high'].to_numpy(float)
    l = bars['low'].to_numpy(float)
    c = bars['close'].to_numpy(float)
    v = bars['volume'].to_numpy(float)
    vma = bars['vma20'].to_numpy(float)
    times = bars['time'].tolist()

    open0 = o[0]
    gap_atr = (open0 - prev_close) / atr
    if CFG.max_gap_atr is not None and abs(gap_atr) > CFG.max_gap_atr:
        return []

    opening_low = l[0]
    open_low_trip = opening_low * (1 - CFG.opening_tolerance)

    tp_ = (h + l + c) / 3.0
    cumv = np.cumsum(v)
    with np.errstate(divide='ignore', invalid='ignore'):
        vwap = np.cumsum(tp_ * v) / np.where(cumv > 0, cumv, np.nan)

    min_pole = max(CFG.pole_min_atr * atr, CFG.pole_min_pct * prev_close)

    def depth_cap(pole_h):
        return min(CFG.pb_max_depth_atr * atr, CFG.pb_max_depth_frac * pole_h)

    def trig_high(j):
        """Trigger level = highest high of the last `trigger_lookback` flag bars."""
        return h[max(pb_first, j - CFG.trigger_lookback):j].max()

    events = []
    pole_high, pole_idx, pole_low = h[0], 0, l[0]
    armed = True
    pb_n, pb_high, pb_low, pb_vols, pb_first = 0, np.nan, np.nan, [], -1

    def try_trigger(j):
        """All trigger gates.  Reads the current pole / flag state."""
        if not (CFG.trigger_start <= times[j] <= CFG.trigger_end):
            return None
        if not (1 <= pb_n <= CFG.pullback_max_bars) or j + 1 >= n:
            return None

        vm = vma[j]
        if not (np.isfinite(vm) and vm > 0) or v[j] < CFG.trigger_vol_mult * vm:
            return None

        extension = (c[j] - open0) / atr
        if extension > CFG.max_extension_atr:
            return None

        pole_h = pole_high - pole_low
        if pole_h < min_pole:
            return None
        depth = pole_high - pb_low
        if depth > depth_cap(pole_h):
            return None

        mid = (pole_high + pole_low) / 2.0
        if not np.isfinite(vwap[j]) or pb_low <= mid or pb_low <= vwap[j] - CFG.vwap_tol_atr * atr:
            return None

        vm0 = vma[pb_first]
        if not (np.isfinite(vm0) and vm0 > 0):
            return None
        pb_vol_x = float(np.mean(pb_vols) / vm0)
        if pb_vol_x > CFG.pb_vol_max_mult:
            return None

        net = c[j] / open0 - 1.0
        er = _efficiency(c[:j + 1], open0)
        if net < CFG.trend_min_net or er < CFG.trend_min_er:
            return None

        entry = o[j + 1]
        stop = pb_low
        risk = entry - stop
        if risk <= 0:
            return None
        risk_pct = risk / prev_close
        if risk_pct > CFG.max_risk_pct or risk / atr < CFG.min_risk_atr:
            return None

        pole_vol_x = (float(np.mean(v[max(1, pole_idx - 2):pole_idx + 1]) / vm0)
                      if pole_idx >= 1 else np.nan)

        return {
            'symbol': symbol,
            'date': date,
            'trigger_idx': j,
            'entry_idx': j + 1,
            'trigger_time': times[j],
            'trigger_close': c[j],
            'vwap_trigger': float(vwap[j]),
            'entry_price': entry,
            'sl_price': stop,
            'risk': risk,
            'risk_pct': risk_pct * 100,
            'risk_atr': risk / atr,
            'atr': atr,
            'prev_close': prev_close,
            'opening_low': opening_low,
            # session trend
            'net_return_pct': net * 100,
            'session_efficiency': er,
            'extension_atr': extension,
            # pole
            'pole_high': pole_high,
            'pole_low': pole_low,
            'pole_bars': pole_idx,
            'pole_height_pct': pole_h / prev_close * 100,
            'pole_height_atr': pole_h / atr,
            'pole_efficiency': _efficiency(c[:pole_idx + 1], open0),
            'pole_vol_x': pole_vol_x,
            # pullback
            'pullback_high': trig_high(j),
            'pullback_low': pb_low,
            'pullback_bars': pb_n,
            'pullback_depth_atr': depth / atr,
            'pullback_retrace_frac': depth / pole_h,
            'pullback_vol_x': pb_vol_x,
            'hold_margin_atr': (pb_low - max(mid, vwap[j])) / atr,
            # trigger bar
            'trigger_vol_x': float(v[j] / vm),
            'trigger_strength_pct': (c[j] - trig_high(j)) / trig_high(j) * 100,
            'trigger_body_frac': (c[j] - o[j]) / (h[j] - l[j] + 1e-10),
        }

    for j in range(1, n):
        if times[j] > CFG.trigger_end:
            break
        if l[j] <= open_low_trip:                      # opening low undercut: day is dead
            break

        # 1) trigger: first close above the pullback high
        if armed and pb_n >= 1 and c[j] > trig_high(j):
            ev = try_trigger(j)
            if ev is not None:
                events.append(ev)
                if len(events) >= CFG.max_events_per_day:
                    break
                armed = False                          # need a fresh high before the next flag
                pb_n, pb_high, pb_low, pb_vols, pb_first = 0, np.nan, np.nan, [], -1
                continue

        # 2) new session high: the pole extends and any open flag is void
        if h[j] > pole_high:
            pole_high, pole_idx = h[j], j
            pole_low = float(l[:j + 1].min())
            pb_n, pb_high, pb_low, pb_vols, pb_first = 0, np.nan, np.nan, [], -1
            armed = True
            continue

        if not armed:
            continue

        # 3) pullback bar (did not exceed the pole high, did not trigger)
        failed = False
        pole_h = pole_high - pole_low
        if pb_n == 0:
            if pole_idx < CFG.pole_min_bars or pole_h < min_pole:
                failed = True                          # no real leg behind this pause
            else:
                pb_first, pb_high, pb_low, pb_vols, pb_n = j, h[j], l[j], [v[j]], 1
        else:
            # A lower low / lower close is simply the flag stepping down: it extends the
            # flag and the stop (pullback low) moves with it.  The structural limits are
            # the 3-bar cap, the depth cap and the pole midpoint, checked just below.
            pb_n += 1
            pb_high = max(pb_high, h[j])
            pb_low = min(pb_low, l[j])
            pb_vols.append(v[j])

        if not failed and (pb_n > CFG.pullback_max_bars
                           or (pole_high - pb_low) > depth_cap(pole_h)
                           or pb_low <= (pole_high + pole_low) / 2.0):
            failed = True

        if failed:
            if not CFG.rearm_on_new_high:
                break
            armed = False
            pb_n, pb_high, pb_low, pb_vols, pb_first = 0, np.nan, np.nan, [], -1

    return events

# ══════════════════════════════════════════════════════════════════════════════
# OUTCOME LABELING
# ══════════════════════════════════════════════════════════════════════════════

def label_outcome(bars, event):
    """
    Entry is the OPEN of bar entry_idx, so that bar is already live for stop/target.

    A) Triple barrier (kept for comparability): +tp_r R / -1R (pullback low) / time barrier.
    B) Trailing exit: after +trail_activate_r, trail the lowest low of the last
       trail_bars bars.  Captures runners instead of capping them at 2R.
    """
    k0 = event['entry_idx']
    if k0 >= len(bars):
        return None

    O = bars['open'].to_numpy(float)[k0:]
    H = bars['high'].to_numpy(float)[k0:]
    L = bars['low'].to_numpy(float)[k0:]
    C = bars['close'].to_numpy(float)[k0:]
    T = bars['time'].tolist()[k0:]
    m = len(H)

    entry = event['entry_price']
    sl = event['sl_price']
    risk = event['risk']
    tp = entry + CFG.tp_r * risk
    cost = CFG.cost_pct * entry

    # ── A) triple barrier ──
    hit_tp = hit_sl = False
    mfe = mae = 0.0
    exit_price, exit_reason = None, None
    for k in range(m):
        mfe = max(mfe, (H[k] - entry) / risk)
        mae = max(mae, (entry - L[k]) / risk)

        if L[k] <= sl:                                  # stop first (conservative)
            hit_sl, exit_price, exit_reason = True, sl, 'STOP_HIT'
            break
        if H[k] >= tp:
            hit_tp, exit_price, exit_reason = True, tp, 'TARGET_HIT'
            break
        if T[k] >= CFG.time_barrier:
            exit_price = C[k]
            exit_reason = 'TIME_BARRIER_POSITIVE' if exit_price > entry else 'TIME_BARRIER_NEGATIVE'
            break
    else:
        exit_price, exit_reason = C[-1], 'SESSION_END'

    r_multiple = (exit_price - entry - cost) / risk

    tb_price = None
    for k in range(m):
        if T[k] >= CFG.time_barrier:
            tb_price = C[k]
            break
    # a trade that was stopped out cannot "persist"
    persistence = int((not hit_sl) and tb_price is not None and tb_price > entry)

    good_trade = int(hit_tp or (persistence == 1 and mfe > 1.5))

    # ── B) trailing exit ──
    trail_stop = sl
    run_high = entry
    trail_exit, trail_reason = None, None
    for k in range(m):
        if L[k] <= trail_stop:
            trail_exit = trail_stop
            trail_reason = 'TRAIL_STOP' if trail_stop > sl else 'STOP_HIT'
            break
        run_high = max(run_high, H[k])
        if T[k] >= CFG.time_barrier:
            trail_exit, trail_reason = C[k], 'TIME_BARRIER'
            break
        if (run_high - entry) / risk >= CFG.trail_activate_r and k + 1 >= CFG.trail_bars:
            cand = L[k + 1 - CFG.trail_bars:k + 1].min()
            if cand > trail_stop:
                trail_stop = cand
    if trail_exit is None:
        trail_exit, trail_reason = C[-1], 'SESSION_END'
    trail_r = (trail_exit - entry - cost) / risk

    return {
        'exit_price': exit_price,
        'exit_reason': exit_reason,
        'r_multiple': r_multiple,
        'max_favorable_r': mfe,
        'max_adverse_r': mae,
        'hit_tp': int(hit_tp),
        'hit_sl': int(hit_sl),
        'persistence': persistence,
        'good_trade': good_trade,
        'trail_r': trail_r,
        'trail_exit_reason': trail_reason,
        'good_trade_trail': int(trail_r >= CFG.tp_r),
    }

# ══════════════════════════════════════════════════════════════════════════════
# FEATURE EXTRACTION
# ══════════════════════════════════════════════════════════════════════════════

def extract_features(bars, event, day_row, nifty_bars=None, stock_history=None, rvol=np.nan):
    """Context features known at the trigger bar's close (the flag's own metrics are
    already on the event).  stock_history = [(good_trade, r_multiple), ...] from PRIOR days."""
    first = bars.iloc[0]
    prev_close = day_row['prev_close']
    atr = day_row['atr']
    t = event['trigger_time']
    f = {}

    f['gap_pct'] = (first['open'] - prev_close) / prev_close * 100
    f['gap_atr'] = (first['open'] - prev_close) / atr
    f['opening_range_pct'] = (first['high'] - first['low']) / prev_close * 100
    f['opening_range_atr'] = (first['high'] - first['low']) / atr
    f['atr_pct'] = atr / prev_close * 100
    f['trigger_minutes'] = t.hour * 60 + t.minute - (9 * 60 + 15)

    vw = event['vwap_trigger']
    f['dist_from_vwap_pct'] = (event['trigger_close'] - vw) / vw * 100

    f['dist_to_prev_high_pct'] = (event['trigger_close'] - day_row['prev_high']) / day_row['prev_high'] * 100
    f['dist_to_prev_low_pct'] = (event['trigger_close'] - day_row['prev_low']) / day_row['prev_low'] * 100
    f['dist_to_swing_high_5d_pct'] = (event['trigger_close'] - day_row['swing_high_5d']) / day_row['swing_high_5d'] * 100

    f['rvol_tod'] = rvol

    # Market context (NIFTY) at the trigger bar
    n_move, n_above = 0.0, 0
    if nifty_bars is not None and len(nifty_bars) > 0:
        nd = nifty_bars[nifty_bars['time'] <= t]
        if len(nd) > 0:
            n_open = nifty_bars.iloc[0]['open']
            n_close = nd.iloc[-1]['close']
            n_move = (n_close / n_open - 1) * 100
            ntp = (nd['high'] + nd['low'] + nd['close']) / 3
            nv = (ntp * nd['volume']).cumsum() / nd['volume'].cumsum()
            n_above = int(np.isfinite(nv.iloc[-1]) and n_close > nv.iloc[-1])
    f['nifty_move_from_open'] = n_move
    f['nifty_above_vwap'] = n_above
    f['rs_vs_nifty'] = event['net_return_pct'] - n_move

    # Stock personality (prior days only)
    if stock_history:
        good = np.array([g for g, _ in stock_history], dtype=float)
        rs = np.array([r for _, r in stock_history], dtype=float)
        f['hist_follow_through_rate'] = float(good.mean())
        f['hist_avg_r'] = float(rs.mean())
        f['hist_fakeout_rate'] = 1.0 - float(good.mean())
        f['hist_momentum_days'] = len(stock_history)
    else:
        f['hist_follow_through_rate'] = 0.5
        f['hist_avg_r'] = 0.0
        f['hist_fakeout_rate'] = 0.5
        f['hist_momentum_days'] = 0

    return f

# ══════════════════════════════════════════════════════════════════════════════
# MAIN PIPELINE
# ══════════════════════════════════════════════════════════════════════════════

def main():
    print("=" * 70)
    print("ORH_PB MOMENTUM FLAG PIPELINE")
    print("=" * 70)

    os.makedirs(CFG.OUTPUT_DIR, exist_ok=True)

    data = load_zip_data(CFG.DATA_ZIP)
    data = add_daily_features(data)
    data = add_intraday_features(data)

    symbols = [s for s in data['5m'].keys() if s != 'NIFTY' and s in data['1d']]
    nifty_df = data['5m']['NIFTY']
    nifty_bounds = _date_bounds(nifty_df)
    dates = sorted(nifty_df['date'].unique())

    print(f"\nProcessing {len(symbols)} symbols over {len(dates)} days...")

    all_events = []
    sym_hist = {}                       # symbol -> [(good_trade, r_multiple)] from earlier days

    for date_idx, date in enumerate(dates):
        if date_idx % 50 == 0:
            print(f"  Day {date_idx + 1}/{len(dates)}: {date}")

        span = nifty_bounds.get(date)
        if span is None:
            continue
        nifty_bars = nifty_df.iloc[span[0]:span[1]]
        if CFG.side == -1:
            nifty_bars = _mirror_nifty(nifty_bars)

        day_new = []
        for sym in symbols:
            bars, day_row = prepare_session(data['5m'][sym], data['1d'][sym], date)
            if bars is None:
                continue

            for ev in detect_events(bars, day_row, sym, date):
                ev['side'] = CFG.side
                if CFG.side == -1:                      # also report real-price levels
                    _o0 = bars.iloc[0]['open']
                    ev['entry_real'] = 2 * _o0 - ev['entry_price']
                    ev['stop_real'] = 2 * _o0 - ev['sl_price']
                outcome = label_outcome(bars, ev)
                if outcome is None:
                    continue

                rvol = _rvol_tod(data['5m'][sym], date, ev['trigger_idx'])
                features = extract_features(bars, ev, day_row, nifty_bars, sym_hist.get(sym), rvol)

                if CFG.min_rvol_tod is not None and not (features['rvol_tod'] >= CFG.min_rvol_tod):
                    continue
                if CFG.min_rs_vs_nifty is not None and not (features['rs_vs_nifty'] >= CFG.min_rs_vs_nifty):
                    continue

                record = {**ev, **outcome, **features}
                all_events.append(record)
                day_new.append((sym, record['good_trade'], record['r_multiple']))

        # history is updated only after the whole day, so same-day labels never leak
        for sym, g, r in day_new:
            sym_hist.setdefault(sym, []).append((g, r))

    events_df = pd.DataFrame(all_events)

    if len(events_df) == 0:
        print("\n❌ No events detected! Check data and parameters.")
        return

    # Ranking when several symbols qualify on the same day:
    # earliest trigger, then highest pole efficiency, shallowest pullback,
    # largest volume expansion, tightest stop.
    order = events_df.sort_values(
        ['date', 'trigger_idx', 'pole_efficiency', 'pullback_retrace_frac', 'trigger_vol_x', 'risk_pct'],
        ascending=[True, True, False, True, False, True])
    events_df.loc[order.index, 'day_rank'] = order.groupby('date').cumcount() + 1

    print(f"\n{'=' * 70}")
    print(f"✅ Total events detected: {len(events_df)}")
    print(f"   Symbols with events: {events_df['symbol'].nunique()}")
    print(f"   Date range: {events_df['date'].min()} to {events_df['date'].max()}")
    print(f"   Avg events per active day: {events_df.groupby('date').size().mean():.1f}")

    output_file = os.path.join(CFG.OUTPUT_DIR, "events_labeled.csv")
    events_df.to_csv(output_file, index=False)
    print(f"\n💾 Saved: {output_file}")

    print(f"\n{'=' * 70}")
    print("OUTCOME DISTRIBUTION")
    print(f"{'=' * 70}")
    print(f"Good trades (follow-through): {events_df['good_trade'].sum()} ({events_df['good_trade'].mean() * 100:.1f}%)")
    print(f"Stop hits: {events_df['hit_sl'].sum()}")
    print(f"Target hits: {events_df['hit_tp'].sum()}")
    print(f"Persisted to time barrier: {events_df['persistence'].sum()}")
    print(f"Trailing exit >= {CFG.tp_r:.0f}R: {events_df['good_trade_trail'].sum()} "
          f"({events_df['good_trade_trail'].mean() * 100:.1f}%)")

    print(f"\n{'=' * 70}")
    print("R-MULTIPLE STATS (fixed 2R / -1R)")
    print(f"{'=' * 70}")
    print(events_df['r_multiple'].describe())

    print(f"\n{'=' * 70}")
    print("R-MULTIPLE STATS (trailing exit)")
    print(f"{'=' * 70}")
    print(events_df['trail_r'].describe())

    print(f"\n{'=' * 70}")
    print("BY SYMBOL (top 10)")
    print(f"{'=' * 70}")
    sym_stats = events_df.groupby('symbol').agg({
        'good_trade': ['count', 'mean'],
        'r_multiple': 'mean',
        'trail_r': 'mean',
    }).round(3)
    sym_stats.columns = ['count', 'win_rate', 'avg_r', 'avg_trail_r']
    sym_stats = sym_stats.sort_values('count', ascending=False)
    print(sym_stats.head(10))

    print(f"\n{'=' * 70}")
    print("EXIT REASONS")
    print(f"{'=' * 70}")
    print(events_df['exit_reason'].value_counts())

    if len(events_df) >= 100:
        print(f"\n{'=' * 70}")
        print("TRAINING MODEL")
        print(f"{'=' * 70}")
        train_model(events_df)

    print(f"\n{'=' * 70}")
    print("✅ PIPELINE COMPLETE")
    print(f"{'=' * 70}")
    print(f"Output directory: {CFG.OUTPUT_DIR}/")
    print(f"  - events_labeled.csv: All detected events with labels")
    print(f"  - model.pkl: Trained LightGBM model (if enough data)")
    print(f"  - feature_importance.csv: Feature rankings")

# ══════════════════════════════════════════════════════════════════════════════
# MODEL TRAINING
# ══════════════════════════════════════════════════════════════════════════════

def train_model(events_df):
    """Train LightGBM classifier on labeled events."""
    try:
        import lightgbm as lgb
        from sklearn.model_selection import train_test_split
        from sklearn.metrics import roc_auc_score
        import joblib
    except ImportError:
        print("LightGBM not installed. Install with: pip install lightgbm scikit-learn joblib")
        return

    feature_cols = [c for c in FEATURE_COLS if c in events_df.columns]
    missing = sorted(set(FEATURE_COLS) - set(feature_cols))
    if missing:
        print(f"⚠️  Missing feature columns (skipped): {missing}")

    X = events_df[feature_cols].astype(float).replace([np.inf, -np.inf], np.nan)
    y = events_df[CFG.target_col].astype(int)

    date_str = events_df['date'].astype(str)
    train_mask = (date_str >= CFG.train_start) & (date_str <= CFG.train_end)
    test_mask = (date_str >= CFG.test_start) & (date_str <= CFG.test_end)

    if train_mask.sum() < 50 or test_mask.sum() < 20:
        print("Insufficient data for time-based split. Using random split.")
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=0.3, random_state=42, stratify=y)
    else:
        X_train, X_test = X[train_mask], X[test_mask]
        y_train, y_test = y[train_mask], y[test_mask]
        print(f"Train: {len(X_train)} samples, Test: {len(X_test)} samples")

    # fill with TRAIN medians only
    med = X_train.median()
    X_train = X_train.fillna(med)
    X_test = X_test.fillna(med)

    if y_train.nunique() < 2:
        print("Training labels have a single class; skipping model.")
        return

    pos = int(y_train.sum())
    neg = len(y_train) - pos

    print(f"\nTraining LightGBM classifier (target = {CFG.target_col})...")
    model = lgb.LGBMClassifier(
        n_estimators=200,
        learning_rate=0.05,
        max_depth=6,
        num_leaves=31,
        scale_pos_weight=neg / max(pos, 1),
        random_state=42,
        verbose=-1,
    )
    model.fit(X_train, y_train)

    y_pred_proba = model.predict_proba(X_test)[:, 1]
    y_pred = model.predict(X_test)

    if y_test.nunique() > 1:
        auc = roc_auc_score(y_test, y_pred_proba)
        print(f"\n✅ Model AUC: {auc:.3f}")
        if auc > 0.55:
            print("   → Model has predictive power (>0.55)")
        if auc > 0.65:
            print("   → Strong predictive power (>0.65)")
    else:
        print("Test labels have a single class; AUC undefined.")

    importance = pd.DataFrame({
        'feature': feature_cols,
        'importance': model.feature_importances_,
    }).sort_values('importance', ascending=False)

    print(f"\n{'=' * 70}")
    print("TOP 10 FEATURES")
    print(f"{'=' * 70}")
    print(importance.head(10).to_string(index=False))

    joblib.dump(model, os.path.join(CFG.OUTPUT_DIR, "model.pkl"))
    importance.to_csv(os.path.join(CFG.OUTPUT_DIR, "feature_importance.csv"), index=False)

    test_results = events_df.loc[X_test.index].copy()
    test_results['predicted_proba'] = y_pred_proba
    test_results['predicted_good'] = y_pred
    test_results.to_csv(os.path.join(CFG.OUTPUT_DIR, "test_predictions.csv"), index=False)

    print(f"\n💾 Saved model and predictions to {CFG.OUTPUT_DIR}/")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "short":
        CFG.side = -1
        CFG.OUTPUT_DIR += "_short"
    main()