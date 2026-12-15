# Hindsight — liberalised ORH_PB pipeline (`model/orh_pb_pipeline.py`)

**Date:** 2026-12-14. **Status:** research only; nothing enabled, no live change.
**Scope warning:** this run **trains on 2022-01→2024-12**, which is the period we
had set aside as the permanent holdout. After this run, 2022–2024 is no longer a
clean holdout for this feature set or model family. The test period
(2025-01→2026-12) is seen data. That was the user’s explicit request; it is
recorded here so no future result can be called a holdout by mistake.

---

## 1. What was changed to make it run

| Change | Why |
|---|---|
| `DATA_ZIP` → `model/nfo-5m.zip` (resolved from `__file__`) | user moved the zip; works from any cwd |
| `load_zip_data` merges `nfo-5m/` and `nfo-5m-holdout/` per symbol | the zip holds two roots; keying by symbol alone made the second overwrite the first |
| `prepare_session` indexes each symbol’s sessions once | 91k-row scan per symbol-day made the run take hours |
| `impulse_min_pct` 0.15 → **0.0015** | **unit bug**: the code multiplied by `prev_close` directly, so 0.15 meant 15% of price, not 0.15%. With 0.15 the detector fired **0 times in 218 symbols × 1,223 sessions**. |

Nothing else in the rules was touched: impulse 0.30 (daily) ATR, opening
tolerance 0.1%, pullback retrace ≤ 0.95, depth ≤ 1.5 ATR, ≤ 8 candles, volume
> 1.0× 20-bar SMA, entry 10:15–11:00, TP 2R / SL 1R / 12:30 time barrier.

Run command (from `data/vishal`, so output lands there):

```bash
PYTHONIOENCODING=utf-8 python -u model/orh_pb_pipeline.py
```

`PYTHONIOENCODING` is needed because the script prints emoji and the Windows
console encoding is cp1252; without it the run crashes at the first “✅”.

---

## 2. What the liberalised rules produced

| | Train (2022-01→2024-12) | Test (2025-01→2026-12) |
|---|---:|---:|
| events | 4,413 | 3,282 |
| sessions | 693 | 455 |
| symbols | 214 | 218 |
| events / session | 6.4 | 7.2 |
| `good_trade` rate | 14.4% | 13.4% |
| gross mean R | −0.016 | **+0.005** |
| gross win rate | 42.1% | 44.7% |
| **net mean R** | **−0.142** | **−0.127** |
| net 90% CI (day-clustered) | [−0.180, −0.117] | [−0.202, −0.119] |
| net win rate | 38.3% | 39.5% |
| net sum R | −627.4 | −416.2 |

Exit mix (test): time-barrier positive 1,201, time-barrier negative 960, stop 856,
target 265. In other words **66% of trades never touch either barrier** and are
closed at 12:30; the 2R/1R labels describe a minority of outcomes.

**Cost is the whole story again.** Risk is tighter than the live system
(median 0.80% of price), so round-trip cost is **0.132R per trade** on the test
set versus 0.085R live. Gross is ~0 and net is −0.13R.

Net R by risk quartile (all events):

| risk-% quartile | range | n | gross | cost R | net | net win % |
|---|---|---:|---:|---:|---:|---:|
| Q1 tightest | 0.16 – 0.59 | 1,924 | −0.026 | 0.222 | **−0.248** | 35.8 |
| Q2 | 0.59 – 0.84 | 1,924 | −0.014 | 0.135 | −0.149 | 38.6 |
| Q3 | 0.84 – 1.19 | 1,923 | +0.003 | 0.097 | −0.094 | 39.5 |
| Q4 widest | 1.19 – 3.99 | 1,924 | +0.008 | 0.060 | **−0.051** | 41.3 |

Same monotone cost gradient as the live study (0.222R → 0.060R). Liberalisation
did not change it; it added trades at the tight end, where costs are worst.

---

## 3. The model

* Split: time-based, train 4,413 / test 3,282 (no shuffle).
* LightGBM classifier, 200 trees, depth 6, `scale_pos_weight` on.
* **AUC 0.567** on the custom `good_trade` label — the pipeline calls this
  “predictive power”.
* **AUC 0.507 on `net_r > 0`** and **0.502 on `r_multiple > 0`.**
* Spearman(proba, gross R) = **−0.002**; Spearman(proba, net R) = **−0.019**.

So the classifier ranks *the label it was trained on* slightly better than chance,
but it has **no ability to rank profitable trades**. The label is the reason:
`good_trade` = TP hit, or positive at 12:30 with MFE > 1.5R. A trade can tag that
label and still close at +0.1R, or give the move back and close red. The model
learns “did this move 1.5R at some point”, not “is this worth taking”.

Ranking checks (test, deciles of predicted probability):

