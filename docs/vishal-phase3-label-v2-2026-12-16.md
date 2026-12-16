# ORH_PB label v2 — Phase 3: train and evaluate

**Date:** 2026-12-16 · **Scope:** evaluate whether the v2 labels improve setup selection.
Training and scoring only; no artifacts written, no feature added, no live behaviour touched.

> **Inspected period.** All three test folds are in 2024–2026, and 2025–2026 has been
> examined repeatedly in earlier work. Those folds are **out-of-sample in time, not
> untouched**. The only clean sample is post-2026-12-11, which this evaluation does not
> have. Treat every number below as an upper bound on what a fresh period would show.

## Decision

**Do not put any v2 model in front of first-by-time.** No variant produces a repeatable
improvement:

- The models do learn something real: the reversal classifier reaches ROC-AUC **0.620**
  (the old `good_trade` label only **0.524**), and within a day `1 − P(reversal)` ranks
  trades in the right order (Spearman **+0.261** vs realised net R).
- But the improvement does not survive the comparison that matters. Against first-by-time
  on the same days, the best variant (M1, binary reversal) is **−0.012R** at k=3
  (95% CI −0.081..+0.054) and **−0.011R** at k=5, with the sign flipping across folds
  (+0.026, −0.079, +0.019).
- **No variant is profitable.** Best pooled net R is −0.123R/trade (M1@5) against
  −0.111R for first@5. The headroom is real (oracle +0.70 to +0.81R) but the models
  capture almost none of it.
- What v2 *does* achieve is removing a regression: the old-label model M0 is
  significantly worse than first-by-time at k=5 (−0.111R, CI excludes zero) and M1 beats
  M0 by +0.099R at k=5 (+0.048R at k=3, n.s.). Switching the target from `good_trade`
  to `cls_reversal` makes the model **neutral instead of destructive**. That is worth
  keeping, but it is not an edge.

Two findings to remember for any future attempt:

- **Ranking by raw P(runner) is actively harmful (M3).** It raises the reversal rate of
  picks from 0.434 to 0.488 and loses −0.138R vs first-by-time at k=3 (CI excludes zero).
  High P(runner) means high volatility / narrow stop, not a clean trade. Subtracting
  P(reversal) (M4) fixes the sign of the ranking but not the P&L.
- **Half of "reversal risk" is stop width.** Spearman(P(reversal), cost-in-R) = **+0.550**,
  Spearman(P(reversal), stop width %) = **−0.545**. A plain cost filter (+0.004R at k=3
  long, +0.045R short) reproduces or beats the model gate on the short side, and a
  wide-stop filter matches it at k=5. The avoidance signal is partly a cost signal.

## Protocol

- Folds from `model/walk_forward.py`: expanding windows, 1-session purge and embargo
  (train ≤ T−2, validate T−1, test T). Test years 2024, 2025, 2026.
