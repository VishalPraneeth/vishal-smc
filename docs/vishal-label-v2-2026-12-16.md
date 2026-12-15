# ORH_PB label v2

**Date:** 2026-12-16 · **Scope:** labels only. No model trained, no feature added, no live
behaviour touched. `good_trade` and every pre-existing column are unchanged.

| File | |
|---|---|
| `model/label_v2.py` | label generation (replays the barrier path, writes the new columns) |
| `tests/test_label_v2.py` | 23 tests, all passing |
| `data/vishal/orh_pb_output/events_labeled.csv` | 67 → 76 columns, 7,921 rows |
| `data/vishal/orh_pb_output_short/events_labeled.csv` | 69 → 78 columns, 10,625 rows |

## New columns

| Column | Meaning |
|---|---|
| `cls_reversal` | 1 if stop at bar ≤ 3 **or** MAE ≥ 0.5R inside bars 1–3 |
| `cls_runner` | 1 if target at bar ≤ 12 **and** MAE before target < 0.5R |
| `cls_weak` | 1 if neither |
| `cls_v2` | 0 = reversal, 1 = weak, 2 = runner (reversal takes precedence) |
| `r_net_10bps` | gross realized R − (0.0010 × entry_price) / risk |
| `label_stop_bar` | bar on which the stop was hit (1 = entry bar), empty if never |
| `label_target_bar` | bar on which the target was hit, empty if never |
| `label_mae_3r` | worst adverse excursion, in R, inside the first 3 bars |
| `label_mae_before_target_r` | worst adverse excursion up to the target bar, empty if no target |

**Bar counting.** Bar 1 is the entry bar — the bar whose open is `entry_price` (`entry_idx =
trigger_idx + 1`). "Within 3 bars" is bars 1–3 inclusive; "within 12 bars" is bars 1–12.
`label_*_bar` stores that 1-based number, so the rule is readable directly from the column.

**Precedence.** Reversal is evaluated first, then runner, then weak. A runner requires
`mae_before_target < 0.5R`, which mathematically excludes the reversal condition
(`mae_3 ≤ mae_before_target`), so the two are disjoint by construction — but precedence is
still explicit in code and tested with contradictory inputs.

**Missing data.** If the session bars cannot be rebuilt or the entry bar is past the end of
the session, generation aborts with the offending symbol/date rather than writing a partial
row. In practice 0 of 18,546 events were affected.

## Net R: the cost is not 0.001R

`r_multiple` is `(exit_price − entry − cost_pct·entry) / risk` with `cost_pct = 0.0`, so the
stored R is gross. 10 bps is a fraction of **price**, so its R-equivalent is
`0.0010 · entry / risk`, which varies with stop width:

| | p10 | p25 | median | p75 | p90 |
|---|---:|---:|---:|---:|---:|
| long cost in R | 0.100 | 0.139 | **0.198** | 0.285 | 0.403 |
| short cost in R | 0.119 | 0.167 | 0.239 | 0.349 | 0.490 |

On a 0.25% stop the cost is ~0.40R; subtracting a flat 0.001R would understate it 400×.
`r_net_10bps` therefore uses `entry_price` and `risk` directly (not `risk_pct`, which is
relative to the previous close). Worked example: entry 2,525.60, risk 17.60 → cost 0.1435R;
gross −0.398 → net −0.541, matching the dry-run report.

## Verification

The replay reproduced the stored outcome for **all 7,921 long and all 10,625 short events**:
`hit_tp`, `hit_sl`, `exit_price`, `exit_reason`, `r_multiple`, `max_favorable_r`,
`max_adverse_r`. It also agrees with `orh_pb_pipeline.label_outcome` on the same inputs, so
the barrier walk has not drifted from the pipeline's own definition.

After writing: all 67 (long) / 69 (short) original columns compare equal to a pre-write copy,
row order is unchanged, `good_trade` still sums to 2,536 / 3,596, and the three flags sum to
exactly 1 for every row.

## Class distribution

| Class | n | share | gross R | net R | share that were old "good" |
|---|---:|---:|---:|---:|---:|
| **long** reversal | 3,502 | 44.2% | −0.456 | −0.721 | 16.4% |
| long weak | 3,519 | 44.4% | +0.085 | −0.107 | 30.1% |
| long runner | 900 | 11.4% | +2.000 | +1.727 | 100.0% |
| **short** reversal | 4,538 | 42.7% | −0.432 | −0.754 | 17.3% |
| short weak | 4,836 | 45.5% | +0.112 | −0.116 | 32.3% |
| short runner | 1,251 | 11.8% | +2.000 | +1.634 | 100.0% |

