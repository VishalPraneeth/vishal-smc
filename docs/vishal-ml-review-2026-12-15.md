# ORH_PB ML pipeline — review

**Date:** 2026-12-15 · **Scope:** investigation only. No code, config, dataset or model was modified.
**Sources:** `model/orh_pb_pipeline.py` (sha256 `4b603c971a1e467a…`), `data/vishal/orh_pb_output/` (long,
model `57351552c00ea224…`), `data/vishal/orh_pb_output_short/` (short, model `ea2fd20d11ea460e…`),
`model/nfo-5m.zip` (ends 2026-12-11), `data/bars` cache.

Long is the primary dataset; short is corroboration because the distributions match closely.
All figures below were recomputed from the stored events, the training store and the label
reconstruction in this review. Temporary artifacts stayed outside the repo
(`…/Temp/opencode/label_metrics_side*.csv`, `max_events_scan.csv`, `fill_scan_side*.csv`).

---

## 1. Dataset statistics

### Long (`orh_pb_output/events_labeled.csv`)

| | |
|---|---|
| Labeled events | **7,921** |
| Positive `good_trade` | **2,536 (32.0%)** |
| Negative | **5,385 (68.0%)** |
| Unique symbols | **218** |
| Sessions with ≥1 event | **1,119** (of 1,223 trading days in range) |
| Date range | 2022-01-21 → 2026-12-11 |
| Events / active day | mean **7.08**, median 5, p90 14, max 62 |
| Days with ≥3 / ≥5 / ≥10 events | **915 / 647 / 258** |
| Events / symbol | mean 36.3, median 36.5, max 58 |
| Unique symbol-sessions | **7,921** (no duplicate symbol-date rows) |

| Year | n | pos % | symbols | sessions | gross R | net R (10 bps) |
|---|---:|---:|---:|---:|---:|---:|
| 2022 | 1,369 | 33.1 | 203 | 215 | +0.071 | −0.151 |
| 2023 | 1,448 | 32.3 | 209 | 236 | +0.072 | −0.174 |
| 2024 | 1,403 | 33.6 | 213 | 224 | +0.128 | −0.085 |
| 2025 | 1,849 | 31.2 | 218 | 226 | +0.050 | −0.194 |
| 2026 | 1,852 | 30.6 | 218 | 218 | +0.015 | −0.221 |

**Splits (date masks, not GroupKFold):**

| Split | n | pos % | window |
|---|---:|---:|---|
| Train | **4,220** | 33.0 | 2022-01-21 → 2024-12-31 |
| Validation | **0** | — | does not exist |
| Test | **3,701** | 30.9 | 2025-01-01 → 2026-12-11 |

A random 70/30 `train_test_split` exists only as a fallback when a window has <50 train or
<20 test rows. It is never used here.

**Effective sample size.** One event per symbol-session, but sessions share a market factor and
symbols repeat. One-way ICC on net R:

| Grouping | ICC | mean group | design effect | effective n |
|---|---:|---:|---:|---:|
| by date | +0.040 | 7.1 | 1.24 | 6,376 |
| by symbol | +0.005 | 36.3 | 1.19 | 6,666 |

So of 7,921 rows, roughly **6,000–6,400 independent observations**. Same-day picks are not
independent bets; a top-3 list is closer to one bet plus two correlated ones.

### Short (`orh_pb_output_short/events_labeled.csv`)

10,625 events, 3,596 positive (33.8%), 218 symbols, 1,148 sessions, 9.26 events/day;
train 5,892 (33.1%), test 4,733 (34.7%), no validation split. ICC by date 0.089 →
design effect 1.73, effective n ≈ 6,141.

---

## 2. Current label behaviour

`label_outcome` (line 527):

```
good_trade = int(hit_tp or (persistence == 1 and mfe > 1.5))
```

- **Target:** fixed **+2R** (`tp_r = 2.0`).
- **Stop:** −1R at the pullback low (`pb_low`).
- **Horizon:** time barrier **15:15** (`time_barrier`), session end 15:30 as fallback.
- **Persistence:** close at 15:15 is above entry **and** the trade was never stopped. It is a
  secondary positive path, not a separate class: 323 of 2,536 positives (**12.7%**) are
  persistence-only (mean +1.04R, median MFE 1.75R). 87.3% of positives are plain target hits.
