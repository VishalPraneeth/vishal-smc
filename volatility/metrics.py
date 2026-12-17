"""Pure volatility metric functions.

All functions take sorted, cleaned per-symbol frames indexed by trading date.
They never fetch data and never fill missing sessions.  A rolling metric returns
NaN until its full window is available.
"""
import math

import numpy as np
import pandas as pd

TRADING_DAYS = 252


# ---------------------------------------------------------------------------
# Basic helpers
# ---------------------------------------------------------------------------

def log_returns(close):
    close = pd.to_numeric(close, errors="coerce").astype(float)
    r = np.log(close / close.shift(1))
    return r.replace([np.inf, -np.inf], np.nan)


def rolling_rv(close, window, annualization=TRADING_DAYS):
    """Annualized realized volatility (%) from daily log returns."""
    r = log_returns(close)
    mean_sq = r.pow(2).rolling(window, min_periods=window).mean()
    return np.sqrt(mean_sq * annualization) * 100.0


def atr_pct(df, window=20):
    """ATR(window) as percentage of the same-day close.

    Uses the adjusted OHLC frame; the true range spans the prior close.
    """
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev).abs(),
        (low - prev).abs(),
    ], axis=1).max(axis=1)
    atr = tr.rolling(window, min_periods=window).mean()
    return atr / close * 100.0


def adr_pct(df, window=20):
    """Average daily high-low range as percentage of close."""
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    rng = (high - low) / close * 100.0
    return rng.rolling(window, min_periods=window).mean()


def parkinson_vol(df, window=20, annualization=TRADING_DAYS):
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    hl = np.log(high / low).pow(2)
    mean_hl = hl.rolling(window, min_periods=window).mean()
    return np.sqrt(mean_hl / (4.0 * math.log(2.0)) * annualization) * 100.0


def garman_klass_vol(df, window=20, annualization=TRADING_DAYS):
    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    c = df["close"].astype(float)
    term = 0.5 * np.log(h / l).pow(2) - (2.0 * math.log(2.0) - 1.0) * np.log(c / o).pow(2)
    mean_term = term.rolling(window, min_periods=window).mean()
    return np.sqrt(mean_term.clip(lower=0.0) * annualization) * 100.0


def semi_vol(close, window=60, side="down", annualization=TRADING_DAYS):
    """Downside or upside realized semivolatility (%)."""
    r = log_returns(close)
    if side == "down":
        x = r.where(r < 0, 0.0)
    else:
        x = r.where(r > 0, 0.0)
    mean_sq = x.pow(2).rolling(window, min_periods=window).mean()
    return np.sqrt(mean_sq * annualization) * 100.0


def gap_abs_pct(df, window=20):
    """Mean absolute overnight gap (%), open vs prior close."""
    close = df["close"].astype(float)
    op = df["open"].astype(float)
    gap = np.log(op / close.shift(1)).abs() * 100.0
    return gap.rolling(window, min_periods=window).mean()


def range_expansion(df, short=5, long=60):
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    rng = (high - low) / close * 100.0
    s = rng.rolling(short, min_periods=short).mean()
    l = rng.rolling(long, min_periods=long).mean()
    return s / l.replace(0.0, np.nan)


def rv_ratio(close, short=5, long=20, annualization=TRADING_DAYS):
    s = rolling_rv(close, short, annualization)
    l = rolling_rv(close, long, annualization)
    return s / l.replace(0.0, np.nan)


def absret_autocorr(close, window=60):
    """Lag-1 autocorrelation of absolute daily returns (clustering proxy)."""
    a = log_returns(close).abs()
    x = a
    y = a.shift(1)
    mx = x.rolling(window, min_periods=window).mean()
    my = y.rolling(window, min_periods=window).mean()
    vx = x.rolling(window, min_periods=window).var()
    vy = y.rolling(window, min_periods=window).var()
    cov = (x * y).rolling(window, min_periods=window).mean() - mx * my
    out = cov / np.sqrt(vx * vy)
    return out.replace([np.inf, -np.inf], np.nan)


def range_outlier_freq(df, window=60, mult=2.0):
    """Share of sessions whose range exceeds ``mult`` times the trailing median."""
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    rng = high - low
    med = rng.shift(1).rolling(window, min_periods=window).median()
    flag = (rng > mult * med).astype(float).where(med.notna())
    return flag.rolling(window, min_periods=window).mean()


def rv_stability(rv_series, window=60):
    """Higher means a more stable volatility regime (1 / (1 + std of log RV))."""
    lr = np.log(rv_series.replace(0.0, np.nan))
    sd = lr.rolling(window, min_periods=window).std()
    return 1.0 / (1.0 + sd)


