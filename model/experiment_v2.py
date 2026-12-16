"""Phase 3: train on label v2 and score the selectors through the walk-forward folds.

Read-only with respect to artifacts: each fold fits throwaway LightGBM models on
its train partition and scores its test partition. Nothing is saved, no threshold
is chosen on test data.

Variants compared on identical eligible events (same day universe, same k):

    first        first setups of the day by clock time
    random       uniform random k of the day (seeded)
    oracle       best k by realised net R (diagnostic upper bound)
    M0           binary classifier on the OLD label good_trade, rank by P(good)
                 (comparator: what v2 has to beat, trained in this same harness)
    M1           binary reversal classifier on cls_reversal, rank by 1 - P(reversal)
    M2           three-class cls_v2, rank by argmax class then P(runner)
    M3           three-class, rank by P(runner)
    M4           three-class, rank by P(runner) - P(reversal)
    M5           three-class with a reversal gate: drop events above the
                 fold's validation q70 of P(reversal), then rank by P(runner)

Hyperparameters are the pipeline's (200 trees, lr 0.05, depth 6, 31 leaves,
random_state 42).  The gate quantile comes from the validation partition, never
from test.  2025-2026 has been inspected before: folds 2 and 3 are out-of-sample
in time, not untouched.

    python model/experiment_v2.py
    python model/experiment_v2.py --json > results.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import lightgbm as lgb
from sklearn.metrics import average_precision_score, confusion_matrix

from model.orh_pb_pipeline import FEATURE_COLS
from model.walk_forward import (bootstrap_ci, build_folds, fold_frames,
                                session_bootstrap_indices)

LONG_CSV = ROOT / "data" / "vishal" / "orh_pb_output" / "events_labeled.csv"
SHORT_CSV = ROOT / "data" / "vishal" / "orh_pb_output_short" / "events_labeled.csv"

KS = (3, 5)
SEED = 0
GATE_Q = 0.70           # fixed a priori: keep the 70% least reversal-prone names
CLF = dict(n_estimators=200, learning_rate=0.05, max_depth=6, num_leaves=31,
           random_state=42, verbose=-1)
CLASS_NAMES = {0: "reversal", 1: "weak", 2: "runner"}


# ─────────────────────────────────────────────────────────────── data
def load(path: Path) -> pd.DataFrame:
    d = pd.read_csv(path, parse_dates=["date"])
    need = set(FEATURE_COLS) | {"cls_v2", "cls_reversal", "cls_runner", "r_net_10bps",
                                "good_trade", "trigger_time", "symbol", "date"}
    missing = sorted(need - set(d.columns))
    if missing:
        raise SystemExit(f"{path}: missing columns {missing}")
    return d.sort_values(["date", "trigger_time", "symbol"]).reset_index(drop=True)


def design(frame: pd.DataFrame, median: pd.Series | None = None):
    X = frame[FEATURE_COLS].astype(float).replace([np.inf, -np.inf], np.nan)
    if median is None:
        median = X.median()
    return X.fillna(median), median


# ─────────────────────────────────────────────────────────────── models
def fit(train: pd.DataFrame):
    X, median = design(train)
    pos = int(train["cls_reversal"].sum())
    neg = len(train) - pos
    binary = lgb.LGBMClassifier(scale_pos_weight=neg / max(pos, 1), objective="binary", **CLF)
    binary.fit(X, train["cls_reversal"].astype(int))

    multi = lgb.LGBMClassifier(objective="multiclass", num_class=3, **CLF)
    multi.fit(X, train["cls_v2"].astype(int))

    pos_old = int(train["good_trade"].sum())
    old = lgb.LGBMClassifier(scale_pos_weight=(len(train) - pos_old) / max(pos_old, 1),
                             objective="binary", **CLF)
    old.fit(X, train["good_trade"].astype(int))
    return {"binary": binary, "multi": multi, "old": old, "median": median}


def predict(models: dict, frame: pd.DataFrame) -> pd.DataFrame:
    X, _ = design(frame, models["median"])
    out = frame.copy()
    out["p_rev"] = models["binary"].predict_proba(X)[:, 1]
    out["p_good_old"] = models["old"].predict_proba(X)[:, 1]
    P = models["multi"].predict_proba(X)
    out["p_rev3"], out["p_weak"], out["p_runner"] = P[:, 0], P[:, 1], P[:, 2]
    order = np.array([0, 1, 2])
    out["pred_class"] = order[P.argmax(axis=1)]
    out["m4_score"] = out["p_runner"] - out["p_rev3"]
    return out


# ─────────────────────────────────────────────────────────── selectors
def sel_first(day: pd.DataFrame, k: int) -> pd.DataFrame:
    return day.sort_values(["trigger_time", "symbol"]).head(k)


def sel_random(day: pd.DataFrame, k: int, rng) -> pd.DataFrame:
    return day.iloc[rng.choice(len(day), size=k, replace=False)]


def sel_oracle(day: pd.DataFrame, k: int) -> pd.DataFrame:
    return day.sort_values(["r_net_10bps", "symbol"], ascending=[False, True]).head(k)


def sel_by(score: str, ascending: bool = False):
    def pick(day: pd.DataFrame, k: int) -> pd.DataFrame:
        return day.sort_values([score, "symbol"], ascending=[ascending, True]).head(k)
    return pick


def sel_argmax(day: pd.DataFrame, k: int) -> pd.DataFrame:
    return day.sort_values(["pred_class", "p_runner", "symbol"],
                           ascending=[False, False, True]).head(k)


# ───────────────────────────────────────────────────────────── metrics
def day_metrics(events: pd.DataFrame, k: int, pick, rng=None) -> pd.DataFrame:
    rows = []
    for dt, day in events.groupby("date", sort=True):
        if len(day) < k:
            continue
        chosen = pick(day, k, rng) if rng is not None else pick(day, k)
        rows.append({
            "date": dt,
            "good": float(chosen["good_trade"].mean()),
            "runner": float(chosen["cls_runner"].mean()),
            "rev": float(chosen["cls_reversal"].mean()),
            "net": float(chosen["r_net_10bps"].mean()),
            "runner_sel": int(chosen["cls_runner"].sum()),
            "runner_total": int(day["cls_runner"].sum()),
        })
    return pd.DataFrame(rows)


def boot_ratio(num, den, n_boot=2000, seed=SEED) -> dict:
    num = np.asarray(num, float)
    den = np.asarray(den, float)
    if den.sum() == 0:
        return {"mean": float("nan"), "lo": float("nan"), "hi": float("nan")}
    idx = session_bootstrap_indices(len(num), n_boot, seed)
    ratios = num[idx].sum(axis=1) / np.maximum(den[idx].sum(axis=1), 1e-9)
    return {"mean": float(num.sum() / den.sum()),
            "lo": float(np.quantile(ratios, 0.025)),
            "hi": float(np.quantile(ratios, 0.975))}


def summarise(table: pd.DataFrame, sessions: int) -> dict:
    return {
        "days": int(len(table)),
        "coverage": float(len(table) / max(sessions, 1)),
        "p_good": bootstrap_ci(table["good"], seed=SEED),
        "p_runner": bootstrap_ci(table["runner"], seed=SEED),
        "rev_share": bootstrap_ci(table["rev"], seed=SEED),
        "net": bootstrap_ci(table["net"], seed=SEED),
        "runner_capture": boot_ratio(table["runner_sel"], table["runner_total"]),
    }


def score_variant(test: pd.DataFrame, k: int, pick, sessions: int) -> dict:
    return summarise(day_metrics(test, k, pick), sessions)


# ───────────────────────────────────────────────────────────────── run
def run(events: pd.DataFrame, verbose: bool = True) -> dict:
    folds = build_folds(events["date"].unique(), purge=1, embargo=1)
    result = {"folds": [], "pooled": {}, "confusion": {}, "pr_auc": {}}

    for fold in folds:
        train, val, test = fold_frames(events, fold)
        models = fit(train)
        val_p = predict(models, val)
        test_p = predict(models, test)

        gate = float(val_p["p_rev"].quantile(GATE_Q))
        gated = test_p[test_p["p_rev"] <= gate]

        variants = {
            "first": sel_first,
            "random": ("random", np.random.default_rng([SEED, fold.test[0].year])),
            "oracle": sel_oracle,
            "M0": sel_by("p_good_old"),
            "M1": sel_by("p_rev", ascending=True),
            "M2": sel_argmax,
            "M3": sel_by("p_runner"),
            "M4": sel_by("m4_score"),
        }
        scores = {}
        for name, pick in variants.items():
            for k in KS:
                if isinstance(pick, tuple):
                    fn = lambda day, kk, rng=pick[1]: sel_random(day, kk, rng)
                    scores[f"{name}@{k}"] = score_variant(test_p, k, fn, len(fold.test))
                else:
                    scores[f"{name}@{k}"] = score_variant(test_p, k, pick, len(fold.test))

        # gate variant: same gate applied to every selector for a like-for-like read
        gate_picks = {"M5": sel_by("p_runner"), "M5-first": sel_first}
        for name, pick in gate_picks.items():
            for k in KS:
                scores[f"{name}@{k}"] = score_variant(gated, k, pick, len(fold.test))

        cm3 = confusion_matrix(test_p["cls_v2"], test_p["pred_class"], labels=[0, 1, 2])
        cm2 = confusion_matrix(test_p["cls_reversal"],
                               (test_p["p_rev"] >= 0.5).astype(int), labels=[0, 1])
        result["folds"].append({
            "label": fold.label,
            "train": {"sessions": len(fold.train), "events": int(len(train))},
            "val": {"sessions": len(fold.val), "events": int(len(val))},
            "test": {"sessions": len(fold.test), "events": int(len(test)),
                     "rev_rate": float(test["cls_reversal"].mean()),
                     "runner_rate": float(test["cls_runner"].mean())},
            "gate": gate,
            "scores": scores,
            "confusion_3": cm3.tolist(),
            "confusion_2": cm2.tolist(),
            "pr_auc": {
                "rev": float(average_precision_score(test["cls_reversal"], test_p["p_rev"])),
                "runner": float(average_precision_score(test["cls_runner"], test_p["p_runner"])),
                "runner_m4": float(average_precision_score(test["cls_runner"], test_p["m4_score"])),
                "weak": float(average_precision_score(test["cls_v2"] == 1, test_p["p_weak"])),
                "good_old": float(average_precision_score(test["good_trade"], test_p["p_good_old"])),
            },
        })
        if verbose:
            print_fold(result["folds"][-1])

        result.setdefault("_test_frames", []).append(test_p)
        result.setdefault("_gated_frames", []).append(gated)

    # pooled: concatenated test partitions, same selectors, bootstrap over days
    test_all = pd.concat(result.pop("_test_frames"), ignore_index=True)
    gated_all = pd.concat(result.pop("_gated_frames"), ignore_index=True)
    sessions = int(test_all["date"].nunique())

    pooled = {}
    for name, pick in {
        "first": sel_first,
        "random": ("random", np.random.default_rng([SEED, 9999])),
        "oracle": sel_oracle,
        "M0": sel_by("p_good_old"),
        "M1": sel_by("p_rev", ascending=True),
        "M2": sel_argmax,
        "M3": sel_by("p_runner"),
        "M4": sel_by("m4_score"),
    }.items():
        for k in KS:
            fn = (lambda day, kk, rng=pick[1]: sel_random(day, kk, rng)) if isinstance(pick, tuple) else pick
            pooled[f"{name}@{k}"] = score_variant(test_all, k, fn, sessions)

    gate_thr = float(np.median([f["gate"] for f in result["folds"]]))
    for name, pick in {"M5": sel_by("p_runner"), "M5-first": sel_first}.items():
        for k in KS:
            pooled[f"{name}@{k}"] = score_variant(gated_all, k, pick, sessions)
    result["pooled"] = pooled
    result["gate"] = gate_thr

    result["pr_auc"]["pooled"] = {
        "rev": float(average_precision_score(test_all["cls_reversal"], test_all["p_rev"])),
        "runner": float(average_precision_score(test_all["cls_runner"], test_all["p_runner"])),
        "runner_m4": float(average_precision_score(test_all["cls_runner"], test_all["m4_score"])),
        "weak": float(average_precision_score(test_all["cls_v2"] == 1, test_all["p_weak"])),
        "good_old": float(average_precision_score(test_all["good_trade"], test_all["p_good_old"])),
    }
    result["base_rates"] = {
        "good": float(test_all["good_trade"].mean()),
        "rev": float(test_all["cls_reversal"].mean()),
        "runner": float(test_all["cls_runner"].mean()),
    }
    result["confusion_3"] = confusion_matrix(test_all["cls_v2"], test_all["pred_class"],
                                             labels=[0, 1, 2]).tolist()
    result["confusion_2"] = confusion_matrix(test_all["cls_reversal"],
                                             (test_all["p_rev"] >= 0.5).astype(int),
                                             labels=[0, 1]).tolist()
    return result


# ───────────────────────────────────────────────────────────── reporting
def _row(name: str, k: int, s: dict) -> str:
    return (f"  {name:<10}{k:>2} {s['days']:>5} {s['coverage'] * 100:>8.0f}%"
            f" {s['p_good']['mean']:>7.3f} {s['p_runner']['mean']:>8.3f}"
            f" {s['rev_share']['mean']:>7.3f} {s['runner_capture']['mean']:>8.3f}"
            f" {s['net']['mean']:>+8.3f}"
            f" [{s['net']['lo']:+.3f},{s['net']['hi']:+.3f}]")


HEADER = ("  selector    k  days coverage  P(good) P(runner) rev%   run.cap   net R      [95% CI]")


def print_fold(fold: dict) -> None:
    t = fold["test"]
    print(f"\n{'=' * 112}")
    print(f"FOLD {fold['label']}   train {fold['train']['events']} ev / "
          f"val {fold['val']['events']} ev / test {t['events']} ev on {t['sessions']} sessions")
    print(f"  test base rates: reversal {t['rev_rate']:.3f}  runner {t['runner_rate']:.3f}"
          f"   gate q70(p_rev) on val = {fold['gate']:.3f}")
    print(f"  PR-AUC  reversal {fold['pr_auc']['rev']:.3f}   runner {fold['pr_auc']['runner']:.3f}"
          f"   runner(m4) {fold['pr_auc']['runner_m4']:.3f}   weak {fold['pr_auc']['weak']:.3f}"
          f"   | old good_trade {fold['pr_auc']['good_old']:.3f}")
    print(HEADER)
    for key, s in fold["scores"].items():
        name, k = key.rsplit("@", 1)
        print(_row(name, int(k), s))


def print_pooled(res: dict) -> None:
    print(f"\n{'=' * 112}")
    print(f"POOLED test partitions   base rates: good {res['base_rates']['good']:.3f}  "
          f"reversal {res['base_rates']['rev']:.3f}  runner {res['base_rates']['runner']:.3f}")
    print(f"  pooled PR-AUC  reversal {res['pr_auc']['pooled']['rev']:.3f}   "
          f"runner {res['pr_auc']['pooled']['runner']:.3f}   "
          f"runner(m4) {res['pr_auc']['pooled']['runner_m4']:.3f}   "
          f"weak {res['pr_auc']['pooled']['weak']:.3f}   "
          f"| old good_trade {res['pr_auc']['pooled']['good_old']:.3f}")
    print(HEADER)
    for key, s in res["pooled"].items():
        name, k = key.rsplit("@", 1)
        print(_row(name, int(k), s))

    print("\n  confusion, three-class (rows actual, cols predicted 0 rev / 1 weak / 2 runner)")
    print(pd.DataFrame(res["confusion_3"], index=["rev", "weak", "runner"],
                       columns=["rev", "weak", "runner"]).to_string())
    print("\n  confusion, binary reversal at p>=0.5 (rows actual, cols predicted)")
    print(pd.DataFrame(res["confusion_2"], index=["not_rev", "rev"],
                       columns=["not_rev", "rev"]).to_string())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="label v2 selector experiment (read-only)")
    ap.add_argument("--short", action="store_true")
    ap.add_argument("--csv", type=Path, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    path = args.csv or (SHORT_CSV if args.short else LONG_CSV)
    events = load(path)
    res = run(events, verbose=not args.json)
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print_pooled(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
