"""The pure ORH_PB state machine.

Everything in this module is deterministic and side-effect free: give it a
completed 5-minute OHLCV frame and it returns the setup state, the reason for
the last rejection and, when a signal exists, the trade.  Entry is always the
next candle's open; the module never fills at the breakout close and never
fabricates a missing candle.

The evaluator always works on a *mirrored* frame (``high``/``low``/``close``
negated for shorts) which is the convention used by ``lab.features.mirror``.
That makes one implementation cover both directions without duplicating the
rule logic.
"""
from __future__ import annotations

from datetime import date as _date
from typing import Any

import numpy as np
import pandas as pd

from lab.features import rma, shift, supertrend, swings

from .config import ORHConfig, exit_mult

BULL = "bull"
BEAR = "bear"

# --------------------------------------------------------------------------- reason codes
REASONS = {
    "OPENING_RANGE_PENDING": "Waiting for the first completed 5-minute candle (09:15-09:20 IST).",
    "OPENING_RANGE_MISSING": "The 09:15 opening candle is missing, so the opening reference cannot be trusted.",
    "OPENING_LOW_RETESTED": "A later candle's low touched or breached the opening low. The bullish setup is dead for the session (no retest).",
    "OPENING_HIGH_RETESTED": "A later candle's high touched or breached the opening high. The bearish setup is dead for the session (no retest).",
    "NO_IMPULSE": "No directional impulse of the required size formed in the first hour.",
    "IMPULSE_TOO_LATE": "The impulse only formed after the first hour.",
    "NO_PULLBACK": "No valid pullback formed in the first hour.",
    "PULLBACK_NOT_IN_FIRST_HOUR": "The pullback did not form inside the first hour.",
    "PULLBACK_TOO_SHALLOW": "The pullback retraced less than the minimum fraction of the impulse.",
    "PULLBACK_TOO_DEEP": "The pullback retraced more than the maximum fraction or depth.",
    "PULLBACK_TOO_LONG": "The pullback lasted longer than the maximum number of candles.",
    "BREAKOUT_BODY_INVALID": "Price closed beyond the pullback level but the candle body pointed the wrong way.",
    "VOLUME_BELOW_SMA": "The breakout candle's volume was not strictly above its 20-bar average.",
    "PIVOT_FILTER_FAILED": "The breakout was not close enough to a pivot level (experiment E8 only).",
    "NO_NEXT_CANDLE": "The breakout candle was the session's last candle, so there was no next open to fill.",
    "NO_NEXT_CANDLE_YET": "Waiting for the next 5-minute candle to open.",
    "NO_BREAKOUT": "The session ended without a confirmed breakout.",
    "INVALID_STOP": "The structure stop was above the entry (long) or below it (short).",
    "RISK_TOO_WIDE": "The structure stop implied more risk than the configured maximum.",
    "STOP_HIT": "The initial or trailing stop was hit.",
    "TRAIL_STOP": "The trailing stop was hit.",
    "SUPERTREND_EXIT": "The existing Supertrend flipped against the position.",
    "FIXED_EXIT": "The fixed-candle exit was reached.",
    "STRUCTURE_EXIT": "Price closed through the last confirmed opposite structure.",
    "SESSION_CLOSE": "Forced flat at the session close (no overnight positions).",
    "MAX_HOLD": "The configured maximum holding time was reached.",
    "OPEN": "The position is still open.",
}


def human(code: str | None) -> str:
    return REASONS.get(code or "", "")