# ---------------------------------------------------------------------------
# Suspect corporate-action windows
# ---------------------------------------------------------------------------

def suspect_positions(index, suspect_dates):
    suspect = set()
    for d in suspect_dates or ():
        try:
            suspect.add(pd.Timestamp(d))
        except Exception:
            continue
    return [i for i, d in enumerate(index) if pd.Timestamp(d) in suspect]


def _mask_suspect(series, bad_pos, rows_needed):
    """Set NaN where the metric window includes a suspect jump row.

    ``rows_needed`` is the number of rows the metric consumes, including the
    current row.  For a return window of ``w`` returns that is ``w + 1`` rows.
    """
    if not bad_pos:
        return series
    n = len(series)
    bad = np.zeros(n, dtype=float)
    for i in bad_pos:
        if 0 <= i < n:
            bad[i] = 1.0
    span = max(1, int(rows_needed))
    # trailing max over [i-span+1, i]
    c = np.concatenate([[0.0], np.cumsum(bad)])
    out = series.copy()
    vals = out.to_numpy(copy=True)
    for i in range(n):
        lo = max(0, i - span + 1)
        if c[i + 1] - c[lo] > 0:
            vals[i] = np.nan
    return pd.Series(vals, index=series.index, name=series.name)


# ---------------------------------------------------------------------------
# Daily metric panel
# ---------------------------------------------------------------------------

def compute_daily(df, config, suspect_dates=(), include_diagnostics=True):
    """Compute all daily metrics for one cleaned, adjusted symbol frame.

    Returns a DataFrame indexed by the same dates.  Metrics that need a full
    window are NaN before the window is available.  Windows touching a suspect
    corporate-action jump are also NaN.
    """
    ann = config.annualization_days
    out = pd.DataFrame(index=df.index)
    close = df["close"]

    for w in config.rv_windows:
        s = rolling_rv(close, w, ann)
        out[f"rv{w}"] = _mask_suspect(s, suspect_positions(df.index, suspect_dates), w + 1)

    aw = config.atr_window
    out[f"atr{aw}_pct"] = _mask_suspect(atr_pct(df, aw), suspect_positions(df.index, suspect_dates), aw + 1)
    dw = config.adr_window
    out[f"adr{dw}_pct"] = _mask_suspect(adr_pct(df, dw), suspect_positions(df.index, suspect_dates), dw)

    if include_diagnostics:
        out[f"parkinson{dw}"] = _mask_suspect(parkinson_vol(df, dw, ann), suspect_positions(df.index, suspect_dates), dw)
        out[f"gk{dw}"] = _mask_suspect(garman_klass_vol(df, dw, ann), suspect_positions(df.index, suspect_dates), dw)

    out[f"gap_abs{config.adr_window}"] = _mask_suspect(
        gap_abs_pct(df, config.adr_window), suspect_positions(df.index, suspect_dates), config.adr_window + 1)

    out["range_expansion_5_60"] = _mask_suspect(
        range_expansion(df, 5, 60), suspect_positions(df.index, suspect_dates), 60)
    out["rv5_rv20"] = _mask_suspect(
        rv_ratio(close, 5, 20, ann), suspect_positions(df.index, suspect_dates), 21)
    out["absret_autocorr60"] = _mask_suspect(
        absret_autocorr(close, 60), suspect_positions(df.index, suspect_dates), 61)
    out["range_outlier_freq60"] = _mask_suspect(
        range_outlier_freq(df, 60), suspect_positions(df.index, suspect_dates), 61)
    out["downside_vol60"] = _mask_suspect(
        semi_vol(close, 60, "down", ann), suspect_positions(df.index, suspect_dates), 61)
    out["upside_vol60"] = _mask_suspect(
        semi_vol(close, 60, "up", ann), suspect_positions(df.index, suspect_dates), 61)
    out["semivol_ratio60"] = out["downside_vol60"] / out["upside_vol60"].replace(0.0, np.nan)
    out["rv_stability"] = rv_stability(out["rv20"] if "rv20" in out else rolling_rv(close, 20, ann), 60)
    out["suspect_flag"] = False
    for i in suspect_positions(df.index, suspect_dates):
        out.iloc[i, out.columns.get_loc("suspect_flag")] = True
    return out


# ---------------------------------------------------------------------------
# Intraday 5-minute metrics
# ---------------------------------------------------------------------------

def _tz_ist(idx):
    idx = pd.to_datetime(idx)
    if getattr(idx, "tz", None) is not None:
        return idx.tz_convert("Asia/Kolkata")
    return idx.tz_localize("Asia/Kolkata")


