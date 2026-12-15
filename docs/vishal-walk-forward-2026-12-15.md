# Walk-forward validation harness

**Date:** 2026-12-15 · **Status:** implemented, tests pass, harness run on the stored events.
No labels, features, models, configs or artifacts were changed. Nothing is trained, and live
selection is untouched.

| File | Purpose |
|---|---|
| `model/walk_forward.py` | folds, selectors, session bootstrap, CLI |
| `tests/test_walk_forward.py` | 29 tests (`python -m unittest tests.test_walk_forward`) |
| `model/README.md` | one Quick Start entry for the harness |

Runs off the events CSV only (no zip, no feature computation): ~2 s per side.

---

## Folds

`train <= T-2 | validate T-1 | test T`. Boundaries get a **1-session purge** (tail of the
earlier partition) and a **1-session embargo** (head of the later partition). Sessions are
never shuffled, and every session of the fold's span lands in exactly one of
train / val / test / excluded. The calendar is the set of event-bearing sessions, so a purge
never "drops" a holiday that contributed no rows.

| Fold | Train | Val | Test | Excluded sessions |
|---|---|---|---|---|
| test 2024 | 2022 (214 sess, 1,366 ev) | 2023 (234, 1,436) | 2024 (223, 1,401) | 2022-12-30, 2023-01-02, 2023-12-29, 2024-01-01 |
| test 2025 | ≤2023 (450, 2,815) | 2024 (222, 1,396) | 2025 (225, 1,845) | 2023-12-29, 2024-01-01, 2024-12-31, 2025-01-01 |
| test 2026 | ≤2024 (674, 4,215) | 2025 (224, 1,823) | 2026 (217, 1,848) | 2024-12-31, 2025-01-01, 2025-12-31, 2026-01-01 |

A fourth fold (train ≤2025, val 2026) has no test year, so it is not produced. Test
partitions cover 665 sessions; train grows 214 → 450 → 674.

## Baselines (long, 10 bps)

`days` = sessions with at least `k` setups, so precision@5 is not diluted by one-candidate
days. Precision and net R are averaged **per session**, then bootstrapped over sessions
(2,000 resamples, seed 0).

**Pooled over the three test partitions** (550 sessions @3, 396 @5):

| Selector | k | days | Precision@k [95% CI] | Net R@k [95% CI] |
|---|---:|---:|---|---|
| first by time | 3 | 550 | 0.324 [0.299, 0.347] | −0.134 [−0.206, −0.065] |
| first by time | 5 | 396 | 0.334 [0.311, 0.358] | −0.107 [−0.176, −0.041] |
| random | 3 | 550 | 0.299 [0.276, 0.322] | −0.218 [−0.288, −0.149] |
| random | 5 | 396 | 0.316 [0.294, 0.337] | −0.161 [−0.225, −0.096] |
| oracle | 3 | 550 | 0.635 [0.602, 0.667] | +0.811 [+0.721, +0.902] |
| oracle | 5 | 396 | 0.593 [0.561, 0.623] | +0.702 [+0.608, +0.786] |

Per fold, net R@3 / net R@5:

| Fold | first | random | oracle |
|---|---|---|---|
| 2024 | −0.081 / −0.066 | −0.117 / −0.082 | +0.740 / +0.673 |
| 2025 | −0.134 / −0.061 | −0.256 / −0.207 | +0.791 / +0.798 |
| 2026 | −0.185 / −0.178 | −0.278 / −0.180 | +0.902 / +0.638 |

**Short, pooled** (581 sessions @3, 459 @5) corroborates: first −0.196 / −0.176,
random −0.286 / −0.241, oracle +0.796 / +0.628. Short folds: 2024 −0.174, 2025 −0.169,
2026 −0.247 for first@3.

## What the numbers say

- **There is real dispersion to capture.** Oracle@3 (+0.811R, precision 0.635) versus
  first@3 (−0.134R, 0.324) is a **~0.95R per-trade gap**. A selector that merely recovers a
  third of it would be profitable; the upper bound is not the issue.