| decile | proba | gross R | net R | good % |
|---|---:|---:|---:|---:|
| 1 | 0.059 | −0.051 | −0.166 | 9.1 |
| 5 | 0.344 | −0.011 | −0.138 | 14.9 |
| 8 | 0.542 | +0.073 | **−0.071** | 18.9 |
| 9 | 0.668 | +0.012 | −0.148 | 16.4 |

Non-monotone. Picking the top-k per day makes it **worse**, not better:

| selection | n | gross R | net R | 90% CI |
|---|---:|---:|---:|---|
| all test events | 3,282 | +0.005 | −0.127 | [−0.202, −0.119] |
| top 1 / day | 455 | −0.035 | **−0.179** | [−0.252, −0.104] |
| top 2 / day | 871 | −0.011 | −0.154 | [−0.215, −0.103] |
| top 3 / day | 1,257 | −0.022 | −0.162 | [−0.218, −0.119] |
| top 5 / day | 1,907 | −0.022 | −0.158 | [−0.209, −0.121] |
| proba ≥ top 20% | 657 | +0.042 | −0.109 | — |

By year: 2025 AUC 0.557, net −0.116; 2026 AUC 0.578, net −0.139. The label AUC is
stable; the money is not there in either year.

Top features: `dist_to_swing_high_5d_pct`, `range_expansion_atr`, `volume_trend`,
`dist_from_vwap_pct`, `gap_pct`, `hist_avg_r`, `nifty_move_from_open`,
`opening_low_max_wick`, `or_position`, `up_down_vol_ratio`.

---

## 4. Hindsight — what is wrong with this pipeline as a test of the idea

1. **The unit bug hid everything.** With `impulse_min_pct = 0.15` the detector
   required a 15% move before 10:15 and produced literally zero events. Any
   earlier “the model has no edge” conclusion from this file would have been an
   artefact of the typo.
2. **“Liberalised” is not liberal in price terms.** The impulse uses **daily**
   ATR (`0.30 × daily ATR` ≈ 0.6% of price); the live rule uses **5m** ATR
   (`0.80 × 5m ATR` ≈ 0.25%). On price, the model is ~2.4× *stricter* than live.
   The same applies to pullback depth (1.5 × daily ATR ≈ 3%).
3. **No ranking and no capital constraint.** 7,695 trades over 1,148 sessions
   (6.7/day), every symbol taken. The live system caps at top-20 per side at the
   breakout close. These are not comparable portfolios; the pipeline’s number is
   an upper bound on trade count and has no concurrency or sizing model.
4. **The “features known at 10:15” claim is false.** `decision_time =
   min(entry_time, 10:15)` is always 10:15, but impulse, retrace, pullback count,
   pullback depth and breakout volume are only known when the breakout bar
   closes — up to 11:00. It is an entry-time classifier, not a 10:15 picker, so it
   cannot be wired into the 10:15 journal.
5. **Label ≠ P&L.** `good_trade` includes “MFE > 1.5R at any point”, which is why
   AUC 0.567 coexists with AUC 0.507 on net-positive. A model trained on this
   label will always look better than it trades.
6. **No costs in the pipeline.** Its R stats are gross. Net of cash-equity MIS
   costs they fall from +0.005 to −0.127 (test). Any “positive” reading of the
   pipeline output is pre-cost.
7. **Minor leakage.** `fillna(X.median())` is fitted on train+test; `hist_*`
   features are target-encoded running means of the same label and land in the
   top-10 importance. Neither changes the sign, but both flatter the AUC.
8. **Single split, no folds.** One 2025/2026 test block; no walk-forward. Given
   AUC 0.557/0.578 by year it is stable on the label, but the economic result is
   negative in both years anyway.
9. **Training consumed the holdout.** 2022–2024 is no longer a clean holdout for
   this family. Future tests need a new pre-registered split.

---

## 5. Verdict

* The liberalised rule set is **gross-flat and net-negative**: test gross
  **+0.005R**, net **−0.127R** (CI [−0.202, −0.119]), negative in both years and
  in every risk quartile. It is *worse* than the live rule set on net
  (−0.077R on seen), because tighter stops raise cost per trade from 0.085R to
  0.132R.
* The model does **not** add value: AUC 0.507 on net-positive trades, negative
  rank correlation with P&L, and top-k/day selection underperforms taking
  everything.
* The earlier steps’ conclusion stands: the problem is the setup’s gross edge
  (~0) versus costs (~0.1R), not the strictness of the filters, the exit, or the
  ranking model. Loosening the filters increases the number of trades, not the
  edge.

**Not promoted. No live change. No holdout claim.** The one legitimate follow-up
the data still supports is a pre-registered, cost-aware rule (minimum risk-%
rather than ATR) — and it would have to be tested on a **new** out-of-sample
period, because 2022–2024 has now been used for training.
