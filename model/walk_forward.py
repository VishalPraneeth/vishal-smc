"""Walk-forward validation harness for the ORH_PB event dataset.

Read-only: fits nothing, writes nothing, changes no artifact.  It slices the
events into expanding folds with a purge/embargo at every boundary, then scores
selection rules on the held-out partition and reports session-block bootstrap
confidence intervals.

Folds, with test year T:   train <= T-2 | validate T-1 | test T

    T=2024    2022      | 2023 | 2024
    T=2025    <=2023    | 2024 | 2025
    T=2026    <=2024    | 2025 | 2026

Usage
-----
    python model/walk_forward.py
    python model/walk_forward.py --short
    python model/walk_forward.py --purge 1 --embargo 1 --boot 2000 --seed 0
    python model/walk_forward.py --json
    python model/walk_forward.py --model          # score a stored predicted_proba

Caveat: 2025-2026 has already been inspected repeatedly during development.
A fold test on those years is an out-of-sample *split*, not an untouched
holdout.  Nothing here trains a model or touches live selection.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
LONG_CSV = ROOT / "data" / "vishal" / "orh_pb_output" / "events_labeled.csv"
SHORT_CSV = ROOT / "data" / "vishal" / "orh_pb_output_short" / "events_labeled.csv"
LONG_PRED = ROOT / "data" / "vishal" / "orh_pb_output" / "test_predictions.csv"
SHORT_PRED = ROOT / "data" / "vishal" / "orh_pb_output_short" / "test_predictions.csv"

COST_FRAC = 0.0010            # round trip, fraction of entry price (same as the dry run)
DEFAULT_KS = (3, 5)


# ─────────────────────────────────────────────────────────────── data
def add_net_r(frame: pd.DataFrame, cost: float = COST_FRAC) -> pd.DataFrame:
    """net R = stored gross R minus the round-trip cost expressed in R."""
    out = frame.copy()
    risk_frac = out["risk_pct"] / 100.0
    risk_frac = risk_frac.where(risk_frac > 0)
    out["net_r"] = out["r_multiple"] - cost / risk_frac
    return out


def load_events(path, cost: float = COST_FRAC, predictions=None) -> pd.DataFrame:
    d = pd.read_csv(path)
    required = {"symbol", "date", "trigger_time", "good_trade", "r_multiple", "risk_pct"}
    missing = sorted(required - set(d.columns))
    if missing:
        raise SystemExit(f"{path}: missing columns {missing}")
    d["date"] = pd.to_datetime(d["date"]).dt.normalize()
    d["trigger_time"] = d["trigger_time"].astype(str)
    d = add_net_r(d, cost)
    if predictions is not None:
        p = pd.read_csv(predictions, parse_dates=["date"])
        p["date"] = p["date"].dt.normalize()
        d = d.merge(p[["symbol", "date", "predicted_proba"]], on=["symbol", "date"],
                    how="left", validate="one_to_one")
    else:
        d["predicted_proba"] = np.nan
    return d.sort_values(["date", "trigger_time", "symbol"]).reset_index(drop=True)


# ─────────────────────────────────────────────────────────────── folds
@dataclass
class Fold:
    """Expanding fold.  Every field is a sorted index of event-bearing sessions."""
    label: str
    train: pd.DatetimeIndex
    val: pd.DatetimeIndex
    test: pd.DatetimeIndex
    purge_train: pd.DatetimeIndex
    embargo_val: pd.DatetimeIndex
    purge_val: pd.DatetimeIndex
    embargo_test: pd.DatetimeIndex

    @property
    def excluded(self) -> pd.DatetimeIndex:
        parts = [self.purge_train, self.embargo_val, self.purge_val, self.embargo_test]
        return pd.DatetimeIndex(sorted(set().union(*[set(p) for p in parts])))


def build_folds(dates, purge: int = 1, embargo: int = 1) -> list[Fold]:
    """Expanding folds with a purge (tail of the earlier partition) and an embargo
    (head of the later partition) at each boundary.

    The calendar is the set of sessions present in `dates`, not every exchange
    day: a session with no events contributes no rows, so purging it would be a
    no-op.  Sessions are never shuffled and each session belongs to one place.
    """
    if purge < 0 or embargo < 0:
        raise ValueError("purge and embargo must be >= 0")

    idx = pd.DatetimeIndex(sorted(pd.to_datetime(pd.Series(list(dates))).unique()))
    if len(idx) == 0:
        return []
    years = idx.year
    folds: list[Fold] = []

    for ty in range(int(years.min()) + 2, int(years.max()) + 1):
        train = idx[years <= ty - 2]
        val = idx[years == ty - 1]
        test = idx[years == ty]
        if min(len(train), len(val), len(test)) <= max(purge + embargo, 1):
            continue

        train, purge_train = train[:len(train) - purge], train[len(train) - purge:]
        val, embargo_val = val[embargo:], val[:embargo]
        val, purge_val = val[:len(val) - purge], val[len(val) - purge:]
        test, embargo_test = test[embargo:], test[:embargo]

        if min(len(train), len(test)) == 0 or len(val) == 0:
            continue
        # chronological by construction; fail loudly if that ever stops being true
        if not (train.max() < val.min() < test.min()):
            raise AssertionError(f"fold {ty}: partitions are not chronological")
        folds.append(Fold(
            label=f"test {ty} (train<={ty - 2}, val={ty - 1})",
            train=train, val=val, test=test,
            purge_train=purge_train, embargo_val=embargo_val,
            purge_val=purge_val, embargo_test=embargo_test,
        ))
    return folds


def fold_frames(events: pd.DataFrame, fold: Fold):
    d = events["date"]
    return (events[d.isin(fold.train)].copy(),
            events[d.isin(fold.val)].copy(),
            events[d.isin(fold.test)].copy())


# ──────────────────────────────────────────────────────────── selectors
# Each selector gets one day's rows and returns the index of the k picks.
def select_first(day: pd.DataFrame, k: int, rng) -> pd.Index:
    """First setups of the day by clock time."""
    return day.sort_values(["trigger_time", "symbol"]).head(k).index


def select_random(day: pd.DataFrame, k: int, rng) -> pd.Index:
    """Uniform random k of the day; `rng` makes it reproducible."""
    return day.iloc[rng.choice(len(day), size=k, replace=False)].index


def select_oracle(day: pd.DataFrame, k: int, rng) -> pd.Index:
    """Best k by realised net R.  Diagnostic upper bound, not a strategy."""
    return day.sort_values(["net_r", "symbol"], ascending=[False, True]).head(k).index


def select_model(day: pd.DataFrame, k: int, rng) -> pd.Index:
    """Rank by a stored model probability (optional, needs `predicted_proba`)."""
    return day.sort_values(["predicted_proba", "symbol"], ascending=[False, True]).head(k).index


SELECTORS = {
    "first": select_first,
    "random": select_random,
    "oracle": select_oracle,
    "model": select_model,
}


def daily_metrics(events: pd.DataFrame, selector, k: int, seed: int = 0) -> pd.DataFrame:
    """One row per eligible session: precision@k and mean net R of the selection.

    A session is eligible only if it produced at least k setups, so precision@5
    is not silently diluted by days with one candidate.  Days are weighted
    equally: the unit of evidence is the session, not the row.
    """
    rng = np.random.default_rng([int(seed), int(k)])
    rows = []
    for dt, day in events.groupby("date", sort=True):
        if len(day) < k:
            continue
        chosen = day.loc[selector(day, k, rng)]
        rows.append((dt, float(chosen["good_trade"].mean()), float(chosen["net_r"].mean())))
    return pd.DataFrame(rows, columns=["date", "prec", "net_r"])


# ──────────────────────────────────────────────────────────── bootstrap
def session_bootstrap_indices(n_days: int, n_boot: int = 2000, seed: int = 0) -> np.ndarray:
    """(n_boot, n_days) indices.  Each row resamples whole sessions with replacement."""
    rng = np.random.default_rng(int(seed))
    return rng.integers(0, n_days, size=(int(n_boot), int(n_days)))


def bootstrap_ci(values, n_boot: int = 2000, seed: int = 0) -> dict:
    """Percentile 95% CI of the mean, resampling complete sessions."""
    v = np.asarray(values, dtype=float)
    v = v[~np.isnan(v)]
    if v.size == 0:
        return {"n": 0, "mean": float("nan"), "lo": float("nan"), "hi": float("nan")}
    draws = session_bootstrap_indices(v.size, n_boot, seed)
    means = v[draws].mean(axis=1)
    return {"n": int(v.size), "mean": float(v.mean()),
            "lo": float(np.quantile(means, 0.025)), "hi": float(np.quantile(means, 0.975))}


# ───────────────────────────────────────────────────────────────── run
def _summary(part: pd.DataFrame) -> dict:
    return {
        "sessions": int(part["date"].nunique()),
        "events": int(len(part)),
        "pos_rate": float(part["good_trade"].mean()) if len(part) else float("nan"),
        "net_r": float(part["net_r"].mean()) if len(part) else float("nan"),
        "start": str(part["date"].min().date()) if len(part) else None,
        "end": str(part["date"].max().date()) if len(part) else None,
    }


def _fmt(stat: dict, sign: bool = False) -> str:
    if not stat["n"]:
        return "n/a"
    if sign:
        return f"{stat['mean']:+.3f} [{stat['lo']:+.3f}, {stat['hi']:+.3f}]"
    return f"{stat['mean']:.3f} [{stat['lo']:.3f}, {stat['hi']:.3f}]"


def run(events: pd.DataFrame, purge: int, embargo: int, ks, n_boot: int, seed: int,
        selectors, verbose: bool = True) -> dict:
    folds = build_folds(events["date"].unique(), purge, embargo)
    result = {"config": {"purge": purge, "embargo": embargo, "bootstrap": n_boot,
                         "seed": seed, "ks": list(ks), "selectors": list(selectors),
                         "sessions": int(events["date"].nunique()),
                         "events": int(len(events))},
              "folds": [], "pooled": []}
    pooled: dict[tuple[str, int], dict[str, list]] = {
        (s, k): {"prec": [], "net_r": [], "dates": []} for s in selectors for k in ks}

    for fold in folds:
        train, val, test = fold_frames(events, fold)
        head = {
            "label": fold.label,
            "train": _summary(train), "val": _summary(val), "test": _summary(test),
            "excluded": [str(d.date()) for d in fold.excluded],
            "purged": [str(d.date()) for d in fold.purge_train] + [str(d.date()) for d in fold.purge_val],
            "embargoed": [str(d.date()) for d in fold.embargo_val] + [str(d.date()) for d in fold.embargo_test],
            "scores": {},
        }
        if verbose:
            print(f"\n{'=' * 100}")
            print(f"FOLD {fold.label}   purge={purge} embargo={embargo}   seed={seed}   boot={n_boot}")
            dropped = ", ".join(str(d.date()) for d in fold.excluded)
            print(f"  excluded sessions: {dropped if dropped else 'none'}")
            for name, part in (("train", train), ("val", val), ("test", test)):
                s = _summary(part)
                print(f"  {name:<5} {s['start']}..{s['end']}  {s['sessions']:>4} sessions  "
                      f"{s['events']:>5} events  {s['pos_rate'] * 100:>5.1f}% pos  net {s['net_r']:+.3f}R")
            print(f"  {'selector':<9}{'k':>2} {'days':>5}  precision@k [95% CI]      net R@k [95% CI]")

        for name in selectors:
            for k in ks:
                part = test
                if name == "model":
                    part = part[part["predicted_proba"].notna()]
                table = daily_metrics(part, SELECTORS[name], k, seed)
                prec = bootstrap_ci(table["prec"], n_boot, seed)
                netr = bootstrap_ci(table["net_r"], n_boot, seed)
                head["scores"][f"{name}@{k}"] = {"days": int(len(table)), "prec": prec, "net_r": netr,
                                                 "coverage": float(len(table) / max(part["date"].nunique(), 1))}
                pooled[(name, k)]["prec"].extend(table["prec"].tolist())
                pooled[(name, k)]["net_r"].extend(table["net_r"].tolist())
                pooled[(name, k)]["dates"].extend([str(d.date()) for d in table["date"]])
                if verbose:
                    print(f"  {name:<9}{k:>2} {len(table):>5}  {_fmt(prec):<24}  {_fmt(netr, sign=True)}")
        result["folds"].append(head)

    if verbose and len(folds) > 1:
        print(f"\n{'=' * 100}")
        print("POOLED over fold test partitions (same seed, sessions pooled; disjoint years)")
        print(f"  {'selector':<9}{'k':>2} {'days':>5}  precision@k [95% CI]      net R@k [95% CI]")
    for name in selectors:
        for k in ks:
            p = pooled[(name, k)]
            prec = bootstrap_ci(p["prec"], n_boot, seed)
            netr = bootstrap_ci(p["net_r"], n_boot, seed)
            result["pooled"].append({"selector": name, "k": k, "days": len(p["prec"]),
                                     "prec": prec, "net_r": netr})
            if verbose and len(folds) > 1:
                print(f"  {name:<9}{k:>2} {len(p['prec']):>5}  {_fmt(prec):<24}  {_fmt(netr, sign=True)}")

    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ORH_PB walk-forward validation harness (read-only)")
    ap.add_argument("--csv", type=Path, default=None, help="events CSV (default: long side)")
    ap.add_argument("--short", action="store_true", help="use the short-side events and model")
    ap.add_argument("--purge", type=int, default=1, help="sessions dropped from the earlier side of a boundary")
    ap.add_argument("--embargo", type=int, default=1, help="sessions dropped from the later side of a boundary")
    ap.add_argument("--ks", default=",".join(map(str, DEFAULT_KS)), help="k values, e.g. 3,5")
    ap.add_argument("--boot", type=int, default=2000, help="bootstrap resamples")
    ap.add_argument("--seed", type=int, default=0, help="seed for bootstrap and random selector")
    ap.add_argument("--cost", type=float, default=COST_FRAC, help="round-trip cost as a fraction of entry price")
    ap.add_argument("--model", action="store_true", help="also score a stored predicted_proba column")
    ap.add_argument("--json", action="store_true", help="print machine-readable results")
    args = ap.parse_args(argv)

    csv = args.csv or (SHORT_CSV if args.short else LONG_CSV)
    pred = None
    if args.model:
        pred = SHORT_PRED if args.short else LONG_PRED
        if not Path(pred).exists():
            raise SystemExit(f"--model: predictions not found at {pred}")

    events = load_events(csv, args.cost, pred)
    dropped = int(events["net_r"].isna().sum())
    ks = tuple(int(x) for x in args.ks.split(",") if x.strip())
    selectors = ["first", "random", "oracle"] + (["model"] if args.model else [])

    if not args.json:
        print(f"events {csv}")
        print(f"  {len(events)} rows, {events['date'].nunique()} sessions, "
              f"{events['date'].min().date()}..{events['date'].max().date()}")
        print(f"  cost {args.cost:.4f} of entry, net_r = gross_r - cost/(risk_pct/100)")
        if dropped:
            print(f"  WARNING: {dropped} rows dropped from Net R (non-positive risk)")
        print(f"  seed {args.seed} (bootstrap and random selector), {args.boot} resamples")

    res = run(events, args.purge, args.embargo, ks, args.boot, args.seed, selectors,
              verbose=not args.json)
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