- **Entry:** `entry_price = open(trigger_idx + 1)`, i.e. the open of the bar after the trigger
  bar closes. `entry_idx = j+1`, and that bar is already live for stop/target.
- **Collisions:** stop is checked before target inside the same bar, so a bar touching both is
  `STOP_HIT` (conservative).
- **Fills:** exit price is exactly `sl` or `tp`, never the gapped open. `cost_pct = 0.0`, so all
  stored R is **gross**; the 10 bps cost is applied only in the dry-run report.

### Does a positive tolerate an immediate reversal? Yes, frequently.

Long positives (n = 2,536):

| Measure | Count | % of positives | % of all events |
|---|---:|---:|---:|
| MAE ≥ 0.5R within first 3 bars | **576** | **22.7** | 7.3 |
| MAE ≥ 0.75R within first 3 bars | 171 | 6.7 | 2.2 |
| MAE ≥ 0.5R at any point | 883 | 34.8 | 11.1 |
| MAE ≥ 0.9R at any point | 121 | 4.8 | 1.5 |
| First post-entry close below entry | 857 | 33.8 | 10.8 |
| First post-entry close ≤ −0.25R | 297 | 11.7 | 3.7 |

Short is nearly identical (21.8% of positives ≥0.5R within 3 bars, 35.7% at any point).
Base rates: 27.9% of all long events hit target, 56.4% hit stop.

**So the label says "this eventually reached +2R or held into the close", not "this was
tradeable".** Roughly one in four positives would have been a losing or scratch trade for
anyone who does not sit through a half-R drawdown, and 45% of target hits need more than
12 bars (≈1 hour).

### Collisions and gap fills are quantitatively irrelevant

Recomputed every event against the training store, filling stops at `min(sl, open)` and
targets at `max(tp, open)`:

| | Long | Short |
|---|---:|---:|
| Same-bar stop+target (stop wins) | 5 (0.06%) | 6 (0.06%) |
| Stop gapped through | 12 (0.27% of stops) | 12 (0.20%) |
| Target gapped through | 5 (0.23% of targets) | 5 (0.16%) |
| Mean R, stored → realistic fills | +0.0634 → +0.0632 | +0.1018 → +0.1017 |

Total impact ≈ **−1.1R over 7,921 events**. This criticism is valid in principle but not
material at 5m resolution. The real execution caveat is different: **4.6% of events are
stopped inside the entry bar itself** (362 long), where only OHLC is known.

---

## 3. Binary vs three-class vs expected-R regression

Chronological split as configured (train ≤2024-12-31, test 2025+), identical 36 features,
LightGBM `n_estimators=200, lr=0.05, depth=6, leaves=31`, train-median fill.
Long test n = 3,701 (base `good_trade` 0.309, reversal 0.446, clean runner 0.113).
`P@k` = mean over days with ≥k events; net is after 10 bps.

| Model | good PR-AUC | good AUC | reversal PR-AUC | runner PR-AUC | P@3 net | P@5 net |
|---|---:|---:|---:|---:|---:|---:|
| Binary `good_trade` (current) | 0.318 | 0.520 | 0.441 | 0.114 | −0.260 | −0.190 |
| Three-class, rank by P(clean) | 0.314 | 0.519 | **0.552** | **0.130** | −0.338 | −0.270 |
| Three-class, rank by P(clean)−P(rev) | 0.314 | 0.519 | 0.552 | 0.130 | −0.224 | −0.204 |
| Regression on net R | 0.313 | 0.495 | 0.507 | 0.100 | −0.196 | −0.166 |
| *Baseline: first by time* | — | — | — | — | **−0.174** | **−0.128** |
| *Baseline: random k of the day* | — | — | — | — | −0.257 | −0.206 |
| *Oracle (best k by realised R)* | — | — | — | — | +0.835 | +0.708 |