def intraday_session_stats(bars, config):
    """Per-session 5m statistics from raw 5m bars.

    Returns a DataFrame indexed by session date with bars, rv, fh_share and
    gap (if a prior daily close mapping is supplied separately).
    """
    if bars is None or len(bars) == 0:
        return pd.DataFrame()
    b = bars.copy()
    b.index = _tz_ist(b.index)
    b = b[~b.index.duplicated(keep="first")].sort_index()
    # Only regular session clock times: 09:15 through 15:25 bar starts.
    mins = b.index.hour * 60 + b.index.minute
    b = b[(mins >= 9 * 60 + 15) & (mins <= 15 * 60 + 25)]
    if b.empty:
        return pd.DataFrame()
    b["_date"] = b.index.date
    stats = []
    for d, g in b.groupby("_date"):
        g = g.sort_index()
        n = len(g)
        c = g["close"].astype(float)
        r = np.log(c / c.shift(1)).dropna()
        var_bar = float((r ** 2).mean()) if len(r) else np.nan
        # first 12 bars = 09:15..10:10 starts, covering the first hour
        fh = g.iloc[:12]
        fr = np.log(fh["close"].astype(float) / fh["close"].astype(float).shift(1)).dropna()
        fh_sq_sum = float((fr ** 2).sum())
        all_sq_sum = float((r ** 2).sum())
        fh_share = (fh_sq_sum / all_sq_sum) if all_sq_sum > 0 else np.nan
        first_open = float(g["open"].astype(float).iloc[0])
        stats.append({
            "date": pd.Timestamp(d),
            "bars": n,
            "var_bar": var_bar,
            "fh_share": fh_share,
            "first_open": first_open,
            "high": float(g["high"].astype(float).max()),
            "low": float(g["low"].astype(float).min()),
        })
    return pd.DataFrame(stats).set_index("date").sort_index() if stats else pd.DataFrame()


def compute_intraday(bars, daily_close, config, suspect_dates=()):
    """Aggregate per-session 5m stats into the intraday metric frame.

    Sessions with fewer than ``special_session_min_bar_ratio`` of the expected
    bars are excluded from intraday realized volatility.  No session is filled.
    Suspicious unverified corporate-action dates mask the rolling windows that
    include them, just as on the daily side.
    """
    sess = intraday_session_stats(bars, config)
    if sess.empty:
        return pd.DataFrame()
    expected = config.intraday_bars_per_day
    min_bars = int(math.ceil(config.special_session_min_bar_ratio * expected))
    valid = sess[sess["bars"] >= min_bars].copy()

    # Overnight gap: first 5m open vs prior available daily close.
    if daily_close is not None and len(daily_close):
        dc = daily_close.astype(float).sort_index()
        idx = pd.DatetimeIndex([pd.Timestamp(d) for d in dc.index])
        prev_map = {}
        prev = None
        for d, c in zip(idx, dc.to_numpy()):
            prev_map[pd.Timestamp(d).normalize()] = prev
            prev = c
        def _prev(d):
            key = pd.Timestamp(d).normalize()
            if key in prev_map:
                return prev_map[key]
            # prior close is the latest daily date strictly before this session
            prior = idx[idx < key]
            return float(dc.loc[prior[-1]]) if len(prior) else np.nan
        valid["prev_close"] = [_prev(d) for d in valid.index]
    else:
        valid["prev_close"] = np.nan
    valid["gap_abs"] = np.log(valid["first_open"] / valid["prev_close"]).abs() * 100.0

    ann = config.annualization_days
    w = config.intraday_window
    wl = config.intraday_long_window
    out = pd.DataFrame(index=sess.index)
    out["iv_bars"] = sess["bars"]
    out["iv_valid_session"] = sess["bars"] >= min_bars

    v = valid
    bad_pos = suspect_positions(v.index, suspect_dates)
    # Mean per-bar variance over the trailing w valid sessions, annualized by
    # bars per day * trading days.  Reindex to all sessions so dates align.
    def _roll(col, win, how="mean", mask=True):
        r = getattr(v[col].rolling(win, min_periods=win), how)()
        if mask:
            r = _mask_suspect(r, bad_pos, win)
        return r.reindex(out.index)

    out[f"iv_rv{w}"] = np.sqrt(_roll("var_bar", w) * expected * ann) * 100.0
    out[f"iv_rv{wl}"] = np.sqrt(_roll("var_bar", wl) * expected * ann) * 100.0
    out[f"iv_fh_share{w}"] = _roll("fh_share", w)
    out[f"iv_gap_abs{w}"] = _roll("gap_abs", w)
    out[f"iv_sessions{w}"] = _roll("var_bar", w, "count", mask=False)
    out[f"iv_sessions{wl}"] = _roll("var_bar", wl, "count", mask=False)
    out["iv_bars_median"] = sess["bars"].rolling(w, min_periods=1).median()
    return out