# --------------------------------------------------------------------------- helpers
def _as_frame(bars) -> pd.DataFrame:
    if isinstance(bars, pd.DataFrame):
        df = bars.copy()
    else:
        df = pd.DataFrame(bars)
        if "time" in df.columns:
            df["time"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
            df = df.set_index("time")
    cols = [c for c in ("open", "high", "low", "close") if c in df.columns]
    if len(cols) != 4:
        raise ValueError("bars need open/high/low/close columns")
    if "volume" not in df.columns:
        df["volume"] = 0.0
    df = df.loc[:, ["open", "high", "low", "close", "volume"]].astype(float)
    if df.index.tz is None:
        df.index = df.index.tz_localize("Asia/Kolkata")
    else:
        df.index = df.index.tz_convert("Asia/Kolkata")
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df.dropna(subset=["open", "high", "low", "close"])
    return df


def _true_range(h, l, c):
    return np.maximum(h - l, np.maximum(np.abs(h - shift(c, 1, c[0])), np.abs(l - shift(c, 1, c[0]))))


def _round(v, n=2):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if not np.isfinite(v) else round(v, n)


def _event(symbol, session_date, direction, event_type, t, price, text, **meta):
    key = f"{session_date}:{symbol}:{direction}:{event_type}:{int(t)}"
    if meta.get("code"):
        key += f":{meta['code']}"          # a different rejection reason is a different event
    return {"event_key": key, "event_type": event_type, "time": int(t), "price": _round(price),
            "text": text, "direction": direction, "symbol": symbol, "session_date": str(session_date),
            "metadata": {k: v for k, v in meta.items() if v is not None}}


# --------------------------------------------------------------------------- public API
def prepare(bars, cfg: ORHConfig | None = None, direction: str = BULL) -> dict:
    """Pre-compute the causal indicators for one symbol (and direction).

    Useful when walking many sessions of the same symbol: every indicator is
    causal, so computing it once over the whole series is both faster and free
    of look-ahead.
    """
    cfg = cfg or ORHConfig()
    d = str(direction).lower()
    direction = BEAR if d in ("bear", "bearish", "short", "sell", "-1", "s") else BULL
    df = _as_frame(bars)
    if direction == BULL:
        o, h, l, c = (df[k].values.astype(float) for k in ("open", "high", "low", "close"))
    else:
        o, h, l, c = -df["open"].values.astype(float), -df["low"].values.astype(float), -df["high"].values.astype(float), -df["close"].values.astype(float)
    v = df["volume"].values.astype(float)
    tr = _true_range(h, l, c)
    atr10 = rma(tr, 10)
    st_dir, st_line = supertrend(h, l, c, atr10, cfg.st_mult)
    sw_low, sw_high = swings(h, l, 2)
    return {"o": o, "h": h, "l": l, "c": c, "v": v, "atr14": rma(tr, 14), "atr10": atr10,
            "vol_sma": pd.Series(v).rolling(cfg.volume_sma, min_periods=cfg.volume_sma).mean().values,
            "st_dir": st_dir, "st_line": st_line, "sw_low": sw_low, "sw_high": sw_high}


def evaluate(bars, cfg: ORHConfig | None = None, direction: str = BULL, session_date=None,
             symbol: str = "", leader_rank: int | None = None, leader_side: str | None = None,
             pivot: dict | None = None, session_complete: bool = True, precomp: dict | None = None) -> dict[str, Any]:
    """Evaluate one symbol for one session.

    ``bars`` may include earlier sessions; they are used only for the 20-bar
    volume SMA, ATR and Supertrend context.  Only ``session_date`` bars drive the
    state machine.  Pass only *completed* bars.
    """
    cfg = cfg or ORHConfig()
    d = str(direction).lower()
    direction = BEAR if d in ("bear", "bearish", "short", "sell", "-1", "s") else BULL
    side = 1 if direction == BULL else -1
    symbol = str(symbol or "").upper()
    if isinstance(session_date, str):
        session_date = _date.fromisoformat(session_date)
    if session_date is None:
        raise ValueError("session_date is required")

    df = _as_frame(bars)
    if df.empty:
        return _empty(symbol, session_date, direction, cfg, "OPENING_RANGE_MISSING", leader_rank)

    idx = df.index
    ts = idx.tz_convert("UTC").tz_localize(None).to_numpy(dtype="datetime64[s]").astype("int64")
    mins = idx.hour.values * 60 + idx.minute.values
    dates = np.array([d.date() for d in idx])
    sel = np.nonzero(dates == session_date)[0]
    if not len(sel):
        return _empty(symbol, session_date, direction, cfg, "OPENING_RANGE_MISSING", leader_rank)

    o_orig = df["open"].values.astype(float)
    h_orig = df["high"].values.astype(float)
    l_orig = df["low"].values.astype(float)
    c_orig = df["close"].values.astype(float)
    v = df["volume"].values.astype(float)

    if direction == BULL:
        o, h, l, c = o_orig, h_orig, l_orig, c_orig
    else:                                   # mirror: a short setup is a long on negated prices
        o, h, l, c = -o_orig, -l_orig, -h_orig, -c_orig

    if precomp is None or len(precomp.get("c", ())) != len(df):
        # a live cache computed on an earlier, shorter frame must not be reused
        precomp = prepare(df, cfg, direction)
    atr14 = precomp["atr14"]
    vol_sma = precomp["vol_sma"]
    st_dir = precomp["st_dir"]
    st_line = precomp["st_line"]
    sw_low = precomp["sw_low"]

    open_i = int(sel[0])
    day_end = int(sel[-1])
    if cfg.require_open_bar and not (cfg.session_start_minute <= mins[open_i] <= cfg.session_start_minute + cfg.tf_min):
        return _empty(symbol, session_date, direction, cfg, "OPENING_RANGE_MISSING", leader_rank,
                      bars=df, open_i=open_i, day_end=day_end)
    fh = [int(k) for k in sel if mins[k] < cfg.session_start_minute + cfg.first_hour_minutes]
    fh_i = fh[-1] if fh else open_i

    opening_low_m = float(l[open_i])        # mirrored long-side opening reference
    opening_high_m = float(h[open_i])
    opening_low_actual = float(l_orig[open_i])
    opening_high_actual = float(h_orig[open_i])

    state = "WAITING_FOR_IMPULSE"
    events: list[dict] = []
    reasons: list[dict] = []
    reason_code = None
    opening_condition = "HELD"
    impulse = {"detected": False, "peak": None, "peak_time": None, "atr": _round(atr14[open_i], 2)}
    pullback = {"state": "NONE", "high": None, "low": None, "start": None, "candles": None,
                "retrace": None, "depth_atr": None}
    volume = {"breakout": None, "sma": None, "ratio": None, "passed": None}
    breakout = {"confirmed": False, "time": None, "price": None}
    signal_i = None
    peak = float(h[open_i])
    peak_i = open_i
    pb_start = None
    pb_low_m = pb_high_m = None
    pb_detect_i = None
    pb_confirm_i = None
    pb_detected = False
    pb_confirmed = False

    def note(code):
        nonlocal reason_code
        if code and code not in [r["code"] for r in reasons]:
            reasons.append({"code": code, "text": human(code)})
        if reason_code is None:
            reason_code = code

    def invalidate(code):
        nonlocal state, reason_code
        state = "INVALIDATED"
        reason_code = code
        note(code)
        events.append(_event(symbol, session_date, direction, "SETUP_INVALIDATED", ts[min(day_end, peak_i)], opening_low_actual, human(code), code=code))

    for j in range(open_i + 1, day_end + 1):
        # 1) the opening extreme is a hard, wick-level condition (NO RETEST)
        if not cfg.allow_retest:
            if l[j] <= opening_low_m + cfg.opening_tolerance:
                opening_condition = "RETESTED"
                if direction == BULL:
                    note("OPENING_LOW_RETESTED")
                else:
                    note("OPENING_HIGH_RETESTED")
                state = "INVALIDATED"
                events.append(_event(symbol, session_date, direction, "SETUP_INVALIDATED", ts[j], opening_low_actual,
                                     human(reason_code), code=reason_code))
                break
        elif l[j] <= opening_low_m + cfg.opening_tolerance:
            opening_condition = "RETESTED"       # allowed by experiment E1

        # 2) impulse: it extends while each new candle makes a new high; the
        #    first candle that fails to do so starts the pullback leg.
        if state == "WAITING_FOR_IMPULSE":
            new_high = h[j] > peak
            if new_high:
                peak, peak_i = float(h[j]), j
            move = peak - opening_low_m
            need = _need(cfg, atr14[j], opening_low_m)
            impulse_met = (move >= need and peak_i <= fh_i and (j - open_i) <= cfg.impulse_max_candles)
            if impulse_met and not new_high and j > peak_i:
                impulse.update(detected=True, peak=_round(side * peak), peak_time=int(ts[peak_i]))
                state = "IMPULSE_DETECTED"
                events.append(_event(symbol, session_date, direction, "IMPULSE_DETECTED", ts[peak_i], side * peak,
                                     "Directional impulse established.", atr=_round(atr14[j])))
                if not cfg.require_pullback:
                    # E3: no pullback is required, so the breakout level is the
                    # impulse extreme itself and the structural stop is the
                    # opening extreme.  This is a deliberate ablation, not the
                    # selected strategy.
                    pb_detected = True
                    pb_start = peak_i + 1
                    pb_detect_i = j
                    pb_low_m, pb_high_m = opening_low_m, peak
            elif j >= fh_i:
                code = "NO_PULLBACK" if impulse_met else ("IMPULSE_TOO_LATE" if move >= need else "NO_IMPULSE")
                state = "INVALIDATED"
                reason_code = code
                note(code)
                events.append(_event(symbol, session_date, direction, "SETUP_INVALIDATED", ts[j], opening_low_actual,
                                     human(code), code=code))
                break

        # 3) pullback
        if state in ("IMPULSE_DETECTED", "PULLBACK_DETECTED", "PULLBACK_CONFIRMED"):
            if j <= peak_i:
                continue
            leg_n = j - peak_i
            pb_low_now = float(np.min(l[peak_i + 1:j + 1]))
            pb_high_now = float(np.max(h[peak_i + 1:j + 1]))
            impulse_h = peak - opening_low_m
            retrace = (peak - pb_low_now) / impulse_h if impulse_h > 0 else 0.0
            depth = peak - pb_low_now
            depth_atr = depth / atr14[j] if np.isfinite(atr14[j]) and atr14[j] > 0 else None
            in_first_hour = (peak_i < fh_i) and (j <= fh_i)

            if not pb_detected:
                if not in_first_hour and j > fh_i:
                    invalidate("PULLBACK_NOT_IN_FIRST_HOUR")
                    break
                if leg_n > cfg.pullback_max_candles:
                    invalidate("PULLBACK_TOO_LONG" if j <= fh_i else "PULLBACK_NOT_IN_FIRST_HOUR")
                    break
                valid = (leg_n >= cfg.pullback_min_candles and leg_n <= cfg.pullback_max_candles
                         and cfg.pullback_min_retrace <= retrace <= cfg.pullback_max_retrace
                         and depth_atr is not None and depth_atr <= cfg.pullback_max_depth_atr
                         and pb_low_now > opening_low_m)
                if valid:
                    pb_detected = True
                    pb_start = peak_i + 1
                    pb_detect_i = j
                    # The breakout level is the pullback structure's extreme
                    # (pullback high for longs, pullback low for shorts), exactly
                    # as specified.  It is fixed at detection; only a deeper low
                    # (long) / higher high (short) is allowed to extend it.
                    pb_low_m, pb_high_m = pb_low_now, pb_high_now
                    pb_hi_actual = float(np.max(h_orig[pb_start:j + 1]))
                    pb_lo_actual = float(np.min(l_orig[pb_start:j + 1]))
                    pullback.update(state="DETECTED", low=_round(pb_lo_actual), high=_round(pb_hi_actual),
                                    start=int(ts[pb_start]), candles=int(leg_n), retrace=_round(retrace, 3),
                                    depth_atr=_round(depth_atr, 2))
                    state = "PULLBACK_DETECTED"
                    events.append(_event(symbol, session_date, direction, "PULLBACK_DETECTED", ts[j],
                                         side * pb_low_m, "Controlled pullback detected.", candles=int(leg_n),
                                         retrace=_round(retrace, 3)))
                elif j >= fh_i:
                    if retrace < cfg.pullback_min_retrace:
                        invalidate("PULLBACK_TOO_SHALLOW")
                    elif retrace > cfg.pullback_max_retrace or (depth_atr or 0) > cfg.pullback_max_depth_atr:
                        invalidate("PULLBACK_TOO_DEEP")
                    else:
                        invalidate("NO_PULLBACK")
                    break

            if pb_detected:
                # 4) breakout confirmation (only completed candles are ever passed in)
                close_beyond = c[j] > pb_high_m + 1e-9
                body_ok = c[j] > o[j]
                vol_ok = (not cfg.require_volume) or (np.isfinite(vol_sma[j]) and v[j] > cfg.volume_mult * vol_sma[j])
                signalled = False
                if close_beyond:
                    volume.update(breakout=int(v[j]) if np.isfinite(v[j]) else None,
                                  sma=_round(vol_sma[j], 2) if np.isfinite(vol_sma[j]) else None,
                                  ratio=_round(v[j] / vol_sma[j], 2) if np.isfinite(vol_sma[j]) and vol_sma[j] > 0 else None,
                                  passed=bool(vol_ok))
                    if not body_ok:
                        note("BREAKOUT_BODY_INVALID")
                    elif not vol_ok:
                        note("VOLUME_BELOW_SMA")
                    else:
                        pivot_ok = True
                        if cfg.require_pivot:
                            # Distance must be measured at the breakout candle,
                            # never from a live LTP that did not exist then.
                            levels_pv = (pivot or {}).get("levels") or {}
                            p_ok = False
                            if levels_pv:
                                px = abs(float(c[j]))
                                nearest = min(levels_pv, key=lambda k: abs(float(levels_pv[k]) - px))
                                a = float(atr14[j])
                                if np.isfinite(a) and a > 0:
                                    p_ok = abs(px - float(levels_pv[nearest])) / a <= cfg.pivot_atr_window
                            elif pivot and pivot.get("distance_atr") is not None:
                                p_ok = abs(float(pivot["distance_atr"])) <= cfg.pivot_atr_window
                            pivot_ok = p_ok
                        if not pivot_ok:
                            note("PIVOT_FILTER_FAILED")
                        else:
                            signalled = True
                            if cfg.require_pullback and not pb_confirmed:
                                pb_confirmed = True
                                pb_confirm_i = j
                                pullback.update(state="CONFIRMED")
                                events.append(_event(symbol, session_date, direction, "PULLBACK_CONFIRMED", ts[j],
                                                     side * c[j], "Pullback confirmed by the breakout candle."))
                            state = "BREAKOUT_CONFIRMED"
                            signal_i = j
                            reason_code = None
                            breakout.update(confirmed=True, time=int(ts[j]), price=_round(side * c[j]))
                            events.append(_event(symbol, session_date, direction, "BREAKOUT_CONFIRMED", ts[j],
                                                 side * c[j], "Breakout close confirmed with volume.",
                                                 volume=int(v[j]), volume_sma=_round(vol_sma[j], 2)))
                            events.append(_event(symbol, session_date, direction, "ENTRY_PENDING", ts[j],
                                                 side * c[j], "Entry will be the next 5-minute candle's open."))
                            break
                if not signalled and cfg.require_pullback:
                    # This candle is still part of the pullback (or a failed
                    # breakout attempt).  Extend the structure, then confirm the
                    # turn and reject an over-deep pullback.  E3 has no pullback
                    # to extend or validate.
                    if not close_beyond and not pb_confirmed:
                        turn_up = c[j] > o[j] and c[j] > c[j - 1] and l[j] >= pb_low_m - 1e-9
                        if turn_up:
                            pb_confirmed = True
                            pb_confirm_i = j
                            pullback.update(state="CONFIRMED")
                            state = "PULLBACK_CONFIRMED"
                            events.append(_event(symbol, session_date, direction, "PULLBACK_CONFIRMED", ts[j],
                                                 side * c[j], "Pullback confirmed; waiting for the breakout close."))
                    if l[j] < pb_low_m:
                        pb_low_m = float(l[j])
                    if h[j] > pb_high_m:
                        pb_high_m = float(h[j])
                    depth = peak - pb_low_m
                    d_atr = depth / atr14[j] if np.isfinite(atr14[j]) and atr14[j] > 0 else 0.0
                    r = depth / (impulse_h or 1.0)
                    pb_hi_actual = float(np.max(h_orig[pb_start:j + 1]))
                    pb_lo_actual = float(np.min(l_orig[pb_start:j + 1]))
                    pullback.update(high=_round(pb_hi_actual), low=_round(pb_lo_actual),
                                    depth_atr=_round(d_atr, 2), retrace=_round(r, 3))
                    if r > cfg.pullback_max_retrace or d_atr > cfg.pullback_max_depth_atr:
                        invalidate("PULLBACK_TOO_DEEP")
                        break

    # ------------------------------------------------------------------ outcome
    trade = None
    entry_status = "—"
    exit_status = "—"
    entry_i = None
    levels = {
        "opening_high": _round(opening_high_actual), "opening_low": _round(opening_low_actual),
        "impulse_peak": _round(side * peak),
        "pullback_high": None, "pullback_low": None,
        "breakout_level": None, "initial_stop": None,
        "st_line": _round(side * st_line[min(day_end, signal_i if signal_i is not None else day_end)]),
    }
    if cfg.require_pullback and pb_start is not None and pb_detect_i is not None:
        # the pullback structure ends before the breakout candle itself
        end_i = pb_confirm_i if pb_confirm_i is not None else pb_detect_i
        if signal_i is not None and end_i >= signal_i:
            end_i = signal_i - 1
        end_i = max(pb_start, end_i)
        levels["pullback_high"] = _round(float(np.max(h_orig[pb_start:end_i + 1])))
        levels["pullback_low"] = _round(float(np.min(l_orig[pb_start:end_i + 1])))
        levels["breakout_level"] = levels["pullback_high"] if direction == BULL else levels["pullback_low"]
    elif not cfg.require_pullback and impulse["detected"]:
        levels["breakout_level"] = levels["impulse_peak"]

    if state not in ("INVALIDATED",):
        if signal_i is None and session_complete:
            state = "INVALIDATED"
            if reason_code is None:
                reason_code = "NO_BREAKOUT"
                note("NO_BREAKOUT")
        elif signal_i is not None:
            # next candle must be the immediately following 5-minute bar
            next_i = signal_i + 1
            has_next = next_i <= day_end and (int(ts[next_i]) - int(ts[signal_i])) == cfg.tf_min * 60
            if not has_next:
                state = "ENTRY_PENDING"
                entry_status = "PENDING"
                note("NO_NEXT_CANDLE" if session_complete else "NO_NEXT_CANDLE_YET")
                events.append(_event(symbol, session_date, direction, "ENTRY_PENDING", ts[signal_i],
                                     side * c[signal_i],
                                     "No next candle yet; fill is not fabricated." if not session_complete else human("NO_NEXT_CANDLE")))
            else:
                entry_i = next_i
                trade, state, entry_status, exit_status, events2 = _execute(
                    cfg, symbol, session_date, direction, side, o, h, l, c, v,
                    ts, signal_i, entry_i, day_end, opening_low_m, pb_low_m, pb_high_m,
                    peak, atr14, st_dir, sw_low, session_complete, vol_sma,
                )
                events.extend(events2)
                if trade:
                    levels["initial_stop"] = trade["initial_stop"]
                else:
                    state = "INVALIDATED"
                    code = next((e.get("metadata", {}).get("code") for e in events2
                                 if e["event_type"] == "SETUP_INVALIDATED"), None)
                    if code:
                        reason_code = code
                        note(code)

    # dedupe events by key
    seen, ev_out = set(), []
    for e in events:
        if e["event_key"] not in seen:
            seen.add(e["event_key"])
            ev_out.append(e)

    checks = {
        "opening": opening_condition,
        "impulse": "DETECTED" if impulse["detected"] else ("FAILED" if state == "INVALIDATED" and reason_code in ("NO_IMPULSE", "IMPULSE_TOO_LATE") else "WAITING"),
        "pullback": pullback["state"],
        "volume": "PASS" if volume["passed"] else ("FAIL" if volume["passed"] is False else "WAITING"),
        "breakout": "CONFIRMED" if breakout["confirmed"] else ("FAILED" if state == "INVALIDATED" else "WAITING"),
        "entry": entry_status,
        "exit": exit_status,
    }

    return {
        "symbol": symbol, "session_date": str(session_date), "direction": direction, "side": side,
        "leader_rank": leader_rank, "leader_side": leader_side or direction,
        "opening_high": _round(opening_high_actual), "opening_low": _round(opening_low_actual),
        "opening_candle_time": int(ts[open_i]), "opening_condition": opening_condition,
        "state": state, "last_processed_candle": int(ts[day_end]),
        "reason_code": reason_code, "reason_text": human(reason_code) if reason_code else "",
        "reasons": reasons, "impulse": impulse, "pullback": pullback, "volume": volume,
        "breakout": breakout, "levels": levels, "checks": checks,
        "pivot": pivot, "events": ev_out, "trade": trade, "config_version": cfg.version,
        "session_complete": bool(session_complete),
    }


def _need(cfg: ORHConfig, atr, opening_low_m):
    a = cfg.impulse_min_atr * float(atr) if atr is not None and np.isfinite(atr) else 0.0
    p = cfg.impulse_min_pct / 100.0 * abs(float(opening_low_m))
    return max(a, p)


def _execute(cfg, symbol, session_date, direction, side, o, h, l, c, v, ts,
             signal_i, entry_i, day_end, opening_low_m, pb_low_m, pb_high_m, peak,
             atr14, st_dir, sw_low, session_complete, vol_sma):
    events = []
    entry_m = float(o[entry_i])
    stop_m = float(pb_low_m if cfg.stop_mode == "pullback" else opening_low_m)
    if not np.isfinite(entry_m) or not np.isfinite(stop_m) or entry_m - stop_m <= 0:
        events.append(_event(symbol, session_date, direction, "SETUP_INVALIDATED", ts[entry_i], side * entry_m,
                             human("INVALID_STOP"), code="INVALID_STOP"))
        return None, "INVALIDATED", "—", "—", events
    risk_pct = (entry_m - stop_m) / abs(entry_m) * 100.0
    if risk_pct > cfg.max_risk_pct:
        events.append(_event(symbol, session_date, direction, "SETUP_INVALIDATED", ts[entry_i], side * entry_m,
                             human("RISK_TOO_WIDE"), code="RISK_TOO_WIDE"))
        return None, "INVALIDATED", "—", "—", events

    exit_i, exit_m, exit_code = _walk(cfg, o, h, l, c, atr14, st_dir, sw_low,
                                      entry_i, day_end, stop_m, entry_m, peak, session_complete)

    slip = _slip(symbol, cfg)
    other = _other_cost(symbol, cfg, slip)
    entry_actual = side * entry_m
    stop_actual = side * stop_m
    exit_actual = side * exit_m
    entry_fill = entry_actual * (1 + side * slip)
    exit_fill = exit_actual * (1 - side * slip)
    gross = side * (exit_fill - entry_fill)
    costs = other * (abs(entry_fill) + abs(exit_fill)) / 2.0
    net = gross - costs
    risk = abs(entry_fill - stop_actual) or 1e-9
    net_r = net / risk
    mfe = (float(np.max(h[entry_i:exit_i + 1])) - entry_m) / (entry_m - stop_m)
    mae = (entry_m - float(np.min(l[entry_i:exit_i + 1]))) / (entry_m - stop_m)
    ret = lambda k: (_round((float(c[k]) - entry_m) / entry_m, 5) if k <= day_end else None)
    hold = exit_i - entry_i + 1
    closed = exit_code not in ("OPEN",)
    status = "CLOSED" if closed else "OPEN"
    trade = {
        "trade_id": f"{session_date}:{symbol}:{direction}:{int(ts[signal_i])}",
        "session_date": str(session_date), "symbol": symbol, "direction": direction, "side": side,
        "leader_rank": None,
        "breakout_time": int(ts[signal_i]), "entry_time": int(ts[entry_i]),
        "entry_open": _round(entry_actual), "entry_price": _round(entry_fill),
        "initial_stop": _round(stop_actual), "target": None,
        "exit_time": int(ts[exit_i]), "exit_price": _round(exit_fill),
        "exit_reason": exit_code, "exit_text": human(exit_code),
        "status": status, "gross_pnl": _round(gross, 4), "costs": _round(costs, 4), "net_pnl": _round(net, 4),
        "net_r": _round(net_r, 3), "gross_r": _round(gross / risk, 3),
        "pct": _round(net / abs(entry_fill) * 100, 3) if entry_fill else None,
        "risk_pct": _round(risk_pct, 2),
        "mfe_r": _round(mfe, 3), "mae_r": _round(mae, 3),
        "mfe_captured": _round(net_r / mfe, 3) if mfe > 0 else None,
        "return_3": ret(entry_i + 2), "return_5": ret(entry_i + 4),
        "hold_bars": int(hold), "hold_minutes": int(hold * cfg.tf_min),
        "breakout_price": _round(side * c[signal_i]),
        "breakout_level": _round(side * pb_high_m),
        "opening_extreme": _round(side * opening_low_m),
        "atr_pct": _round(float(atr14[entry_i]) / abs(entry_m) * 100, 3) if np.isfinite(atr14[entry_i]) and entry_m else None,
        "config_version": cfg.version, "exit_mode": cfg.exit_mode,
    }
    trade["initial_risk_per_share"] = _round(risk, 4)
    events.append(_event(symbol, session_date, direction, "ENTRY_EXECUTED", ts[entry_i], entry_fill,
                         "Filled at the next candle's open plus modelled slippage.", entry_open=entry_actual))
    events.append(_event(symbol, session_date, direction, "EXIT_TRIGGERED", ts[exit_i], exit_fill,
                         human(exit_code), code=exit_code))
    if closed:
        events.append(_event(symbol, session_date, direction, "TRADE_COMPLETED", ts[exit_i], exit_fill,
                             f"Closed {net_r:+.2f}R after costs.", net_r=_round(net_r, 3)))
    return trade, ("COMPLETED" if closed else "POSITION_OPEN"), "ENTERED", ("CLOSED" if closed else "OPEN"), events


def _walk(cfg, o, h, l, c, atr14, st_dir, sw_low, entry_i, day_end, stop, entry_m, peak, session_complete):
    """Bar-by-bar exit of one long (in mirrored orientation).  Stop is checked before exits."""
    trail = float(stop)
    best = float(max(peak, entry_m))
    n = cfg.max_hold_candles
    for k in range(entry_i, day_end + 1):
        # conservative ordering: a stop and an exit on the same candle -> stop wins
        if l[k] <= trail:
            # a gap through the stop fills at the open, which is worse than the
            # stop price; intrabar touches fill at the stop
            px = min(trail, float(o[k]))
            return k, float(px), "TRAIL_STOP" if trail > stop else "STOP_HIT"
        if n and k >= entry_i + n - 1:
            return k, float(c[k]), "MAX_HOLD"
        if cfg.exit_mode in ("st2", "st25"):
            if st_dir[k] < 0:
                ex = k + 1 if k + 1 <= day_end else k
                px = float(o[ex]) if ex > k else float(c[k])
                return ex, px, "SUPERTREND_EXIT"
        elif cfg.exit_mode in ("c3", "c5"):
            want = 3 if cfg.exit_mode == "c3" else 5
            if k >= entry_i + want - 1:
                return k, float(c[k]), "FIXED_EXIT"
        elif cfg.exit_mode == "structure":
            if np.isfinite(sw_low[k]) and c[k] < sw_low[k]:
                ex = k + 1 if k + 1 <= day_end else k
                px = float(o[ex]) if ex > k else float(c[k])
                return ex, px, "STRUCTURE_EXIT"
        elif cfg.exit_mode == "atr_trail":
            best = max(best, float(h[k]))
            if best - entry_m >= entry_m - stop:       # move to break-even after 1R
                trail = max(trail, entry_m)
            a = float(atr14[k]) if np.isfinite(atr14[k]) else 0.0
            trail = max(trail, best - cfg.trail_atr * a)
        elif cfg.exit_mode == "session":
            pass
    if session_complete:
        return day_end, float(c[day_end]), "SESSION_CLOSE"
    return day_end, float(c[day_end]), "OPEN"


def _slip(symbol, cfg):
    if cfg.slippage is not None:
        return float(cfg.slippage)
    try:
        from lab.engine import cost_frac
        full = cost_frac(symbol)
        return 0.0002 if symbol not in _index_syms() else 0.0001
    except Exception:
        return 0.0002


def _other_cost(symbol, cfg, slip):
    if not cfg.apply_costs:
        return 0.0
    if cfg.cost_override is not None:
        return max(0.0, float(cfg.cost_override) - 2 * slip)
    try:
        from lab.engine import cost_frac
        return max(0.0, float(cost_frac(symbol)) - 2 * slip)
    except Exception:
        return 0.0007


def _index_syms():
    try:
        from lab import bars as B
        return set(B.INDICES) - {"INDIAVIX"}
    except Exception:
        return set()


def _empty(symbol, session_date, direction, cfg, code, leader_rank, bars=None, open_i=None, day_end=None):
    return {
        "symbol": symbol, "session_date": str(session_date), "direction": direction,
        "side": 1 if direction == BULL else -1, "leader_rank": leader_rank, "leader_side": direction,
        "opening_high": None, "opening_low": None, "opening_candle_time": None,
        "opening_condition": "MISSING", "state": "INVALIDATED", "last_processed_candle": None,
        "reason_code": code, "reason_text": human(code),
        "reasons": [{"code": code, "text": human(code)}],
        "impulse": {"detected": False, "peak": None, "peak_time": None, "atr": None},
        "pullback": {"state": "NONE", "high": None, "low": None, "start": None, "candles": None,
                     "retrace": None, "depth_atr": None},
        "volume": {"breakout": None, "sma": None, "ratio": None, "passed": None},
        "breakout": {"confirmed": False, "time": None, "price": None},
        "levels": {"opening_high": None, "opening_low": None, "impulse_peak": None,
                   "pullback_high": None, "pullback_low": None, "breakout_level": None,
                   "initial_stop": None, "st_line": None},
        "checks": {"opening": "MISSING", "impulse": "WAITING", "pullback": "NONE",
                   "volume": "WAITING", "breakout": "WAITING", "entry": "—", "exit": "—"},
        "pivot": None, "events": [], "trade": None, "config_version": cfg.version,
        "session_complete": False,
    }
