"""Per-symbol historical volatility profiles and own-history percentiles."""
from bisect import bisect_left, bisect_right, insort
from collections import deque

import numpy as np
import pandas as pd

from . import config as cfgmod
from . import data_quality as DQ
from . import metrics as MT


# ---------------------------------------------------------------------------
# Strictly-prior own-history midrank ECDF
# ---------------------------------------------------------------------------

def prior_percentiles(series, window="expanding", rolling_n=252):
    """Return (p, m) arrays for a metric series.

    p_i = (count(prior < x) + 0.5 * count(prior == x)) / m_i

    Only strictly prior valid observations of the same metric/lookback are
    used.  The current observation is excluded and no future value is touched.
    NaN stays NaN.  m_i is the count of prior valid observations.
    """
    vals = pd.to_numeric(pd.Series(series), errors="coerce").to_numpy(dtype=float)
    n = len(vals)
    p = np.full(n, np.nan)
    m = np.zeros(n, dtype=int)
    if n == 0:
        return p, m

    if window == "rolling_252":
        nwin = int(rolling_n)
        sorted_prior = []
        q = deque()
        for i, x in enumerate(vals):
            if np.isnan(x):
                continue
            if q:
                lo = bisect_left(sorted_prior, x)
                hi = bisect_right(sorted_prior, x)
                eq = hi - lo
                m[i] = len(q)
                p[i] = (lo + 0.5 * eq) / len(q)
            insort(sorted_prior, x)
            q.append(x)
            if len(q) > nwin:
                old = q.popleft()
                pos = bisect_left(sorted_prior, old)
                sorted_prior.pop(pos)
        return p, m

    # Expanding window (default)
    sorted_prior = []
    for i, x in enumerate(vals):
        if np.isnan(x):
            continue
        if sorted_prior:
            lo = bisect_left(sorted_prior, x)
            hi = bisect_right(sorted_prior, x)
            eq = hi - lo
            m[i] = len(sorted_prior)
            p[i] = (lo + 0.5 * eq) / len(sorted_prior)
        insort(sorted_prior, x)
    return p, m


def add_percentiles(df, metrics, config):
    """Add ``p_<metric>`` and ``m_<metric>`` columns for each metric."""
    out = df.copy()
    for met in metrics:
        if met not in out.columns:
            continue
        p, m = prior_percentiles(
            out[met].to_numpy(),
            window=config.percentile_window,
            rolling_n=config.rolling_percentile_n,
        )
        out[f"p_{met}"] = p
        out[f"m_{met}"] = m
    return out


DAILY_PERCENTILE_METRICS = (
    "rv20", "rv60", "rv252",
    "atr20_pct", "adr20_pct",
    "gap_abs20", "range_expansion_5_60", "rv5_rv20",
    "absret_autocorr60", "range_outlier_freq60",
    "downside_vol60", "upside_vol60", "semivol_ratio60",
    "rv_stability",
)

INTRADAY_PERCENTILE_METRICS = (
    "iv_rv20", "iv_rv60", "iv_fh_share20", "iv_gap_abs20",
)


# ---------------------------------------------------------------------------
# Frame builders
# ---------------------------------------------------------------------------

def build_daily_frame(sym, config=None, cutoff=None, calendar=None, actions=None):
    cfg = config or cfgmod.DEFAULT
    raw, adj, meta = DQ.load_symbol(sym, cfg, cutoff=cutoff, calendar=calendar, actions=actions)
    if raw is None or adj is None:
        return None, meta
    suspect = meta.get("suspect_dates") or []
    frame = MT.compute_daily(adj, cfg, suspect_dates=suspect)
    frame["close"] = raw["close"].astype(float).reindex(frame.index)
    metrics = [c for c in frame.columns if c not in ("close", "suspect_flag")]
    frame = add_percentiles(frame, metrics, cfg)
    frame.attrs["symbol"] = str(sym).upper()
    frame.attrs["meta"] = meta
    frame.attrs["config_hash"] = cfg.config_hash()
    return frame, meta


def build_intraday_frame(sym, config=None, cutoff=None, daily_close=None, actions=None,
                         suspect_dates=(), calendar=None):
    cfg = config or cfgmod.DEFAULT
    bars = DQ.load_intraday(sym)
    if bars is None or len(bars) == 0:
        return None, {"status": "missing_5m"}
    dates = pd.DatetimeIndex([pd.Timestamp(x.date()) for x in bars.index])
    if calendar is not None and len(calendar):
        bars = bars[dates.isin(pd.DatetimeIndex(calendar))]
        dates = dates[dates.isin(pd.DatetimeIndex(calendar))]
    if cutoff is not None:
        # Filter 5m bars by date <= cutoff (session dates only).
        bars = bars[dates <= pd.Timestamp(cutoff)]
    frame = MT.compute_intraday(bars, daily_close, cfg, suspect_dates=suspect_dates)
    if frame is None or frame.empty:
        return None, {"status": "empty_5m"}
    metrics = [m for m in INTRADAY_PERCENTILE_METRICS if m in frame.columns]
    frame = add_percentiles(frame, metrics, cfg)
    frame.attrs["symbol"] = str(sym).upper()
    frame.attrs["config_hash"] = cfg.config_hash()
    return frame, {"status": "ok"}


