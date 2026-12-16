# ORH_PB Momentum Pullback Pipeline

## Quick Start

### 1. Install dependencies
```bash
pip install pandas numpy lightgbm scikit-learn joblib

python probe_day.py MPHASIS 2026-12-15              # long-side probe
python probe_day.py SWIGGY 2026-12-11 short         # short-side probe (real prices)
python orh_pb_pipeline.py                           # long model  -> orh_pb_output/
python orh_pb_pipeline.py short                     # short model -> orh_pb_output_short/
```

### 2. Dry run a completed session

Run from the repo root; replace `YYYY-MM-DD` with the session date:

```bash
python data/vishal/research/dry_run_today.py YYYY-MM-DD          # long model
python data/vishal/research/dry_run_today.py YYYY-MM-DD short    # short model (real prices)
```

Scores every setup the v5 rule found that day with the matching trained model,
shows the real outcome, and applies the 10 bps cost assumption. History is
replayed up to the day before, so stock-personality features are current.

### 3. Walk-forward validation

Extending windows (`train <= T-2 | val T-1 | test T`), 1-session purge and
embargo at every boundary, session-block bootstrap, first/random/oracle baselines.
Read-only; trains nothing.

```bash
python model/walk_forward.py                 # long events
python model/walk_forward.py --short         # short events
python model/walk_forward.py --json          # machine-readable
python -m unittest tests.test_walk_forward   # harness tests
```

`--purge`, `--embargo`, `--boot`, `--seed`, `--ks 3,5` and `--cost` are adjustable.
Warning: 2025-2026 has already been inspected, so a fold test there is an
out-of-sample split, not an untouched holdout.

### 4. Labels v2 (additive)

```bash
python model/label_v2.py --dry-run   # recompute + verify + report, writes nothing
python model/label_v2.py             # long, in place
python model/label_v2.py --short     # short, in place
```

Adds `cls_reversal` / `cls_runner` / `cls_weak` / `cls_v2` and `r_net_10bps` next
to `good_trade`, which is left untouched. The replay is aborted unless it
reproduces every stored outcome.

**Re-run this after any pipeline retrain**: `orh_pb_pipeline.py` rewrites
`events_labeled.csv` from scratch and drops these columns.

### 5. Label v2 evaluation (read-only)

Trains throwaway models per walk-forward fold (binary reversal M1, three-class
M2–M4, old-label M0, and a validation-q70 reversal gate M5) and compares them to
first / random / oracle on identical events. Prints fold and pooled tables, PR-AUC,
confusion matrices; writes nothing. Needs `scipy` for the checks script.

```bash
python model/experiment_v2.py                 # long, tables
python model/experiment_v2.py --short         # short
python model/experiment_v2.py --json > res.json
python model/experiment_v2_checks.py          # paired tests, gate confound, rank diagnostics
python model/experiment_v2_checks.py --short
```

Result: v2 labels are more learnable than `good_trade` and fix the old model's
regression, but no variant beats first-by-time and none is net-positive. See
`docs/vishal-phase3-label-v2-2026-12-16.md`.