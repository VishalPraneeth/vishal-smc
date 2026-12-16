"""Robustness checks behind Phase 3: paired comparisons, rank quality, confounds.

`experiment_v2.py` answers "which selector makes more net R".  This script asks
whether the difference is real and whether it survives the obvious confounds:

  1. paired day-level difference vs first-by-time on the SAME days
  2. the reversal gate measured within the days it keeps, not across day sets
  3. within-day rank quality (Spearman of each score vs realised net R)
  4. quintile sorting pooled over folds (does a higher score mean a better trade?)
  5. confounds: does a score just pick wide stops (low cost) or quiet days?

Everything is read-only and uses the same folds, models and seeds as
`experiment_v2.py`.

    python model/experiment_v2_checks.py
    python model/experiment_v2_checks.py --short
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.metrics import roc_auc_score

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from model.experiment_v2 import (GATE_Q, KS, SEED, fit, load, predict, sel_first,
                                 sel_by)
from model.walk_forward import build_folds, fold_frames, session_bootstrap_indices

MODELS = {
    "M0 old good": sel_by("p_good_old"),
    "M1 1-p(rev)": sel_by("p_rev", ascending=True),
    "M3 p(run)": sel_by("p_runner"),
    "M4 run-rev": sel_by("m4_score"),
}


def argmax_pick(day: pd.DataFrame, k: int) -> pd.DataFrame:
    return day.sort_values(["pred_class", "p_runner", "symbol"],
                           ascending=[False, False, True]).head(k)


def day_table(events: pd.DataFrame, k: int, pick) -> pd.Series:
    rows = {}
    for dt, day in events.groupby("date", sort=True):
        if len(day) < k:
            continue
        rows[dt] = pick(day, k)["r_net_10bps"].mean()
    return pd.Series(rows, dtype=float)


def paired(a: pd.Series, b: pd.Series, n_boot: int = 4000) -> dict:
    """a - b over the intersection of days, session bootstrap."""
    idx = a.index.intersection(b.index)
    d = (a.loc[idx] - b.loc[idx]).to_numpy(float)
    boot = session_bootstrap_indices(len(d), n_boot, SEED)
    means = d[boot].mean(axis=1)
    return {"n": len(d), "diff": float(d.mean()),
            "lo": float(np.quantile(means, 0.025)), "hi": float(np.quantile(means, 0.975)),
            "better": float((d > 1e-12).mean()), "worse": float((d < -1e-12).mean()),
            "se": float(d.std(ddof=1) / np.sqrt(len(d))) if len(d) > 1 else float("nan")}


def run(side: str) -> None:
    path = (ROOT / "data" / "vishal" /
            ("orh_pb_output" if side == "long" else "orh_pb_output_short") /
            "events_labeled.csv")
    events = load(path)
    events["cost_r"] = 0.0010 * events["entry_price"] / events["risk"]
    folds = build_folds(events["date"].unique(), purge=1, embargo=1)

    frames, gated_frames = [], []
    for fold in folds:
        train, val, test = fold_frames(events, fold)
        models = fit(train)
        val_p, test_p = predict(models, val), predict(models, test)
        gate = float(val_p["p_rev"].quantile(GATE_Q))
        test_p["gate"] = gate
        test_p["gated"] = test_p["p_rev"] <= gate
        test_p["fold"] = fold.label
        # model-free gates for the confound check, thresholds from validation too
        test_p["cost_ok"] = test_p["cost_r"] <= float(val_p["cost_r"].quantile(GATE_Q))
        test_p["wide_ok"] = test_p["risk_pct"] >= float(val_p["risk_pct"].quantile(1 - GATE_Q))
        frames.append(test_p)
        gated_frames.append(test_p[test_p["gated"]])
        print(f"fold {fold.label}: gate {gate:.3f}  test {len(test_p)} ev")

    all_ev = pd.concat(frames, ignore_index=True)
    gated = all_ev[all_ev["gated"]]
    # ranking scores, oriented so that HIGHER is meant to be better
    all_ev["rank_m1"] = -all_ev["p_rev"]
    all_ev["rank_m4"] = all_ev["m4_score"]
    all_ev["rank_m3"] = all_ev["p_runner"]
    all_ev["rank_m0"] = all_ev["p_good_old"]

    print(f"\n=== {side.upper()}  {len(all_ev)} test events on "
          f"{all_ev['date'].nunique()} sessions  {all_ev['date'].min().date()}"
          f"..{all_ev['date'].max().date()}")
    print(f"base rates: good {all_ev['good_trade'].mean():.3f}  "
          f"reversal {all_ev['cls_reversal'].mean():.3f}  "
          f"runner {all_ev['cls_runner'].mean():.3f}")

    auc = {
        "reversal (binary v2)": roc_auc_score(all_ev["cls_reversal"], all_ev["p_rev"]),
        "old good_trade": roc_auc_score(all_ev["good_trade"], all_ev["p_good_old"]),
        "runner (3-class p)": roc_auc_score(all_ev["cls_runner"], all_ev["p_runner"]),
        "runner (m4 score)": roc_auc_score(all_ev["cls_runner"], all_ev["m4_score"]),
    }
    print("\ndiscrimination (pooled test, ROC-AUC)")
    for name, v in auc.items():
        print(f"  {name:<24}{v:.3f}")

    print("\ncorrelation of the two 3-class probabilities and the confounds")
    for a, b, label in [
        ("p_runner", "p_rev3", "p(runner) vs p(reversal) [3-class]"),
        ("p_runner", "p_rev", "p(runner) vs P(reversal) [binary]"),
        ("p_rev", "cost_r", "P(reversal) vs cost in R"),
        ("p_rev", "risk_pct", "P(reversal) vs stop width %"),
        ("p_runner", "cost_r", "p(runner) vs cost in R"),
    ]:
        rho = spearmanr(all_ev[a], all_ev[b]).statistic
        print(f"  {label:<42}{rho:+.3f}")

    # ── 1. paired day-level difference vs first, same days
    for k in KS:
        print(f"\n=== paired, k={k}: selector minus first-by-time on the same days")
        base = day_table(all_ev, k, sel_first)
        picks = {"M0 old good": MODELS["M0 old good"], "M1 1-p(rev)": MODELS["M1 1-p(rev)"],
                 "M2 argmax": argmax_pick, "M3 p(run)": MODELS["M3 p(run)"],
                 "M4 run-rev": MODELS["M4 run-rev"]}
        for name, pick in picks.items():
            s = paired(day_table(all_ev, k, pick), base)
            print(f"  {name:<12} diff {s['diff']:+.3f}R  "
                  f"[{s['lo']:+.3f},{s['hi']:+.3f}]  better {s['better'] * 100:>4.0f}%  "
                  f"worse {s['worse'] * 100:>4.0f}%  n={s['n']}")

        # ── 2. the gate, measured inside the days it keeps
        base_all = day_table(all_ev, k, sel_first)
        g_first = day_table(gated, k, sel_first)
        g_rank = day_table(gated, k, MODELS["M3 p(run)"])
        g_m1 = day_table(gated, k, MODELS["M1 1-p(rev)"])
        idx = base_all.index.intersection(g_first.index)
        d = (g_first.loc[idx] - base_all.loc[idx]).to_numpy(float)
        boot = session_bootstrap_indices(len(d), 4000, SEED)
        means = d[boot].mean(axis=1)
        print(f"  gate+first vs first on ALL events, {len(idx)} shared days: "
              f"{d.mean():+.3f}R [{np.quantile(means, .025):+.3f},"
              f"{np.quantile(means, .975):+.3f}]  better {(d > 0).mean() * 100:.0f}%")
        for name, s in (("gate+M1", g_m1), ("gate+M3", g_rank)):
            p = paired(s, g_first)
            print(f"  {name} vs gate+first (same gated days): {p['diff']:+.3f}R "
                  f"[{p['lo']:+.3f},{p['hi']:+.3f}]")

        # ── 2b. is the model gate anything more than a cost / stop-width filter?
        for label, mask in (("model gate", all_ev["gated"]),
                            ("cost gate (val q70)", all_ev["cost_ok"]),
                            ("wide-stop gate (val q30)", all_ev["wide_ok"])):
            sub = all_ev[mask]
            s = day_table(sub, k, sel_first)
            idx = base_all.index.intersection(s.index)
            d = (s.loc[idx] - base_all.loc[idx]).to_numpy(float)
            boot = session_bootstrap_indices(len(d), 4000, SEED)
            means = d[boot].mean(axis=1)
            keep = mask.loc[all_ev.index].mean()
            print(f"  {label:<27} first@k vs first on all: {d.mean():+.3f}R "
                  f"[{np.quantile(means, .025):+.3f},{np.quantile(means, .975):+.3f}]  "
                  f"keeps {keep * 100:.0f}% of events  n={len(idx)} days")

        # ── 2c. do the models beat a random pick on the same days?
        rng = np.random.default_rng([SEED, 7])

        def sel_rand(day: pd.DataFrame, kk: int) -> pd.DataFrame:
            return day.iloc[np.sort(rng.choice(len(day), size=kk, replace=False))]

        rand = day_table(all_ev, k, sel_rand)
        for name in ("M1 1-p(rev)", "M4 run-rev", "M2 argmax"):
            pick = argmax_pick if name == "M2 argmax" else MODELS[name]
            p = paired(day_table(all_ev, k, pick), rand)
            print(f"  {name:<12} vs random: {p['diff']:+.3f}R "
                  f"[{p['lo']:+.3f},{p['hi']:+.3f}]")

        # ── 2d. v2 binary vs the old-label binary (the comparison that matters most)
        p = paired(day_table(all_ev, k, MODELS["M1 1-p(rev)"]), day_table(all_ev, k, MODELS["M0 old good"]))
        print(f"  M1 (v2) minus M0 (old label): {p['diff']:+.3f}R "
              f"[{p['lo']:+.3f},{p['hi']:+.3f}]  better {p['better'] * 100:.0f}%  "
              f"worse {p['worse'] * 100:.0f}%")

        # ── 2e. per fold, so a sign flip cannot hide in the pool
        for label in sorted(all_ev["fold"].unique()):
            sub = all_ev[all_ev["fold"] == label]
            b = day_table(sub, k, sel_first)
            for name in ("M0 old good", "M1 1-p(rev)", "M4 run-rev"):
                p = paired(day_table(sub, k, MODELS[name]), b)
                print(f"  fold {label}  {name:<12} {p['diff']:+.3f}R "
                      f"[{p['lo']:+.3f},{p['hi']:+.3f}]  n={p['n']}")

    # ── 3. within-day rank quality
    print("\n=== within-day Spearman(ranking score, net R), days with >=3 events")
    print("    (score oriented so positive = selecting high scores works)")
    tt = pd.to_datetime(all_ev["trigger_time"].astype(str), format="%H:%M:%S", errors="coerce")
    all_ev["trigger_min"] = tt.dt.hour * 60 + tt.dt.minute
    for name, col in {"M0 old good": "rank_m0", "M1 1-p(rev)": "rank_m1",
                      "M3 p(run)": "rank_m3", "M4 run-rev": "rank_m4",
                      "clock time (structural)": "trigger_min"}.items():
        vals = []
        for _dt, day in all_ev.groupby("date"):
            if len(day) < 3 or day[col].nunique() < 2:
                continue
            vals.append(spearmanr(day[col], day["r_net_10bps"]).statistic)
        vals = np.array([v for v in vals if np.isfinite(v)])
        print(f"  {name:<24}{vals.mean():+.3f}  (sd {vals.std():.3f}, "
              f"share of days negative {(vals < 0).mean() * 100:.0f}%, n={len(vals)})")

    # ── 4. does the score sort trades at all? quintiles over per-fold percentile rank
    print("\n=== net R by within-fold quintile of ranking score (q5 = top pick)")
    rows = []
    for name, col in [("M1 1-p(rev)", "rank_m1"), ("M3 p(run)", "rank_m3"),
                      ("M4 run-rev", "rank_m4"), ("M0 old good", "rank_m0")]:
        per_fold = []
        for fold in folds:
            sub = all_ev[all_ev["date"].isin(fold.test)]
            q = pd.qcut(sub[col].rank(method="first"), 5, labels=False)
            per_fold.append(sub.groupby(q)["r_net_10bps"].mean().to_numpy())
        rows.append(pd.Series(np.mean(per_fold, axis=0), name=name))
    tab = pd.DataFrame(rows)
    tab.columns = [f"q{i + 1}" for i in range(tab.shape[1])]
    print(tab.round(3).to_string())

    # ── 5. what do the selectors actually pick?
    print("\n=== composition of the k=3 picks (pooled over days)")
    picks = {"first": sel_first, "M0 old good": MODELS["M0 old good"],
             "M1 1-p(rev)": MODELS["M1 1-p(rev)"], "M2 argmax": argmax_pick,
             "M3 p(run)": MODELS["M3 p(run)"], "M4 run-rev": MODELS["M4 run-rev"],
             "oracle": sel_by("r_net_10bps")}
    for name, pick in picks.items():
        chosen = pd.concat([pick(day, 3) for _dt, day in all_ev.groupby("date")
                            if len(day) >= 3])
        print(f"  {name:<12} rev {chosen['cls_reversal'].mean():.3f}  "
              f"runner {chosen['cls_runner'].mean():.3f}  "
              f"gross {chosen['r_multiple'].mean():+.3f}  "
              f"cost {chosen['cost_r'].mean():.3f}R  "
              f"net {chosen['r_net_10bps'].mean():+.3f}  "
              f"stop% {chosen['risk_pct'].median():.2f}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Phase 3 robustness checks (read-only)")
    ap.add_argument("--short", action="store_true")
    args = ap.parse_args(argv)
    run("short" if args.short else "long")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
