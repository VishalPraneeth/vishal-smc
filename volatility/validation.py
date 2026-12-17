"""Self-checks for the standalone Historical Volatility Analytics layer.

Run ``python -m volatility.validation`` for a fast, dependency-free validation
report.  All checks are synthetic/local: no network, no shared ranking engines.
"""
from bisect import bisect_left, bisect_right
import math

import numpy as np
import pandas as pd

from . import config as CFG
from . import metrics as MT
from . import profile as PF
from . import ranking as RK


def _brute_prior_percentile(values):
    """O(n*m) reference implementation of the strictly-prior midrank ECDF."""
    out = []
    m = []
    for i, x in enumerate(values):
        if not np.isfinite(x):
            out.append(np.nan)
            m.append(0)
            continue
        prior = [y for y in values[:i] if np.isfinite(y)]
        if not prior:
            out.append(np.nan)
            m.append(0)
            continue
        lt = sum(1 for y in prior if y < x)
        eq = sum(1 for y in prior if y == x)
        out.append((lt + 0.5 * eq) / len(prior))
        m.append(len(prior))
    return np.array(out), np.array(m)


def check_percentiles():
    rng = np.random.default_rng(42)
    # random + tie-heavy + NaNs
    values = np.concatenate([
        rng.integers(0, 8, 180).astype(float),
        [np.nan] * 6,
        rng.normal(50, 5, 120),
    ])
    rng.shuffle(values)
    for window, n in (("expanding", 252), ("rolling_252", 40)):
        p, m = PF.prior_percentiles(pd.Series(values), window=window, rolling_n=n)
        if window == "expanding":
            bp, bm = _brute_prior_percentile(values)
        else:
            bp = np.full(len(values), np.nan)
            bm = np.zeros(len(values), dtype=int)
            for i, x in enumerate(values):
                if not np.isfinite(x):
                    continue
                prior = [y for y in values[:i] if np.isfinite(y)][-n:]
                if prior:
                    lt = sum(1 for y in prior if y < x)
                    eq = sum(1 for y in prior if y == x)
                    bp[i] = (lt + 0.5 * eq) / len(prior)
                    bm[i] = len(prior)
        assert np.allclose(p, bp, atol=1e-12, equal_nan=True), f"{window} percentile mismatch"
        assert np.array_equal(m, bm), f"{window} m mismatch"
        finite = p[np.isfinite(p)]
        assert finite.size == 0 or (finite.min() >= 0 and finite.max() <= 1)
    return {"percentile_expanding": "ok", "percentile_rolling": "ok"}


def check_causality_and_determinism():
    rng = np.random.default_rng(7)
    n = 320
    idx = pd.bdate_range("2024-01-01", periods=n)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.012, n)))
    frame = pd.DataFrame({
        "open": close * np.exp(rng.normal(0, 0.002, n)),
        "high": close * (1 + np.abs(rng.normal(0, 0.008, n))),
        "low": close * (1 - np.abs(rng.normal(0, 0.008, n))),
        "close": close, "volume": 1000.0,
    }, index=idx)
    cfg = CFG.VolConfig()
    a = MT.compute_daily(frame, cfg)
    a = PF.add_percentiles(a, [c for c in a.columns], cfg)
    b = MT.compute_daily(frame.copy(), cfg)
    b = PF.add_percentiles(b, [c for c in b.columns], cfg)
    pd.testing.assert_frame_equal(a, b)
    # Perturb rows strictly after a cutoff and check everything through it.
    cut = 160
    pert = frame.copy()
    pert.iloc[cut:, :] = pert.iloc[cut:, :] * 1.5
    c = MT.compute_daily(pert, cfg)
    c = PF.add_percentiles(c, [x for x in c.columns], cfg)
    pd.testing.assert_frame_equal(a.iloc[:cut], c.iloc[:cut])
    return {"determinism": "ok", "strictly_prior_causality": "ok"}


def check_confidence_and_history():
    labels = {m: CFG.confidence_label(m) for m in (0, 19, 20, 59, 60, 119, 120, 249, 250, 999)}
    assert labels[0] == "none" and labels[19] == "none"
    assert labels[20] == "very_low" and labels[59] == "very_low"
    assert labels[60] == "low" and labels[119] == "low"
    assert labels[120] == "medium" and labels[249] == "medium"
    assert labels[250] == "high"
    # No full window -> no fabricated value.
    s = pd.Series(np.linspace(10, 20, 20))
    rv = MT.rolling_rv(s, 20)
    assert rv.isna().all()
    return {"confidence_thresholds": "ok", "no_fabricated_volatility": "ok"}


def check_ranking_invariants():
    rows = []
    for i, (sym, val, m) in enumerate([("A", 10.0, 500), ("B", 30.0, 500), ("C", 30.0, 500), ("D", 5.0, 50)]):
        rows.append({"symbol": sym, "value": val, "p": val / 100.0, "m": m,
                     "confidence": CFG.confidence_label(m), "daily_confidence": CFG.confidence_label(m),
                     "intraday_confidence": "none", "history_sessions": m + 20, "close": 100.0, "flags": []})
    out = RK.rank_rows(rows, "absolute_rv", lookback=20)
    assert [r["symbol"] for r in out["rows"]] == ["B", "C", "A", "D"]
    assert out["rows"][0]["rank"] == 1.5 and out["rows"][1]["rank"] == 1.5
    assert out["rows"][3]["rank"] == 4
    rel = RK.rank_rows([dict(r, value=r["p"]) for r in rows], "relative", lookback=20)
    assert "D" not in [r["symbol"] for r in rel["rows"]]
    assert rel["excluded"] == 1
    # Missing stays missing, not zero.
    rows.append({"symbol": "E", "value": None, "m": 0, "confidence": "none",
                 "daily_confidence": "none", "intraday_confidence": "none", "history_sessions": 0,
                 "close": 100.0, "flags": []})
    out2 = RK.rank_rows(rows, "absolute_rv", lookback=20)
    assert out2["total"] == 4 and out2["excluded"] == 1
    return {"ranking_ties": "ok", "relative_min_m": "ok", "missing_not_zero": "ok"}


def check_intraday_short_session():
    days = pd.bdate_range("2026-12-01", periods=4)
    frames = []
    for i, d in enumerate(days):
        n = 50 if i == 2 else 75
        start = pd.Timestamp(d, tz="Asia/Kolkata") + pd.Timedelta(hours=9, minutes=15)
        ts = pd.date_range(start, periods=n, freq="5min")
        close = 100 * np.exp(np.cumsum(np.full(n, 0.001)))
        frames.append(pd.DataFrame({
            "open": np.r_[100.0, close[:-1]], "high": close * 1.001,
            "low": close * 0.999, "close": close, "volume": 10.0,
        }, index=ts))
    bars = pd.concat(frames)
    cfg = CFG.VolConfig(intraday_window=2)
    out = MT.compute_intraday(bars, None, cfg)
    assert int(out["iv_valid_session"].sum()) == 3
    assert not bool(out.iloc[2]["iv_valid_session"])
    return {"short_session_excluded": "ok"}


def run():
    result = {}
    result.update(check_percentiles())
    result.update(check_causality_and_determinism())
    result.update(check_confidence_and_history())
    result.update(check_ranking_invariants())
    result.update(check_intraday_short_session())
    return result


if __name__ == "__main__":
    import json
    print(json.dumps(run(), indent=2, sort_keys=True))