Short agrees: binary good PR-AUC 0.355 / AUC 0.523; three-class reversal PR-AUC 0.527
(base 0.419) and runner 0.176 (base 0.123); regression good AUC 0.469.

**Reading:** PR-AUC of the binary label (0.318) is essentially the base rate (0.309) — the
current model has no ranking skill, and its top-3 does worse than simply taking the first
three setups of the day. The **only** component with measurable signal is the three-class
model's **reversal probability** (PR-AUC 0.552 vs 0.446 base, ROC 0.612; top decile 63.3%
reversals vs 26.7% in the bottom decile). Clean-runner and expected-R predictions are noise.

### Recommended class definitions

| Class | Definition | Long n | % | mean gross R | mean net R |
|---|---|---:|---:|---:|---:|
| 0 — failed / immediate reversal | stop within 3 bars **or** MAE ≥ 0.5R within 3 bars | 3,557 | 44.9 | −0.465 | −0.724 |
| 2 — clean runner | target inside 12 bars **and** MAE before target < 0.5R | 927 | 11.7 | +2.000 | +1.735 |
| 1 — weak continuation | remainder | 3,437 | 43.4 | +0.087 | −0.098 |

Thresholds come from the distributions: median time-to-MAE is 4 bars and 36.1% of stops
happen within 3 bars; 22.7% of positives touch 0.5R in 3 bars (0.25R is too common at 51.7%,
0.75R too rare at 6.7%); 55.1% of target hits land inside 12 bars. Train counts
[1,907 / 1,803 / 510], test [1,650 / 1,634 / 417].

Note the time cap is decisive: without it class 1 becomes 2,888 events at **−0.276R**.
Class 1 is only mildly positive because 549 target hits are pushed out of class 2.

### Three-class as a filter, not a ranker

Dropping the highest P(reversal) names first, then ranking the rest by P(clean):

| Rule (long) | days | P@5 good rate | gross | net |
|---|---:|---:|---:|---:|
| No filter, top 5 | 283 | 0.315 | +0.000 | −0.270 |
| Drop top 50% P(rev), top 5 | 165 | 0.308 | +0.070 | −0.122 |
| Drop top 30% P(rev), top 5 | 69 | 0.330 | +0.174 | +0.003 |
| Drop top 20% P(rev), top 5 | 28 | 0.293 | +0.118 | −0.037 |

This is the only configuration that reaches break-even gross of nothing, and it does so on
69 of 283 days. It is directionally promising and statistically fragile: thresholds were
picked on the same test window that produced the number. Treat it as a hypothesis for the
new validation harness, not as a result.

**Verdict:** keep the binary outcome for continuity, but the modelling target should become
**P(reversal) as a gate** plus a continuation score. Pure expected-R regression is the worst
of the three and should not be pursued.

---

## 4. Proposed features: what already exists

| # | Proposed | Status | Existing equivalent | Comment |
|---|---|---|---|---|
| 1 | Trigger candle upper/lower wick ratios | **absent** | `trigger_body_frac` = (c−o)/(h−l) only | Body fraction is a linear proxy, not separate wicks. Add `upper_wick_frac`, `lower_wick_frac`, and wick/ATR. Cheap, non-redundant. |
| 2 | Flag tightness `(pb_high−pb_low)/ATR` | **absent** | `pullback_depth_atr` = (pole_high − pb_low)/ATR; `hold_margin_atr`; `pullback_retrace_frac` | Current depth measures drawdown from the pole high, not the flag's own range. Note `pb_high` is only the last 3 flag bars (`trigger_lookback=3`), so the new feature would be a 3-bar range/ATR. Will correlate with `hold_margin_atr`. |
| 3 | Volume decay slope in the pullback | **absent** | `pullback_vol_x` = mean(flag vol)/VMA20 at flag start | A mean cannot express decay. Add OLS slope of flag volume vs bar index, normalised by VMA20. |
| 4 | Pole slope consistency | **partial proxy** | `pole_efficiency` = net move / path length of pole closes | Efficiency is a decent proxy but conflates path length with direction consistency. Could add R² of close vs bar, or share of up-closes. Low priority. |
| 5 | Trigger volume vs time-of-day volume | **partial** | `trigger_vol_x` = bar vol / VMA20 (last 20 bars); `rvol_tod` = cumulative session vol vs 20-session same-time average | Neither is "this bar vs expected volume at this time of day". The correct version is a new feature; the two existing ones are not substitutes. |
| 6 | Direction-aware VWAP distance in ATR | **partial** | `dist_from_vwap_pct` = (trigger_close − vwap)/vwap × 100 | Direction is retained, but it is percent, not ATR-normalised. `vwap_tol_atr` is a gate, not a feature. Add `dist_from_vwap_atr`. Mirrors automatically for shorts. |