- **Clock order carries no edge.** First-by-time beats random by ~0.08R on 3 picks and ~0.05R
  on 5 — real but small, and the confidence intervals overlap. Its precision equals the
  ~32% base rate, so "take the earliest setups" is a neutral control, not a strategy.
- **Break-even is just above the best naive rule.** First@5 is −0.107R long and −0.176R short,
  so a selector needs to add roughly 0.1–0.2R per trade over "take the first five" to break
  even. Every honest baseline is negative after 10 bps on every fold; that is the bar the
  model must clear, and it is now measurable.
- **Top-5 is only available on 60% of sessions** (396 of 665; 459 of 686 short). Any
  "rank the top 5 every day" rule needs an explicit behaviour for thin days.
- **The stored model still sits below first-by-time.** Scoring `test_predictions.csv` through
  `--model` gives −0.252R @3 (370 days) and −0.184R @5 (283 days), against −0.134R and
  −0.107R for first-by-time. The day sets differ (probabilities exist only for 2025–2026) and
  it is a fixed model trained on ≤2024, so only those test years are valid for it — but on
  them it does not clear the bar.
- Fold 2026 is the weakest (first −0.185R, base rate 30.6%) and fold 2024 the least negative;
  the drift is gradual, not a regime break.

## Design decisions

- **Session is the unit of evidence.** Bootstrap resamples whole dates; precision averages
  dates, not rows. A 9-event session and a 1-event session carry equal weight.
- **Eligibility is per k.** A day enters precision@5 only if it produced 5 setups; the `days`
  column is the honest coverage figure.
- **Net R uses stored `r_multiple` minus `cost/(risk_pct/100)`**, so cost is in R and scales
  with stop width. `--cost 0` gives gross.
- **Selectors are pluggable functions** `(day, k, rng) -> index`. The three baselines are
  `first`, `random`, `oracle`. A fourth, `model`, ranks a stored `predicted_proba` column and
  is enabled only with `--model`.
- **The oracle is diagnostic only.** It is the best k by realised net R and exists to bound
  what any selector could have earned on the same days.
- **No global GroupKFold.** Splits are expanding and forward-only; a symbol-grouped global CV
  would train on 2026 to predict 2022.

## Tests

`python -m unittest tests.test_walk_forward` — 29 tests, all passing:

| Area | Covered |
|---|---|
| folds | three folds over five years; chronological ordering; expanding train; 2024/2025/2026 test years |
| purge/embargo | exactly one session dropped at each boundary; exactly two sessions separate train from val; zero purge leaves adjacent boundaries; negative purge rejected |
| separation | every session in exactly one of train/val/test/excluded; no holes inside a partition; frames contain only their partition's dates |
| bootstrap | resamples whole sessions with replacement; reproducible per seed; different seeds give different draws; constant series has zero-width CI; empty input |
| selectors | first takes earliest; oracle is an upper bound against first and 20 random draws; random is seeded, distinct, and within-day |
| metrics | sessions weighted equally, not rows (0.5 not 0.9 on a 1-vs-9 day split); ineligible days skipped |
| run | all folds × selectors scored; oracle ≥ first on net R; reproducible; config logged |

## Reproduce

```bash
python model/walk_forward.py                       # long, purge=1, embargo=1, boot=2000, seed=0
python model/walk_forward.py --short               # short
python model/walk_forward.py --json                # full results as JSON
python model/walk_forward.py --model               # add stored predicted_proba (2025-2026 only)
python model/walk_forward.py --purge 0 --embargo 0 # boundaries adjacent (sensitivity)
python -m unittest tests.test_walk_forward
```

## Caveats

- **2025–2026 is not an untouched holdout.** Folds 2 and 3 test years that have already been
  inspected repeatedly. They are out-of-sample *in time*, not clean evidence. Only the fold-1
  test year (2024) has had less attention, and it too is inside the data used for every
  earlier decision.
- **No model is trained here.** That is deliberate: the harness exists to set the bar before
  any retraining. The optional `--model` path only replays stored probabilities.
- The oracle uses realised outcomes, so it is not tradeable and its CI is a property of the
  sample, not of a strategy.
- Cost is a flat 10 bps; per-symbol impact is not modelled.