- Same 36 `FEATURE_COLS` as the pipeline; no new features, no hyperparameter tuning
  (pipeline's LightGBM: 200 trees, lr 0.05, depth 6, 31 leaves, seed 42).
- Identical eligible events for `first`, `random`, `oracle`, M0–M4: same day universe,
  same minimum count k, same seed. M5 operates on a gated subset; that subset is always
  compared against `M5-first` (clock order on the *same* gated events), so its numbers are
  like-for-like too.
- Profitability is `r_net_10bps` everywhere. `first` = earliest triggers by clock time,
  `random` = seeded uniform k of the day, `oracle` = best k by realised net R.
- No threshold is chosen on test: the M5 gate is each fold's validation q70 of
  P(reversal). The 0.5 threshold used for the confusion matrices is fixed, not tuned.
- Reproducible: two full long-side runs produce byte-identical output.

### Variants

| | Trained on | Ranking score | k |
|---|---|---|---|
| `first` | — | earliest `trigger_time` | 3, 5 |
| `random` | — | seeded uniform | 3, 5 |
| `oracle` | — | realised `r_net_10bps` | 3, 5 |
| **M0** | `good_trade` (old label) | P(good) | 3, 5 |
| **M1** | `cls_reversal` (binary) | 1 − P(reversal) | 3, 5 |
| **M2** | `cls_v2` (3-class) | argmax class, then P(runner) | 3, 5 |
| **M3** | `cls_v2` (3-class) | P(runner) | 3, 5 |
| **M4** | `cls_v2` (3-class) | P(runner) − P(reversal) | 3, 5 |
| **M5** | `cls_v2` + gate | drop P(reversal) > val q70, rank by P(runner) | 3, 5 |
| `M5-first` | — | gate, then earliest `trigger_time` | 3, 5 |

M0 is the comparator the brief implies ("does v2 improve selection?"): the old target
trained in *this same harness*, so the gap between M0 and M1–M4 is the label's
contribution, not a difference in protocol.

## Long side — primary

Pooled test: **5,094 events on 665 sessions, 2024-01-02..2026-12-11**.
Base rates: good 0.316 · reversal 0.435 · runner 0.115.

### Pooled table (net R per picked trade, day-block bootstrap 95% CI)

| selector | k | days | coverage | P(good) | P(runner) | reversal rate of picks | runner capture | net R | 95% CI |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| first | 3 | 550 | 83% | 0.324 | 0.126 | 0.434 | 0.364 | **−0.138** | [−0.210, −0.070] |
| first | 5 | 396 | 60% | 0.334 | 0.123 | 0.427 | 0.472 | **−0.111** | [−0.180, −0.045] |
| random | 3 | 550 | 83% | 0.298 | 0.110 | 0.436 | 0.318 | −0.224 | [−0.291, −0.157] |
| random | 5 | 396 | 60% | 0.324 | 0.118 | 0.441 | 0.451 | −0.157 | [−0.221, −0.095] |
| oracle | 3 | 550 | 83% | 0.635 | 0.238 | 0.296 | 0.687 | +0.806 | [+0.716, +0.897] |
| oracle | 5 | 396 | 60% | 0.593 | 0.223 | 0.301 | 0.855 | +0.697 | [+0.603, +0.781] |
| M0 old good | 3 | 550 | 83% | 0.318 | 0.113 | 0.456 | 0.325 | −0.198 | [−0.271, −0.128] |
| M0 old good | 5 | 396 | 60% | 0.312 | 0.109 | 0.461 | 0.418 | −0.222 | [−0.287, −0.156] |
| M1 binary rev | 3 | 550 | 83% | 0.284 | 0.084 | 0.355 | 0.243 | **−0.150** | [−0.214, −0.086] |
| M1 binary rev | 5 | 396 | 60% | 0.302 | 0.095 | 0.372 | 0.366 | **−0.123** | [−0.185, −0.062] |
| M2 argmax | 3 | 550 | 83% | 0.293 | 0.095 | 0.411 | 0.273 | −0.187 | [−0.255, −0.121] |
| M2 argmax | 5 | 396 | 60% | 0.315 | 0.106 | 0.401 | 0.404 | −0.136 | [−0.199, −0.074] |
| M3 P(runner) | 3 | 550 | 83% | 0.305 | 0.125 | 0.488 | 0.362 | **−0.276** | [−0.346, −0.212] |
| M3 P(runner) | 5 | 396 | 60% | 0.318 | 0.123 | 0.486 | 0.470 | **−0.223** | [−0.288, −0.163] |
| M4 run−rev | 3 | 550 | 83% | 0.293 | 0.093 | 0.380 | 0.269 | −0.157 | [−0.221, −0.096] |
| M4 run−rev | 5 | 396 | 60% | 0.307 | 0.098 | 0.378 | 0.375 | −0.128 | [−0.192, −0.066] |
| M5 gate+P(run) | 3 | 455 | 68% | 0.315 | 0.103 | 0.433 | 0.442 | −0.148 | [−0.224, −0.076] |
| M5 gate+P(run) | 5 | 302 | 45% | 0.330 | 0.101 | 0.405 | 0.573 | −0.107 | [−0.180, −0.038] |
| M5-first gate+clock | 3 | 455 | 68% | 0.330 | 0.106 | 0.388 | 0.455 | −0.053 | [−0.135, +0.023] |
| M5-first gate+clock | 5 | 302 | 45% | 0.343 | 0.103 | 0.380 | 0.584 | −0.038 | [−0.112, +0.033] |

Coverage is days with at least k events divided by the 665 test sessions; a low k=5
coverage just reflects days with fewer than 5 setups. M5 rows cover only days where the
gate leaves k events (note their day counts differ from the ungated rows: the gate also
drops whole days).

### Discrimination (pooled test)

| target | ROC-AUC | PR-AUC | base rate | lift |
|---|---:|---:|---:|---:|
| reversal (M1) | **0.620** | 0.545 | 0.435 | 1.25× |
| runner (M3 p) | 0.556 | 0.138 | 0.115 | 1.20× |
| runner via M4 score | 0.438 | 0.099 | 0.115 | 0.86× |
| weak | — | 0.599 | 0.444 | 1.35× |
| old `good_trade` (M0) | 0.524 | 0.333 | 0.316 | 1.05× |

The label-level story is unambiguous: `cls_reversal` is learnable (AUC 0.62, PR-AUC
0.545 vs 0.435 base), `good_trade` is nearly noise (AUC 0.52, PR-AUC 0.333 vs 0.316).
Runner is weakly learnable, and the M4 difference score is a *worse* runner ranker by
PR-AUC — it trades runner probability for reversal avoidance by construction.

### Fold-level PR-AUC

| fold | test events / sessions | base rev / runner | rev | runner | runner (M4) | old good |
|---|---:|---|---:|---:|---:|---:|
| 2024 (train ≤2022, val 2023) | 1,401 / 223 | 0.432 / 0.132 | 0.555 | 0.175 | 0.130 | 0.391 |
| 2025 (train ≤2023, val 2024) | 1,845 / 225 | 0.434 / 0.101 | 0.536 | 0.118 | 0.083 | 0.308 |
| 2026 (train ≤2024, val 2025) | 1,848 / 217 | 0.439 / 0.117 | 0.552 | 0.138 | 0.096 | 0.316 |

Gate thresholds (val q70 of P(reversal)): 0.632, 0.587, 0.577. Rev PR-AUC is stable
(0.536–0.555) across folds — the reversal label is learnable in every year; the old
label is not (0.308–0.391).

### Fold-level net R (k=3)

| selector | 2024 | 2025 | 2026 |
|---|---:|---:|---:|
| first | −0.086 | −0.139 | −0.189 |
| random | −0.133 | −0.276 | −0.209 |
| oracle | +0.735 | +0.786 | +0.897 |
| M0 old good | −0.073 | −0.310 | −0.206 |
| M1 binary rev | −0.060 | −0.217 | −0.170 |
| M2 argmax | −0.041 | −0.243 | −0.273 |
| M3 P(runner) | −0.168 | −0.366 | −0.293 |
| M4 run−rev | −0.043 | −0.222 | −0.203 |
| M5 gate+P(run) | −0.063 | −0.182 | −0.189 |
| M5-first gate+clock | +0.021 | −0.019 | −0.150 |

### Fold-level net R (k=5)

| selector | 2024 | 2025 | 2026 |
|---|---:|---:|---:|
| first | −0.070 | −0.065 | −0.183 |
| random | −0.121 | −0.283 | −0.208 |
| oracle | +0.668 | +0.793 | +0.633 |
| M0 old good | −0.093 | −0.295 | −0.255 |
| M1 binary rev | −0.073 | −0.123 | −0.159 |
| M2 argmax | −0.009 | −0.142 | −0.225 |
| M3 P(runner) | −0.102 | −0.253 | −0.289 |
| M4 run−rev | −0.032 | −0.168 | −0.164 |
| M5 gate+P(run) | −0.015 | −0.089 | −0.190 |
| M5-first gate+clock | +0.011 | +0.040 | −0.147 |

### Confusion matrices (pooled test)

Three-class, rows actual / cols predicted (rev / weak / runner):

| | rev | weak | runner |
|---|---:|---:|---:|
| **rev** | 1,258 | 947 | 11 |
| **weak** | 793 | 1,492 | 6 |
| **runner** | 344 | 241 | 2 |

The model predicts `runner` for **19 of 5,094** events. With 11.5% runners and a
3-class objective dominated by reversal vs weak, the runner class is effectively never
predicted; the argmax classifier (M2) is really a reversal/weak divider, which is why
its ranking behaves like M1 with worse tie-breaking. This is also why M3 cannot work:
P(runner) is not a ranking score the multiclass loss optimises well.

Binary reversal at p ≥ 0.5 (fixed threshold, not tuned):

| | pred not_rev | pred rev |
|---|---:|---:|
| **actual not_rev** | 1,836 | 1,042 |
| **actual rev** | 1,027 | 1,189 |

Precision 0.533, recall 0.537 — a balanced but weak classifier. Thresholds were not
tuned; ranking metrics above are threshold-free.

## Short side — corroboration

Pooled test: 6,795 events on 581 sessions. Base rates: good 0.335 · reversal 0.424 ·
runner 0.116.

| selector | k | coverage | reversal rate | runner capture | net R | 95% CI |
|---|---:|---:|---:|---:|---:|---|
| first | 3 | 85% | 0.441 | 0.262 | −0.200 | [−0.274, −0.131] |
| first | 5 | 67% | 0.434 | 0.366 | −0.180 | [−0.250, −0.114] |
| random | 3 | 85% | 0.449 | 0.240 | −0.338 | [−0.403, −0.272] |
| oracle | 3 | 85% | 0.286 | 0.465 | +0.791 | [+0.706, +0.871] |
| M0 old good | 3 | 85% | 0.481 | 0.238 | −0.346 | [−0.411, −0.281] |
| M1 binary rev | 3 | 85% | 0.366 | 0.146 | −0.269 | [−0.338, −0.209] |
| M1 binary rev | 5 | 67% | 0.374 | 0.234 | −0.231 | [−0.290, −0.173] |
| M2 argmax | 3 | 85% | 0.444 | 0.226 | −0.277 | [−0.344, −0.217] |
| M3 P(runner) | 3 | 85% | 0.515 | 0.335 | −0.367 | [−0.437, −0.302] |
| M4 run−rev | 3 | 85% | 0.421 | 0.188 | −0.310 | [−0.381, −0.248] |
| M5 gate+P(run) | 3 | 76% | 0.455 | 0.410 | −0.314 | [−0.383, −0.242] |
| M5-first gate+clock | 3 | 76% | 0.399 | 0.316 | −0.178 | [−0.253, −0.107] |
| M5-first gate+clock | 5 | 55% | 0.384 | 0.430 | −0.142 | [−0.212, −0.074] |

PR-AUC: reversal **0.508** (base 0.424) · runner 0.169 (base 0.116) · weak 0.603 ·
old good 0.340 (base 0.335). ROC-AUC for reversal is weaker than long. Three-class
confusion on short also predicts `runner` only 124 times of 6,795; binary confusion
at p ≥ 0.5: precision 0.519, recall 0.446.

Every model is worse than first-by-time on the short side as well; M1 vs first paired
is **−0.117R, −0.037R, −0.054R** across 2024/2025/2026 — all three folds negative, no
sign flips. M1 still beats the old-label M0 by +0.077R at k=3
([+0.013, +0.141]) and +0.050R at k=5 ([−0.002, +0.102]).

## Is any improvement real? (long side, paired tests)

All comparisons below are paired by day on the same events/days; CI is a 4,000-resample
session-block bootstrap.

### Selector minus first-by-time

| selector | k=3 diff | 95% CI | better/worse days | k=5 diff | 95% CI |
|---|---:|---|---|---:|---|
| M0 old good | −0.060 | [−0.129, +0.009] | 35% / 44% | **−0.111** | [−0.170, −0.051] |
| M1 binary rev | −0.012 | [−0.081, +0.054] | 45% / 36% | −0.011 | [−0.072, +0.045] |
| M2 argmax | −0.049 | [−0.115, +0.014] | 43% / 38% | −0.024 | [−0.084, +0.031] |
| M3 P(runner) | **−0.138** | [−0.211, −0.069] | 30% / 49% | **−0.112** | [−0.173, −0.056] |
| M4 run−rev | −0.019 | [−0.086, +0.047] | 44% / 38% | −0.016 | [−0.078, +0.040] |

No model beats first; M3 is significantly worse. M1 and M4 are statistically
indistinguishable from first-by-time.

### Per-fold sign check (M1 minus first, k=3)

| fold | diff | 95% CI |
|---|---:|---|
| 2024 | +0.026 | [−0.084, +0.133] |
| 2025 | −0.079 | [−0.198, +0.036] |
| 2026 | +0.019 | [−0.104, +0.141] |

The only positive folds are tiny and the middle fold is clearly negative. M4 is
+0.043 / −0.083 / −0.014. There is no stable direction — this is the definition of not
repeatable.

### Against random, and v2 against old

| comparison | k=3 | k=5 |
|---|---|---|
| M1 − random | +0.037 [−0.026, +0.099] | +0.030 [−0.023, +0.086] |
| M4 − random | +0.030 [−0.035, +0.093] | +0.025 [−0.032, +0.080] |
| M2 − random | +0.000 [−0.064, +0.067] | +0.017 [−0.038, +0.071] |
| **M1 (v2) − M0 (old)** | +0.048 [−0.018, +0.113] | **+0.099 [+0.043, +0.156]** |

The models beat random only by a margin whose CI includes zero, but beat the old-label
model by a significant margin at k=5 on the long side (+0.099R, CI excludes zero) and a
borderline one on the short side (+0.050R, CI touches zero). The v2 label's measured
benefit is *undoing the damage of the old label*, not beating the clock.

### Gate vs a model-free filter

The M5 gate drops the top 30% of P(reversal) within each fold (threshold from
validation). Does it help, and is it the model or just a cost filter?

| gate (first@3 on kept days) | delta vs first on all, same days | 95% CI | keeps |
|---|---:|---|---:|
| model gate P(rev) | +0.043 | [−0.006, +0.092] | 70% |
| cost gate (val q70) | +0.004 | [−0.035, +0.043] | 70% |
| wide-stop gate (val q30) | +0.003 | [−0.038, +0.042] | 70% |

k=5: model +0.022 [−0.028, +0.071] · cost **+0.035** · wide-stop **+0.033**.
Short k=3: model **−0.009** [−0.054, +0.035] · cost **+0.045 [+0.007, +0.084]** ·
wide-stop **+0.043 [+0.001, +0.082]**.

On the short side the model gate does nothing while a trivial cost filter helps;
on long k=5 a cost filter is as good as the model gate. Only long k=3 shows the model
gate ahead of the cost filter, and that CI still includes zero. The gate's useful
component is largely "don't take narrow-stop trades", which the cost column already
tells you. And once gated, ranking by P(runner) still loses to clock order:
gate+M1 −0.063, gate+M3 −0.094 (CI excludes zero) vs gate+first.

### Rank quality inside a day (why the models look better than they are)

Within-day Spearman(ranking score, realised net R), days with ≥3 events, score
oriented so positive = high scores are better:

| score | mean rho | sd | days negative |
|---|---:|---:|---:|
| M1 1−P(rev) | **+0.261** | 0.427 | 23% |
| M4 P(run)−P(rev) | **+0.206** | 0.452 | 28% |
| M0 P(good_trade) | −0.011 | 0.470 | 51% |
| M3 P(runner) | −0.108 | 0.469 | 69% |
| clock time (structural) | −0.106 | 0.462 | 61% |

Net R by within-fold quintile of the ranking score (q5 = top pick):

| score | q1 | q2 | q3 | q4 | q5 |
|---|---:|---:|---:|---:|---:|
| M1 1−P(rev) | −0.371 | −0.158 | −0.192 | −0.078 | −0.033 |
| M4 P(run)−P(rev) | −0.356 | −0.221 | −0.130 | −0.032 | −0.093 |
| M3 P(runner) | −0.063 | −0.209 | −0.182 | −0.144 | −0.234 |
| M0 P(good) | −0.209 | −0.224 | −0.117 | −0.163 | −0.120 |

M1 sorts monotonically and lifts the top quintile by **+0.34R** over the bottom one:
the ordering skill is genuine. But the top quintile is still **−0.033R** per trade.
Selection ordering is not the binding constraint; the base expectancy of the setup is.

Clock time has a negative Spearman with net R: later triggers are worse, so
first-by-time is not a random baseline — a clock prior exists structurally (less
session left for a 2R run). On top of that, the models' picks trade runner capture for
reversal avoidance and cheaper stops:

| pick (k=3) | reversal rate | runner rate | gross R | cost in R | net R | median stop % |
|---|---:|---:|---:|---:|---:|---:|
| first | 0.434 | 0.126 | +0.066 | 0.204 | −0.138 | 0.58 |
| M0 old good | 0.456 | 0.113 | +0.037 | 0.235 | −0.198 | 0.52 |
| M1 binary rev | 0.355 | 0.084 | +0.028 | **0.178** | −0.150 | **0.65** |
| M3 P(runner) | 0.488 | 0.125 | −0.016 | 0.261 | −0.276 | 0.47 |
| M4 run−rev | 0.380 | 0.093 | +0.035 | 0.192 | −0.157 | 0.61 |
| oracle | 0.296 | 0.238 | +1.002 | 0.196 | +0.806 | 0.60 |

M1 cuts the reversal rate from 43% to 36%, as intended, but runner capture falls from
36% to 24% and gross R from +0.066 to +0.028; what keeps it near first-by-time is that
it selects wider stops, cutting the cost burden from 0.204R to 0.178R. The oracle picks
nearly the same stop width and is profitable because it finds the runners — exactly the
part the models cannot do.

## Why the models lose

1. **The label is learnable, the edges are not.** Reversal AUC 0.62 is a real signal
   but the top-ranked trades are still negative. With a 2R target and reversals
   averaging −0.72R net, avoiding a reversal only pays if you also keep enough runners;
   the classifier trades runner probability away roughly one-for-one.
2. **Reversal risk is entangled with stop width.** Stop width drives both the label
   (tight stops hit MAE ≥ 0.5R early) and the cost in R (10 bps = 0.40R on a 0.25% stop).
   About half of P(reversal) is volatility, so a model "improvement" partly means
   picking wider stops.
3. **The time prior is strong and free.** First-by-time gets the best part of the
   session; the model has to out-predict a structural effect with 36 features and a
   moderate AUC, and it cannot.
4. **P(runner) as a ranking score is the wrong objective.** The three-class model almost
   never predicts runner, and high P(runner) selects volatile tight-stop events whose
   reversal rate is higher (0.488 vs 0.434). The M4 difference score fixes the direction
   but not the P&L.

## Recommendation

1. **Do not integrate any v2 model into selection, and do not change the live screener
   or the event cap.** No variant improves net R over first-by-time; M3 is harmful.
2. **Keep label v2 and use `cls_reversal` as the training target in future work.** It is
   the only label here that is learnable (AUC 0.62 vs 0.52) and switching to it turns
   the old model's significant −0.111R regression at k=5 into a flat −0.011R. The
   label change is a correctness fix; the selection problem is unsolved.
3. **Drop the three-class runner-ranked variants** (M2, M3, M5). The runner class is
   too rare and the 3-class objective does not produce a usable runner score. If a
   future runner model is wanted, it needs its own binary target and enough positives.
4. **Do not chase thresholds.** The 0.5 confusion threshold was fixed and not tuned;
   there is no stable positive region to tune toward. Any gate worth testing must be
   judged against the cost filter (0.004R long, 0.045R short) it mostly reproduces.
5. **The next real test needs either new information or a different label on the
   *gross* path.** The oracle gap (+0.70..+0.81R) is in identifying which setups reach
   2R before 0.5R of heat, and the existing 36 features do not separate that from
   volatility well enough. Since adding features is out of scope here, the honest next
   step is to wait for post-2026-12-11 data and re-check the one signal that survived
   (reversal avoidance vs a cost filter) on a clean period before spending effort on
   more modelling.

## Files and reproduce

| File | |
|---|---|
| `model/experiment_v2.py` | main experiment: folds, models M0–M5, baselines, tables, `--json`, `--short` |
| `model/experiment_v2_checks.py` | paired tests, per-fold sign check, gate-vs-cost-filter, rank diagnostics |
| this report | pooled and fold numbers above |

```bash
python model/experiment_v2.py                 # long, tables
python model/experiment_v2.py --short         # short
python model/experiment_v2.py --json > res.json
python model/experiment_v2_checks.py          # paired / confound diagnostics
python model/experiment_v2_checks.py --short
```

Existing models and artifacts were untouched. Two full long runs were byte-identical.
2024–2026 remains a previously inspected period; re-check on clean forward data before
trusting any positive number here.