def compute_symbol(sym, config=None, cutoff=None, calendar=None, actions=None):
    """Compute and percentiles-align both daily and intraday frames for one symbol.

    Returns ``(daily_frame, intraday_frame, meta)``.  Also usable incrementally
    because each frame is indexed by date and only depends on the data up to
    the requested cutoff.
    """
    cfg = config or cfgmod.DEFAULT
    sym = str(sym).upper()
    raw, adj, meta = DQ.load_symbol(sym, cfg, cutoff=cutoff, calendar=calendar, actions=actions)
    if raw is None or adj is None:
        return None, None, meta

    suspect = meta.get("suspect_dates") or []
    daily = MT.compute_daily(adj, cfg, suspect_dates=suspect)
    daily["close"] = raw["close"].astype(float).reindex(daily.index)
    daily_metrics = [c for c in daily.columns if c not in ("close", "suspect_flag")]
    daily = add_percentiles(daily, daily_metrics, cfg)
    daily.attrs["symbol"] = sym
    daily.attrs["meta"] = meta
    daily.attrs["config_hash"] = cfg.config_hash()

    intraday = None
    imeta = {"status": "missing_5m"}
    bars = DQ.load_intraday(sym)
    if bars is not None and len(bars):
        dates = pd.DatetimeIndex([pd.Timestamp(x.date()) for x in bars.index])
        if calendar is not None and len(calendar):
            cal_idx = pd.DatetimeIndex(calendar)
            bars = bars[dates.isin(cal_idx)]
            dates = dates[dates.isin(cal_idx)]
        if cutoff is not None:
            bars = bars[dates <= pd.Timestamp(cutoff)]
        if len(bars):
            intraday = MT.compute_intraday(bars, adj["close"], cfg,
                                           suspect_dates=suspect)
            if intraday is not None and len(intraday):
                imetrics = [m for m in INTRADAY_PERCENTILE_METRICS if m in intraday.columns]
                intraday = add_percentiles(intraday, imetrics, cfg)
                intraday.attrs["symbol"] = sym
                intraday.attrs["config_hash"] = cfg.config_hash()
                imeta = {"status": "ok"}
            else:
                intraday = None
    meta["intraday_status"] = imeta.get("status", "unknown")
    return daily, intraday, meta