### `hist_*` features

Coverage is fine (2.8% with zero history, 72.5% with ≥10 prior events, median 18), so
availability is not the problem. Redundancy is:

- `hist_follow_through_rate` and `hist_fakeout_rate` are exact complements (corr −1.0).
- `hist_avg_r` correlates 0.921 with follow-through.
- `hist_momentum_days` is the only independent dimension (it is a coverage/experience count).

Model importance agrees that this block is not carrying weight: the four features together
take **7.3%** of long importance and **8.0%** of short, against 10.8% expected if importance
were uniform across 36 features. They rank 16/27/29/35 and 20/21/31/35.

**Recommendation:** keep **one** history-quality feature (follow-through, the most
interpretable) plus a coverage indicator (`hist_momentum_days` or a binary "has ≥5 events"),
and drop the other two. Do not remove them before the new validation harness exists, because
removal needs an ablation, not an argument.

---

## 5. Training sample adequacy and `max_events_per_day`

36 features, 4,220 train rows, 1,393 train positives → ~117 rows/feature and ~39
positives/feature. That is sufficient for a depth-6 LightGBM; the binding limit is not row
count but signal (and, for three-class, 510 clean runners = 14/feature).

Read-only rescan of the full store with the cap raised (live logic untouched):

| Cap | Events | Positive | Pos % | Symbols | Sessions | Symbol-days |
|---|---:|---:|---:|---:|---:|---:|
| 1 (current) | 7,921 | 2,536 | 32.0 | 218 | 1,119 | 7,921 |
| 2 | 9,587 | 3,091 | 32.2 | 218 | 1,119 | 7,921 |
| 3 | 9,935 | 3,209 | 32.3 | 218 | 1,119 | 7,921 |
| 4 | 9,990 | 3,228 | 32.3 | 218 | 1,119 | 7,921 |
| 5 | 9,998 | 3,233 | 32.3 | 218 | 1,119 | 7,921 |

Cap 3 adds **2,014 events (+25.4%) and 673 positives** but **zero new symbol-days, symbols or
sessions** — every added row is a second/third setup in a session already represented.
2,559 same-symbol-day pairs exist under cap 5; their `good_trade` agreement is **62.2%** and
R correlation **0.35**. Mean R by within-day rank: rank 1 +0.063, rank 2 +0.117, rank 3 +0.131
(ranks 4–5 are 55 and 8 events).

**Verdict:** raising the cap inflates the row count with correlated duplicates and a mild
rank-2/3 outcome difference. It does not add independent information. Use cap 3 **only** as a
training-side robustness check; live selection stays at 1.

---

## 6. Validation

**Current state:** one chronological date mask, no validation split, no purge, no embargo,
no symbol holdout. Direct future→past label leakage does **not** occur (the split is by date
and labels are intraday). The real risks are:

1. **Repeated peeking.** 2025-01→2026-12 has been used for every model, threshold and
   diagnostic so far. It is no longer a test set in any meaningful sense.
2. **Threshold selection on the eval window.** The 3-bar/0.5R/12-bar class definitions in this
   report were chosen by looking at all 7,921 events, including test.
3. **No symbol holdout**, so "works on the 218 names we happen to have" is untested.
4. **Day-level correlation** (design effect 1.24 long, 1.73 short) makes P@3/5 look more
   precise than it is.

**Recommended strategy:**

