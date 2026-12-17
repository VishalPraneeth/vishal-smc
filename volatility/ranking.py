"""Cross-sectional volatility rankings.

Rankings are calculated from the stored per-symbol profiles only.  They never
read Smart Money, Market Leaders or Vishal ranking state.
"""
import numpy as np
import pandas as pd

from . import config as cfgmod

VIEWS = {
    "absolute_rv": {
        "label": "Absolute RV",
        "kind": "value",
        "metric": "rv{lookback}",
        "default_lookback": 20,
        "description": "Annualized close-to-close realized volatility, highest first.",
    },
    "atr": {
        "label": "ATR %",
        "kind": "value",
        "metric": "atr20_pct",
        "description": "ATR(20) as percentage of close, highest first.",
    },
    "adr": {
        "label": "Average daily range",
        "kind": "value",
        "metric": "adr20_pct",
        "description": "Average daily high-low range percentage, highest first.",
    },
    "intraday": {
        "label": "Intraday volatility",
        "kind": "value",
        "metric": "iv_rv20",
        "description": "Annualized 5-minute realized volatility, highest first.",
    },
    "relative": {
        "label": "Own-history percentile",
        "kind": "percentile",
        "metric": "p_rv{lookback}",
        "default_lookback": 20,
        "description": "Strictly-prior own-history percentile of RV, highest first.",
    },
    "expansion": {
        "label": "Volatility expansion",
        "kind": "value",
        "metric": "range_expansion_5_60",
        "description": "5-day average range divided by 60-day average range.",
    },
    "downside": {
        "label": "Downside volatility",
        "kind": "value",
        "metric": "downside_vol60",
        "description": "Downside realized semivolatility over 60 sessions.",
    },
    "stability": {
        "label": "Volatility stability",
        "kind": "value",
        "metric": "rv_stability",
        "description": "1 / (1 + std of log RV20 over 60 sessions); higher is more stable.",
    },
}


def view_spec(view, lookback=None):
    spec = VIEWS.get(view)
    if spec is None:
        raise ValueError(f"unknown volatility view: {view}")
    lb = spec.get("default_lookback")
    if "{lookback}" in spec["metric"]:
        lb = int(lookback or lb)
        metric = spec["metric"].format(lookback=lb)
    else:
        metric = spec["metric"]
    return dict(spec, view=view, metric=metric, lookback=lb)


def rank_percentile(rank_series, n):
    if n <= 1:
        return pd.Series([1.0 if n else np.nan], index=rank_series.index)
    return (n - rank_series) / (n - 1)


def robust_z(values, is_percentile=False):
    """Robust z with log transform + 1/99 winsorization for positive levels."""
    x = pd.to_numeric(pd.Series(values), errors="coerce").astype(float)
    if is_percentile:
        arr = x.to_numpy()
    else:
        arr = np.log(x.where(x > 0).to_numpy())
    finite = arr[np.isfinite(arr)]
    out = np.full(len(arr), np.nan)
    if len(finite) == 0:
        return pd.Series(out, index=x.index)
    lo, hi = np.percentile(finite, [1, 99])
    w = np.clip(arr, lo, hi)
    med = np.nanmedian(w)
    mad = np.nanmedian(np.abs(w - med))
    if not np.isfinite(mad) or mad == 0:
        out = np.where(np.isfinite(w), 0.0, np.nan)
    else:
        out = 0.6745 * (w - med) / mad
    return pd.Series(out, index=x.index)


def rank_rows(rows, view, lookback=None, min_conf="none", limit=None, config=None):
    """Rank a list of row dicts for one independent volatility view.

    Each input row must contain: symbol, close, value, p, m, confidence,
    daily_confidence, intraday_confidence, history_sessions.
    """
    cfg = config or cfgmod.DEFAULT
    spec = view_spec(view, lookback)
    min_rank = cfgmod.CONFIDENCE_ORDER.index(min_conf) if min_conf in cfgmod.CONFIDENCE_ORDER else 0

    eligible = []
    excluded = 0
    for r in rows:
        v = r.get("value")
        if v is None or not np.isfinite(v):
            excluded += 1
            continue
        conf = str(r.get("confidence") or "none")
        if cfgmod.CONFIDENCE_ORDER.index(conf) < min_rank:
            excluded += 1
            continue
        # Relative ranking requires sufficient own-history observations.
        if spec["kind"] == "percentile" and int(r.get("m") or 0) < cfg.percentile_min_rank_m:
            excluded += 1
            continue
        eligible.append(dict(r))

    if not eligible:
        return {
            "view": spec["view"], "label": spec["label"], "metric": spec["metric"],
            "lookback": spec["lookback"], "kind": spec["kind"],
            "description": spec["description"], "rows": [], "excluded": excluded,
            "total": 0, "config_hash": cfg.config_hash(),
        }

    df = pd.DataFrame(eligible)
    values = pd.to_numeric(df["value"], errors="coerce").astype(float)
    # Highest value = rank 1.  Ties get average ranks.
    ranks = values.rank(ascending=False, method="average")
    n = len(df)
    pct = rank_percentile(ranks, n)
    z = robust_z(values, is_percentile=(spec["kind"] == "percentile"))
    df["rank"] = ranks.astype(int) if (ranks == ranks.round()).all() else ranks
    df["percentile"] = pct.round(6)
    df["z"] = z.round(4)
    df = df.sort_values(["rank", "symbol"])
    if limit:
        df = df.head(int(limit))

    out_rows = []
    for _, r in df.iterrows():
        out_rows.append({
            "rank": int(r["rank"]) if float(r["rank"]).is_integer() else round(float(r["rank"]), 1),
            "symbol": r["symbol"],
            "close": r.get("close"),
            "value": round(float(r["value"]), 4),
            "percentile": round(float(r["percentile"]), 6),
            "z": round(float(r["z"]), 4) if pd.notna(r["z"]) else None,
            "p_own_history": round(float(r["p"]), 6) if r.get("p") is not None and pd.notna(r.get("p")) else None,
            "pct_own_history": round(float(r["p"]), 6) if r.get("p") is not None and pd.notna(r.get("p")) else None,
            "percentile_rank": round(float(r["percentile"]), 6),
            "m": int(r.get("m") or 0),
            "status": "ok",
            "confidence": r.get("confidence"),
            "daily_confidence": r.get("daily_confidence"),
            "intraday_confidence": r.get("intraday_confidence"),
            "history_sessions": int(r.get("history_sessions") or 0),
            "flags": r.get("flags") or [],
        })
    return {
        "view": spec["view"], "label": spec["label"], "metric": spec["metric"],
        "lookback": spec["lookback"], "kind": spec["kind"],
        "description": spec["description"], "rows": out_rows,
        "excluded": excluded, "total": n, "config_hash": cfg.config_hash(),
    }
