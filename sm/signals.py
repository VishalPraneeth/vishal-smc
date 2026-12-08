"""Independent v2 signal scoring. Scores are ranking heuristics, not probabilities."""
from __future__ import annotations

import math
import numpy as np
import pandas as pd

WEIGHTS = {"momentum": 25.0, "participation": 30.0, "structure": 25.0, "context": 20.0}


def _clip(x, lo=-1.0, hi=1.0):
    try:
        return max(lo, min(hi, float(x)))
    except (TypeError, ValueError):
        return 0.0


def _safe_float(x):
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _last_return(df, bars):
    if df is None or len(df) <= bars:
        return None
    return float((df["close"].iloc[-1] / df["close"].iloc[-1-bars] - 1) * 100)


def _momentum(df, daily_range=None):
    if df is None or len(df) < 4:
        return None, {}
    r5, r15 = _last_return(df, 1), _last_return(df, 3)
    if r5 is None or r15 is None:
        return None, {}
    atr = _safe_float(df["high"].sub(df["low"]).tail(14).mean())
    scale = max((daily_range or 2.0) / 6.0, 0.08)
    score = _clip(0.55 * math.tanh(r5 / scale) + 0.45 * math.tanh(r15 / max(scale * 1.7, 0.12)))
    return score, {"ret_5m_pct": round(r5, 3), "ret_15m_pct": round(r15, 3), "bar_range_mean": atr}


def _participation(df, oi):
    parts, meta = [], {}
    if df is not None and "volume" in df and len(df) >= 7:
        v = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
        baseline = float(v.iloc[-21:-1].median()) if len(v) >= 21 else float(v.iloc[:-1].median())
        current = float(v.iloc[-1])
        if baseline > 0:
            rv = current / baseline
            # Participation direction comes from the current candle, not inferred aggressor flow.
            direction = 1 if df["close"].iloc[-1] >= df["open"].iloc[-1] else -1
            parts.append(_clip(math.log(max(rv, 0.05), 2) / 2) * direction)
            meta.update({"bar_volume": current, "relative_volume_vs_recent_bars": round(rv, 2)})
    # OI contract: same instrument/expiry snapshots, with current_oi and previous_oi.
    if isinstance(oi, dict):
        cur, prev = _safe_float(oi.get("current_oi")), _safe_float(oi.get("previous_oi"))
        price_change = _safe_float(oi.get("price_change_pct"))
        cur_exp = oi.get("current_expiry") or oi.get("expiry")
        prev_exp = oi.get("previous_expiry") or oi.get("expiry")
        age = _safe_float(oi.get("snapshot_age_seconds"))
        same_contract = bool(cur_exp and prev_exp and cur_exp == prev_exp)
        fresh = age is None or age <= 300
        if cur is not None and prev and prev > 0 and price_change is not None and same_contract and fresh:
            oi_change = (cur / prev - 1) * 100
            if abs(oi_change) >= 0.05:
                # Price/OI quadrant: buildup vs unwinding. Sign follows directional interpretation.
                if price_change > 0:
                    oi_score = 1 if oi_change > 0 else 0.35
                    label = "long_buildup" if oi_change > 0 else "short_covering"
                else:
                    oi_score = -1 if oi_change > 0 else -0.35
                    label = "short_buildup" if oi_change > 0 else "long_unwinding"
                parts.append(oi_score)
                meta.update({"oi_change_pct": round(oi_change, 2), "oi_signal": label,
                             "oi_expiry": oi.get("expiry"), "oi_source": oi.get("source")})
    if not parts:
        return None, meta
    return float(np.mean(parts)), meta


def _structure(reading):
    if not isinstance(reading, dict):
        return None, {}
    score, facts = [], {}
    st = reading.get("structure", {}).get("last")
    if st:
        age = bool(st.get("today"))
        direction = 1 if st.get("dir") == "bull" else -1
        score.append(direction * (1.0 if st.get("type") == "CHoCH" else 0.65) if age else direction * 0.25)
        facts["last_structure"] = st
    obs = reading.get("order_blocks") or []
    gaps = reading.get("fvgs") or []
    if obs:
        z = obs[0]
        if z.get("dir") in (-1, 1):
            score.append(float(z["dir"]) * (0.5 if z.get("tested") else 0.25))
            facts["nearest_order_block"] = z
    if gaps:
        z = gaps[0]
        if z.get("dir") in (-1, 1):
            score.append(float(z["dir"]) * (0.35 if z.get("status") == "untouched" else 0.15))
            facts["nearest_fvg"] = z
    sweeps = (reading.get("liquidity") or {}).get("confirmed_sweeps") or []
    if sweeps:
        sweep = sweeps[-1]
        if sweep.get("dir") in (-1, 1):
            score.append(float(sweep["dir"]) * 0.8)
            facts["latest_confirmed_sweep"] = sweep
    if not score:
        return None, facts
    return _clip(np.mean(score)), facts


def _context(df, reading, market_bias=0):
    if df is None or len(df) < 20:
        return None, {}
    last = df.iloc[-1]
    bits, facts = [], {}
    if isinstance(reading, dict) and reading.get("vwap") is not None:
        vw = _safe_float(reading.get("vwap"))
        if vw:
            bits.append(1 if last["close"] >= vw else -1)
            facts["vwap"] = vw
    if "ema20" in df and pd.notna(last.get("ema20")):
        bits.append(1 if last["close"] >= last["ema20"] else -1)
    if isinstance(reading, dict):
        bias = reading.get("bias")
        if bias in ("bullish", "bearish"):
            bits.append(1 if bias == "bullish" else -1)
        facts["regime"] = reading.get("regime")
    if market_bias in (-1, 1):
        bits.append(0.5 * market_bias)
    if not bits:
        return None, facts
    return _clip(np.mean(bits)), facts


def evaluate_signal(df, reading=None, daily_range=None, oi=None, market_bias=0):
    """Return a signed score [-100,+100], coverage, components and an explanatory label."""
    components, details = {}, {}
    for name, result in (
        ("momentum", _momentum(df, daily_range)),
        ("participation", _participation(df, oi)),
        ("structure", _structure(reading)),
        ("context", _context(df, reading, market_bias)),
    ):
        value, detail = result
        if value is not None:
            components[name] = _clip(value)
        if detail:
            details.update(detail)
    available = sum(WEIGHTS[k] for k in components)
    if not available:
        return {"score": None, "coverage": 0, "label": "insufficient_data", "components": {}, "details": details}
    raw = sum(components[k] * WEIGHTS[k] for k in components) / available
    score = round(raw * 100, 1)
    coverage = round(available)
    if score >= 65:
        label = "strong_bullish"
    elif score >= 35:
        label = "bullish_candidate"
    elif score <= -65:
        label = "strong_bearish"
    elif score <= -35:
        label = "bearish_candidate"
    else:
        label = "neutral"
    # A high score without structural or participation confirmation is not "strong".
    if label.startswith("strong") and not {"participation", "structure"}.issubset(components):
        label = "bullish_candidate" if score > 0 else "bearish_candidate"
    return {"score": score, "coverage": coverage, "label": label,
            "components": {k: round(v, 3) for k, v in components.items()},
            "details": details}