def _f(x):
    """JSON-safe float (None for NaN/inf)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v):
        return None
    return round(v, 4)


def _latest(frame, cutoff):
    if frame is None or len(frame) == 0:
        return None
    f = frame
    if cutoff is not None:
        f = f[f.index <= pd.Timestamp(cutoff)]
    if len(f) == 0:
        return None
    return f.iloc[-1]


def profile_payload(sym, config=None, cutoff=None, calendar=None, actions=None,
                    daily_frame=None, intraday_frame=None, meta=None):
    """Assemble one symbol's profile dict for the API."""
    cfg = config or cfgmod.DEFAULT
    sym = str(sym).upper()
    if daily_frame is None:
        daily_frame, meta = build_daily_frame(sym, cfg, cutoff=cutoff, calendar=calendar, actions=actions)
    if daily_frame is None:
        return {
            "symbol": sym, "status": "unavailable",
            "reason": (meta or {}).get("status", "no daily history"),
            "as_of": pd.Timestamp(cutoff).strftime("%Y-%m-%d") if cutoff is not None else None,
        }
    meta = meta or (daily_frame.attrs.get("meta") or {})
    if intraday_frame is None:
        adj_close = None
        try:
            # Use the adjusted close for gap comparison; fall back to raw close.
            raw, adj, _ = DQ.load_symbol(sym, cfg, cutoff=cutoff, calendar=calendar, actions=actions)
            adj_close = adj["close"] if adj is not None else None
        except Exception:
            adj_close = None
        intraday_frame, _ = build_intraday_frame(
            sym, cfg, cutoff=cutoff, daily_close=adj_close, actions=actions,
            suspect_dates=(meta or {}).get("suspect_dates", ()), calendar=calendar)

    # Always respect the requested as-of cutoff for counts and display,
    # even when the caller handed us a frame cached up to a later session.
    if cutoff is not None:
        ts = pd.Timestamp(cutoff)
        if daily_frame is not None and len(daily_frame):
            daily_frame = daily_frame[daily_frame.index <= ts]
            if len(daily_frame) == 0:
                return {"symbol": sym, "status": "unavailable",
                        "reason": "no completed session on or before cutoff",
                        "as_of": ts.strftime("%Y-%m-%d")}
        if intraday_frame is not None and len(intraday_frame):
            intraday_frame = intraday_frame[intraday_frame.index <= ts]

    drow = _latest(daily_frame, cutoff)
    irow = _latest(intraday_frame, cutoff) if intraday_frame is not None else None

    daily_sessions = int(len(daily_frame)) if daily_frame is not None else 0
    first_date = daily_frame.index[0].strftime("%Y-%m-%d") if daily_sessions else None
    last_date = drow.name.strftime("%Y-%m-%d") if drow is not None else None

    if intraday_frame is not None and len(intraday_frame):
        valid_sessions = int(intraday_frame["iv_valid_session"].sum())
        i_first = intraday_frame.index[0].strftime("%Y-%m-%d")
        i_last = intraday_frame.index[-1].strftime("%Y-%m-%d")
        i_bars_median = _f(intraday_frame["iv_bars"].tail(20).median())
    else:
        valid_sessions, i_first, i_last, i_bars_median = 0, None, None, None

    daily_conf = cfgmod.confidence_label(daily_sessions, cfg.confidence_thresholds)
    intraday_conf = cfgmod.confidence_label(valid_sessions, cfg.confidence_thresholds) if valid_sessions else "none"

    d = drow.to_dict() if drow is not None else {}
    i = irow.to_dict() if irow is not None else {}

    # Metric payload: daily and intraday kept visibly separate.
    daily_metrics_keys = [
        "rv20", "rv60", "rv252", "atr20_pct", "adr20_pct", "gap_abs20",
        "range_expansion_5_60", "rv5_rv20", "downside_vol60", "upside_vol60",
        "semivol_ratio60", "absret_autocorr60", "range_outlier_freq60", "rv_stability",
    ]
    intraday_metrics_keys = ["iv_rv20", "iv_rv60", "iv_fh_share20", "iv_gap_abs20"]

    metrics = {}
    for k in daily_metrics_keys:
        if k in d:
            metrics[k] = _f(d.get(k))
    for k in intraday_metrics_keys:
        if k in d:
            # Guard against a name appearing in both frames.
            continue
        if k in i:
            metrics[k] = _f(i.get(k))
    if "iv_fh_share20" in metrics:
        # Documented profile alias for the first-hour variance share.
        metrics["iv_first_hour_share"] = metrics["iv_fh_share20"]

    percentiles = {}
    for k in daily_metrics_keys + intraday_metrics_keys:
        pk, mk = f"p_{k}", f"m_{k}"
        src = d if pk in d else (i if pk in i else None)
        if src is None:
            continue
        mval = src.get(mk)
        m_int = int(mval) if mval is not None and np.isfinite(mval) else 0
        percentiles[k] = {
            "p": _f(src.get(pk)),
            "m": m_int,
            "confidence": cfgmod.confidence_label(m_int, cfg.confidence_thresholds) if m_int else "none",
            "window": cfg.percentile_window,
        }

    flags = []
    if meta.get("suspect_dates"):
        flags.append("suspect_corporate_action")
    if valid_sessions and intraday_conf in ("none", "very_low", "low"):
        flags.append("short_intraday_history")
    dn, up = metrics.get("downside_vol60"), metrics.get("upside_vol60")
    if dn is not None and up is not None and dn > 1.5 * up:
        flags.append("downside_dominated")
    exp = metrics.get("range_expansion_5_60")
    if exp is not None:
        if exp < 0.85:
            flags.append("volatility_contracting")
        elif exp > 1.15:
            flags.append("volatility_expanding")

    return {
        "symbol": sym,
        "status": "ok",
        "as_of": last_date,
        "close": _f(d.get("close")),
        "history": {
            "daily_sessions": daily_sessions,
            "first_daily_date": first_date,
            "last_daily_date": last_date,
            "five_m_sessions": valid_sessions,
            "first_5m_date": i_first,
            "last_5m_date": i_last,
            "five_m_bars_median": i_bars_median,
            "daily_confidence": daily_conf,
            "intraday_confidence": intraday_conf,
            "corporate_action_status": meta.get("corporate_action_status"),
            "suspect_dates": meta.get("suspect_dates", []),
            "config_hash": cfg.config_hash(),
            "percentile_window": cfg.percentile_window,
        },
        "metrics": metrics,
        "intraday": {
            "iv_rv20": _f(i.get("iv_rv20")),
            "iv_rv60": _f(i.get("iv_rv60")),
            "iv_fh_share20": _f(i.get("iv_fh_share20")),
            "iv_gap_abs20": _f(i.get("iv_gap_abs20")),
            "iv_bars_median": i_bars_median,
            "confidence": intraday_conf,
        },
        "percentiles": percentiles,
        "confidence": {
            "daily": daily_conf,
            "intraday": intraday_conf,
        },
        "flags": flags,
    }