- **Expanding walk-forward, grouped by date:** for each fold year Y, train ≤ Y−1, validate Y,
  test Y+1. Never shuffle dates across the boundary.
- **Purge 1 trading day + embargo 1 trading day** at each boundary. Labels are intraday
  (entry → 15:15), so one day is sufficient; `hist_*` on day 1 of a fold reads only labels
  from before the fold, which is legitimate.
- **Do not** apply global `GroupKFold` by symbol or date: it trains on 2025–2026 to predict
  2022 and manufactures future-to-past leakage. Symbol grouping is only valid inside a
  forward-in-time fold.
- **Unseen-symbol holdout:** reserve ~40 symbols (stratified by liquidity/price) and never
  train on them; report the same metrics.
- **Frozen final holdout:** 2026-06-01 → 2026-12-11, untouched until a model is frozen. Current
  artifacts cannot claim it, but future work can.
- **Session-block bootstrap** (resample dates, not rows) for all confidence intervals.

**Primary metrics**, in priority order:

1. **P(reversal) PR-AUC** — the only component with demonstrated signal today.
2. **Net R after 10 bps for top-3/top-5 per day**, day-weighted, reported against
   first-by-time and random baselines. This is the actual objective.
3. **P@3 / P@5** and **coverage** (how many days still have ≥3 candidates after filtering).
4. **Runner capture:** share of class-2 events in the selected set, and recall@5.
5. **`good_trade` PR-AUC** and **Brier/calibration** for continuity and threshold setting.

---

## 7. Live inference readiness

**Detection and feature extraction can run without label generation.** `detect_events` reads
bars up to the trigger bar and `extract_features` reads the trigger-bar close plus prior-day
state. `label_outcome` is needed only to build `hist_*`, and live you already have the
previous days' resolved outcomes, which is exactly what `dry_run_today.py` replays.

Two real gaps:

1. **Entry price is the next bar's open.** At live trigger time you know the trigger-bar
   close, not the next open. In continuous 5m data they differ by cents (MPHASIS 2525.00 →
   2525.60; RADICO 4496.80 → 4496.60), but `risk`, `sl` and R are all defined off that price.
   Either enter at the trigger close and accept a small feature/label mismatch, or enter at
   the next open with an explicit slippage tolerance and recompute `risk` for sizing.
   This must be a documented rule, not an implicit one.
2. **Cache vs training store.** Live runs on `data/bars`; training used `nfo-5m.zip` (ends
   2026-12-11). First-bar volume/OHLC and 1d vintage differ, which changes `atr`, `vma20` and
   therefore the event set. A one-off parity diff (replay N days from both sources and compare
   rows and features) is required before trusting live probabilities.

**A separate `features_only.py` is not necessary.** The pipeline already separates detect →
label → features, so the cleanest step is a thin importable wrapper (e.g.
`score_session(data, dt, hist, model)`) in `model/`, used by both the backfill and the live
screener, plus a parity test that replays a past date from `data/bars` and diffs it against
`events_labeled.csv`. Duplicating the feature code in a second module is the main way parity
silently breaks.

**Intended flow** — screener → 20–50 candidates → features → model → P(reversal)/P(runner) →
rank → top 3–5 — is compatible with the existing code. One caution: on a typical day only
647 of 1,119 sessions produce ≥5 setups, so a "top 5 every day" rule is often not available;
the ranker must handle 0–3 candidate days explicitly.

---

## 8. Answers

1. **Event count and class distribution?** 7,921 long events, 2,536 positive (32.0%) / 5,385
   negative (68.0%); 218 symbols, 1,119 sessions; train 4,220 / validation 0 / test 3,701.
   Short: 10,625 events, 33.8% positive.
2. **Is the dataset sufficient?** For row count, yes (≈6,000 effective observations, 117
   rows/feature). For the current modelling question, no: the features do not separate the
   outcomes (`good_trade` PR-AUC 0.318 vs base 0.309), and there is no clean holdout left.
3. **Does the label identify immediate reversals?** No. 22.7% of positives reverse ≥0.5R
   within 3 bars and 34.8% at some point; 33.8% close their first bar below entry. It labels
   eventual 2R reachability, not tradeability.