Runner gross R is exactly +2.000 because a runner is by definition a target hit; its net
differs from +2 only by the cost. Reversal mean gross is −0.456, i.e. most reversals are full
stops with a minority of 0.5–1R shakeouts that recovered.

### Old vs new

Long cross-tab (`good_trade` × `cls_v2`):

| | reversal | weak | runner |
|---|---:|---:|---:|
| old **negative** (5,385) | 2,926 (54.3%) | 2,459 (45.7%) | 0 |
| old **positive** (2,536) | **576 (22.7%)** | 1,060 (41.8%) | 900 (35.5%) |

Three things changed:

1. **576 of the 2,536 old positives (22.7%) are now reversals.** They reached +2R or held into
   the close, but only after ≥0.5R of adverse movement inside the first 15 minutes. That is
   the group the old label could not distinguish from a clean runner.
2. **Only 35.5% of old positives are clean runners.** Of the other 1,636: 576 are reversals
   (≥0.5R adverse inside 15 minutes), 264 never reached +2R at all (persistence-only), 34
   reached it within 12 bars but after a ≥0.5R shakeout, and 762 reached it only after bar 12.
3. **The new weak class is not a winning class.** Gross +0.085R, net −0.107R. It is the
   "scratched or ground sideways" bucket, and cost alone turns it negative — which is why the
   old 32% "positive" rate flattered the strategy.

Reversal composition: every one of the 1,257 events stopped inside 3 bars is also
`mae_3 ≥ 0.5R` (a stop is by definition a 1R adverse excursion), so the MAE clause subsumes
the stop clause. `cls_reversal` is therefore exactly `label_mae_3r >= 0.5` at these
thresholds. The stop clause is kept because the definition should stay correct if the MAE
limit were ever moved above 1R.

This is why v2 counts differ slightly from the exploratory numbers in
`vishal-ml-review-2026-12-15.md` (3,557 reversal / 927 runner): that study used 0-based
windows with a 13-bar target cap and a 4-bar stop window. v2 is the canonical definition.

## Thresholds and tuning

`0.5R`, 3 bars and 12 bars are fixed conventions written down before this task, taken from
the MFE/MAE/time distributions in the review (median time-to-MAE is 4 bars, 36% of stops land
in 3 bars, 55% of target hits land in 12 bars). **No threshold was chosen by looking at model
performance**, and no model was run here. They are still informed by full-sample
distributions that include 2025–2026, so they must be treated as frozen before any model is
scored, and changed only inside a validation fold.

## Reproduce

```bash
python model/label_v2.py --dry-run     # recompute + verify + report, writes nothing
python model/label_v2.py               # long, in place
python model/label_v2.py --short       # short, in place
python -m unittest tests.test_label_v2
```

The run is deterministic: same store, same events, same columns, byte-identical output.

**Operational note:** `python model/orh_pb_pipeline.py` rewrites `events_labeled.csv` from
scratch and will drop these columns. After any pipeline retrain, re-run `label_v2.py` for both
sides before evaluating a model.

## Tests (23)

- **Net R:** the cost is a price fraction over risk (0.05R on a 2% stop, 0.40R on a 0.25% stop,
  explicitly not 0.001R); non-positive risk → NaN.
- **Barrier walk:** entry bar is bar 1; stop on the entry bar; same-bar stop+target resolves to
  stop; target bar numbering; fills at the barrier not the pokethrough (exit 2R while MFE shows
  3R); gap-through stop fills at the stop, not the gapped price; time barrier; `cost_pct`
  matches the pipeline; `entry_idx` offset honoured.
- **Classification:** stop-window boundary (3 vs 4), MAE boundary inclusive at exactly 0.5R,
  runner requires a clean MAE (0.49 vs 0.50), target-window boundary (12 vs 13), reversal
  precedence over runner on contradictory input, exactly one class across a 4×4×4×4 grid,
  reversal without a stop, weak when neither.
- **Integration:** an early stop that would have run later is a reversal; a clean 2R inside 12
  bars is a runner; a 20-bar grind to +2R is weak.
