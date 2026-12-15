"""Label v2 for ORH_PB events: reversal / runner / weak, plus net R at 10 bps.

Additive by design.  `good_trade`, `r_multiple` and every existing column are
preserved byte-for-byte; the new columns are appended.  The four quantities the
old label never saved (stop bar, target bar, MAE in the first 3 bars, MAE before
target) are recomputed from the training store and the replay is aborted unless
it reproduces the stored outcome for every event.

Definitions (bar 1 is the entry bar: the bar whose open is `entry_price`)

    cls_reversal = 1   stop hit at bar <= 3  OR  MAE >= 0.5R inside bar 1..3
    cls_runner   = 1   target hit at bar <= 12 AND MAE before target < 0.5R
    cls_weak     = 1   neither
    cls_v2             0 = reversal, 1 = weak, 2 = runner (reversal takes precedence)

    r_net_10bps = gross R - (0.0010 * entry_price) / risk

10 bps is a fraction of *price*, so its R-equivalent is cost_price/risk, not a
fixed 0.001R.  On a 0.25% stop it is ~0.4R; on a 2% stop it is ~0.05R.

Usage
-----
    python model/label_v2.py --dry-run     # compute, verify, report; write nothing
    python model/label_v2.py               # long events, in place
    python model/label_v2.py --short       # short events, in place

Read-only with respect to everything except the new columns.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:            # allow `python model/label_v2.py` from the repo root
    sys.path.insert(0, str(ROOT))
LONG_CSV = ROOT / "data" / "vishal" / "orh_pb_output" / "events_labeled.csv"
SHORT_CSV = ROOT / "data" / "vishal" / "orh_pb_output_short" / "events_labeled.csv"

STOP_BARS = 3          # inclusive, 1-based: a stop at bar 1, 2 or 3 is a reversal
MAE_LIMIT_R = 0.5      # MAE inside those bars, in R
TARGET_BARS = 12       # inclusive, 1-based
COST_10BPS = 0.0010    # round trip, fraction of entry price

NEW_COLUMNS = [
    "cls_reversal", "cls_runner", "cls_weak", "cls_v2", "r_net_10bps",
    "label_stop_bar", "label_target_bar", "label_mae_3r", "label_mae_before_target_r",
]


# ───────────────────────────────────────────────────────────── pure core
def walk(bars: pd.DataFrame, entry_idx: int, entry: float, sl: float, risk: float,
         tp_r: float = 2.0, time_barrier: time = time(15, 15),
         cost_pct: float = 0.0) -> dict:
    """Replay the triple barrier from `entry_idx` exactly as label_outcome does.

    Stop is checked before target in the same bar, exits fill at `sl`/`tp` (not the
    gapped open), and pokethrough is ignored.  Returns 1-based bar numbers.
    """
    if risk <= 0:
        raise ValueError("risk must be positive")
    o = bars["open"].to_numpy(float)[entry_idx:]
    h = bars["high"].to_numpy(float)[entry_idx:]
    l = bars["low"].to_numpy(float)[entry_idx:]
    c = bars["close"].to_numpy(float)[entry_idx:]
    t = bars["time"].tolist()[entry_idx:]
    if len(h) == 0:
        raise ValueError("entry bar is past the end of the session")

    tp = entry + tp_r * risk
    cost = cost_pct * entry
    mfe = mae = mae_3 = 0.0
    mae_before_target = None
    stop_bar = target_bar = None
    exit_price = exit_reason = None

    for k in range(len(h)):
        mfe = max(mfe, (h[k] - entry) / risk)
        adverse = (entry - l[k]) / risk
        mae = max(mae, adverse)
        if k < STOP_BARS:
            mae_3 = max(mae_3, adverse)
        if l[k] <= sl:
            stop_bar, exit_price, exit_reason = k + 1, sl, "STOP_HIT"
            break
        if h[k] >= tp:
            target_bar, exit_price, exit_reason = k + 1, tp, "TARGET_HIT"
            mae_before_target = mae
            break
        if t[k] >= time_barrier:
            exit_price = c[k]
            exit_reason = "TIME_BARRIER_POSITIVE" if exit_price > entry else "TIME_BARRIER_NEGATIVE"
            break
    else:
        exit_price, exit_reason = c[-1], "SESSION_END"

    return {
        "stop_bar": stop_bar, "target_bar": target_bar,
        "mae_3": float(mae_3), "mae_before_target": mae_before_target,
        "mfe": float(mfe), "mae": float(mae),
        "exit_price": float(exit_price), "exit_reason": exit_reason,
        "r_gross": (exit_price - entry) / risk,
        "r_multiple": (exit_price - entry - cost) / risk,
        "hit_tp": target_bar is not None, "hit_sl": stop_bar is not None,
    }


def classify(result: dict, stop_bars: int = STOP_BARS, mae_limit: float = MAE_LIMIT_R,
             target_bars: int = TARGET_BARS) -> dict:
    """Reversal first, then runner, then weak.  Exactly one flag is 1."""
    reversal = int((result["stop_bar"] is not None and result["stop_bar"] <= stop_bars)
                   or result["mae_3"] >= mae_limit)
    clean = (result["target_bar"] is not None
             and result["target_bar"] <= target_bars
             and result["mae_before_target"] is not None
             and result["mae_before_target"] < mae_limit)
    runner = int(not reversal and clean)
    weak = int(not reversal and not runner)
    return {
        "cls_reversal": reversal, "cls_runner": runner, "cls_weak": weak,
        "cls_v2": 0 if reversal else (2 if runner else 1),
    }


def r_net(entry: float, risk: float, r_gross: float, cost: float = COST_10BPS) -> float:
    """Realized R minus the round-trip cost converted to R."""
    if not np.isfinite(risk) or risk <= 0:
        return float("nan")
    return float(r_gross - cost * entry / risk)


# ─────────────────────────────────────────────────────────── data + driver
def load_store(side: int):
    from model import orh_pb_pipeline as p

    p.CFG.side = side
    data = p.load_zip_data(p.CFG.DATA_ZIP)
    data = p.add_daily_features(data)
    data = p.add_intraday_features(data)
    return p, data


def build_labels(events: pd.DataFrame, data, side: int, cost: float = COST_10BPS) -> pd.DataFrame:
    """Append the v2 columns.  Aborts unless the replay reproduces every stored outcome."""
    from model import orh_pb_pipeline as p

    p.CFG.side = side
    rows, bad = [], []
    for row in events.itertuples(index=False):
        bars, _day = p.prepare_session(data["5m"][row.symbol], data["1d"][row.symbol],
                                       row.date.date())
        if bars is None or int(row.entry_idx) >= len(bars):
            raise SystemExit(f"{row.symbol} {row.date.date()}: session bars missing or too short")

        entry, sl, risk = float(row.entry_price), float(row.sl_price), float(row.risk)
        result = walk(bars, int(row.entry_idx), entry, sl, risk,
                      tp_r=p.CFG.tp_r, time_barrier=p.CFG.time_barrier,
                      cost_pct=p.CFG.cost_pct)
        ref = p.label_outcome(bars, {"entry_idx": int(row.entry_idx), "entry_price": entry,
                                     "sl_price": sl, "risk": risk})

        checks = {
            "hit_tp": (result["hit_tp"], bool(row.hit_tp)),
            "hit_sl": (result["hit_sl"], bool(row.hit_sl)),
            "exit_reason": (result["exit_reason"], row.exit_reason),
        }
        if hasattr(row, "exit_price"):
            checks["exit_price"] = (result["exit_price"], float(row.exit_price))
        if hasattr(row, "r_multiple"):
            checks["r_multiple"] = (result["r_multiple"], float(row.r_multiple))
        if hasattr(row, "max_favorable_r"):
            checks["max_favorable_r"] = (result["mfe"], float(row.max_favorable_r))
        if hasattr(row, "max_adverse_r"):
            checks["max_adverse_r"] = (result["mae"], float(row.max_adverse_r))
        # the pipeline's own function must agree too, otherwise our bar walk drifted
        checks["pipeline_r_multiple"] = (result["r_multiple"], float(ref["r_multiple"]))
        checks["pipeline_hit_tp"] = (result["hit_tp"], bool(ref["hit_tp"]))
        checks["pipeline_hit_sl"] = (result["hit_sl"], bool(ref["hit_sl"]))

        for name, (got, want) in checks.items():
            ok = (abs(got - want) <= 1e-9) if isinstance(want, float) else (got == want)
            if not ok:
                bad.append((row.symbol, str(row.date.date()), name, got, want))
                break

        labels = classify(result)
        labels["r_net_10bps"] = r_net(entry, risk, result["r_gross"], cost)
        labels["label_stop_bar"] = result["stop_bar"]
        labels["label_target_bar"] = result["target_bar"]
        labels["label_mae_3r"] = result["mae_3"]
        labels["label_mae_before_target_r"] = result["mae_before_target"]
        rows.append(labels)

    if bad:
        head = "\n".join(f"  {s} {d} {k}: computed {g!r}, stored {w!r}" for s, d, k, g, w in bad[:5])
        raise SystemExit(f"label replay does not reproduce {len(bad)} stored outcomes:\n{head}")

    new = pd.DataFrame(rows, index=events.index)
    new["label_stop_bar"] = pd.array(new["label_stop_bar"], dtype="Int64")
    new["label_target_bar"] = pd.array(new["label_target_bar"], dtype="Int64")
    out = pd.concat([events.drop(columns=[c for c in NEW_COLUMNS if c in events.columns]), new],
                    axis=1)
    if len(out) != len(events):
        raise AssertionError("label assembly changed the row count")
    return out


def summarise(labels: pd.DataFrame) -> dict:
    names = {0: "reversal", 1: "weak", 2: "runner"}
    table = labels.groupby("cls_v2").agg(
        n=("cls_v2", "size"),
        gross=("r_multiple", "mean"),
        net=("r_net_10bps", "mean"),
        good=("good_trade", "mean"),
    )
    table.index = [names[i] for i in table.index]
    table["share"] = table["n"] / len(labels)
    return {"table": table, "flags_sum_ok": bool(
        (labels[["cls_reversal", "cls_runner", "cls_weak"]].sum(axis=1) == 1).all())}


# ───────────────────────────────────────────────────────────────────── cli
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ORH_PB label v2 (additive, in place)")
    ap.add_argument("--short", action="store_true", help="short-side events")
    ap.add_argument("--csv", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--cost", type=float, default=COST_10BPS, help="round trip, fraction of price")
    ap.add_argument("--dry-run", action="store_true", help="compute and report, write nothing")
    args = ap.parse_args(argv)

    csv = args.csv or (SHORT_CSV if args.short else LONG_CSV)
    out = args.out or csv
    side = -1 if args.short else 1
    events = pd.read_csv(csv, parse_dates=["date"])

    print(f"events   {csv}")
    print(f"rows     {len(events)}  sessions {events['date'].nunique()}  "
          f"{events['date'].min().date()}..{events['date'].max().date()}")
    print(f"rules    reversal: stop<= {STOP_BARS} bars or MAE(3) >= {MAE_LIMIT_R}R | "
          f"runner: target<= {TARGET_BARS} bars and MAE before target < {MAE_LIMIT_R}R")
    print(f"cost     {args.cost:.4f} of entry -> R via cost*entry/risk")
    print("loading training store (this takes a couple of minutes)...")

    p, data = load_store(side)
    labels = build_labels(events, data, side, args.cost)
    print(f"parity   replay reproduced hit_tp/hit_sl/exit/r/mfe/mae for {len(labels)} events")

    summary = summarise(labels)
    table = summary["table"]
    print(f"\n{'class':<10}{'n':>7}{'share':>8}{'gross R':>10}{'net R':>9}{'old good':>10}")
    for name, row in table.iterrows():
        print(f"{name:<10}{int(row['n']):>7}{row['share'] * 100:>7.1f}%"
              f"{row['gross']:>10.3f}{row['net']:>9.3f}{row['good'] * 100:>9.1f}%")
    print(f"flags sum to 1 for every row: {summary['flags_sum_ok']}")

    cross = pd.crosstab(labels["good_trade"], labels["cls_v2"])
    print("\nold good_trade (rows) x cls_v2 (cols: 0 reversal, 1 weak, 2 runner)")
    print(cross.to_string())

    if args.dry_run:
        print("\ndry run: nothing written")
        return 0

    tmp = out.with_suffix(out.suffix + ".tmp")
    labels.to_csv(tmp, index=False)
    os.replace(tmp, out)
    print(f"\nwrote {out}  ({len(labels)} rows, {len(labels.columns)} columns)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