4. **Three-class or binary or regression?** Three-class, but as a **reversal gate first**
   (PR-AUC 0.552 vs 0.446 base), not as a ranker. Ranking by P(clean) is worse than binary for
   net R. Expected-R regression is the weakest (AUC 0.495) and should be dropped.
5. **Which proposed features already exist?** None fully. Partial: wick info (body fraction
   only), flag tightness (drawdown depth, not flag range), pole consistency (`pole_efficiency`
   proxy), trigger volume vs TOD (`trigger_vol_x` / `rvol_tod`, neither is the proposed ratio),
   VWAP distance (percent, not ATR). Volume decay slope is entirely absent.
6. **Retain `hist_*`?** Keep one quality feature plus a coverage indicator. Three of the four
   are algebraically redundant, and the whole block takes 7.3% of importance versus 10.8%
   under a null. Decide by ablation, not by argument.
7. **Increase `max_events_per_day` for training?** No as a default. Cap 3 adds 25% more rows
   and zero new symbol-days, with 62.2% same-day label agreement. Use cap 3 only as a
   sensitivity check; live stays at 1.
8. **Validation changes?** Expanding walk-forward by date with 1-day purge and 1-day embargo,
   session-block bootstrap, a 40-symbol unseen holdout, and an untouched 2026-06→2026-12
   holdout. Global GroupKFold by symbol/date is not acceptable.
9. **Main risks?** No demonstrated selection power (top-3 is worse than first-by-time); label
   conflates eventual and tradeable; one parameter (12-bar cap) flips the weak class from
   positive to negative; the test window is contaminated by repeated analysis; same-day
   correlation; thin stops make 10 bps cost 0.4R+ per trade; entry price is not reproducible
   live; cache and training store are not reconciled.
10. **Implementation sequence?** Below.

---

## Missing information (not estimated)

- **Live fill quality and slippage.** No tick data; 5m OHLC only. Same-bar path is unknown
  (only 0.06% of events are collision cases, so the effect is small, but the entry-bar stop
  rate of 4.6% is a floor, not a measurement).
- **Cache vs zip parity.** Not measured yet.
- **Contamination severity.** How many times 2025–2026 has been inspected is not recorded, so
  the true out-of-sample error is unknown.
- **Costs and liquidity per symbol.** A flat 10 bps is assumed; impact on thin names is not
  modelled, and it dominates returns on 0.2% risk trades.
- **Survivorship.** Whether delisted symbols were excluded from the 218-name universe cannot
  be established from the store.
- **Any clean forward sample.** Only post-2026-12-11 data is untouched, and the frozen
  rally-v1 journal has 0 signals so far.

---

## Recommended sequence

1. **Freeze and split.** Record artifact hashes; carve the untouched 2026-06→2026-12 holdout
   and a 40-symbol unseen set. No decisions from either until a model is frozen.
2. **Label schema v2, side by side.** Keep `good_trade`; add `cls0/1/2` and `r_multiple`
   variants in the same events file (never overwrite the existing column). Add bootstrap CIs.
3. **Build the harness before the model.** Walk-forward + purge/embargo + session bootstrap +
   first-by-time/random/oracle baselines + the five metric families. Without this, every number
   in §3 stays unverifiable.
4. **Re-baseline.** Current binary model in the harness, then three-class, then the gate
   architecture (P(rev) threshold → rank by continuation). Pick the threshold on validation
   folds only.
5. **Feature batch.** Add the five genuinely missing features in one commit; run an ablation
   including dropping the redundant `hist_*`. Keep only what survives out-of-fold.
6. **Cap sensitivity.** Train-side cap 3 as a robustness check. Live logic unchanged.
7. **Inference wrapper + parity test.** One `score_session` path shared by backfill and live;
   replay N cached days and diff against `events_labeled.csv`; document the entry-price rule.
8. **Then, and only then,** consider touching live selection or the forward journal.

Nothing in this list has been implemented. The pipeline, configs, datasets and model artifacts
are exactly as they were at the start of this review.
