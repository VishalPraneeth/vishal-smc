# First-hour rally continuation — frozen variant and test

**Date:** 2026-12-14. Research only. No live change.
**Look status:** new, exploratory, on **seen** data (2025-01-01→2026-12-11).
The idea came from one day (SWIGGY 2026-12-11); the thresholds were set from
the unconditional first-hour distribution, not from outcomes. Still a
post-hoc hypothesis, not a pre-registered one. Artifacts:
`data/vishal/research/rally_variant.{py,csv,log}` (v2),
`rally_variant_v1_buggy.csv` (superseded, kept for audit), `analyze_rally.py`,
`diag_first_hour.py`, `diag_day.py`.

**Revision (v2, 2026-12-14):** the detector applied the pullback depth/retrace
limits only from the *second* pullback bar, so a single deep bar bypassed them.
Fixed, and an `UnboundLocalError` on 1-bar pullbacks was fixed with it. The fix
removes 56 of 2,318 events (2.4%), all 1-bar pullbacks. Those 56 were better
than average (+0.172 gross R), so the result below is slightly worse than v1
(net −0.109 → −0.114). The verdict does not change. Full revision log:
`docs/vishal-forward-freeze.md`.

---

## 1. Why the shipped logic is ORB and this is not

`detect_events_v4` measures `impulse_high − opening_low ≥ max(0.30 ATR, 0.15%)`
and freezes `impulse_high` at the **09:15 bar high** (197.35 on SWIGGY), updating
it only until the threshold is first crossed (09:20). The "breakout" is then a
close above the 09:25–09:30 micro-swing high (197.47). That is an opening-range
construct: it validates the first small move away from the open, not a rally.

Consequence on SWIGGY 2026-12-11: all nine conditions passed at 09:50, and the
only failure was `breakout_time ∈ [10:15, 11:00]`. The day was marked dead with
no re-arm, so the actual setup (pullback 10:15–10:20, breakout 10:25) was never
evaluated. The first-hour rally high was 205.45 (10:10); the code was still
looking at 197.47.

## 2. Frozen replacement rule (run exactly as written)

First hour = bars with time ≤ 10:15. Rally gates, all required at 10:15:

| Gate | Threshold | SWIGGY |
|---|---|---|
| net return `C(10:15)/O(09:15) − 1` | ≥ **+1.0%** | +6.14% |
| efficiency ratio `|ΔC| / Σ|dC|` | ≥ **0.35** | 0.91 |
| close position in first-hour range | ≥ **0.70** | 0.91 |

Then: `rally_high` = first-hour high (re-based if the rally extends past 10:15);
pullback starts on the first bar with `low < rally_high`; limits **≤ 3 candles**,
depth **≤ 0.5 ATR**, retrace **≤ 38.2%** (applied to the first pullback bar too,
v2); opening low (0.1% tol) never broken; confirmation on a bullish candle that
does not undercut the pullback low; breakout `close > rally_high` on volume
**> 1.2× prior-20 SMA**, time 10:15–11:00; **entry at next bar open**; stop at
the pullback swing low; risk cap 4%; one trade per symbol-day. Exits unchanged
(2R / stop / 12:30), with hold-to-15:25 reported for reference.

Parameters replaced/added in `model/orh_pb_pipeline.py` terms:

| Current | Becomes |
|---|---|
| `impulse_min_atr = 0.30`, `impulse_min_pct = 0.0015` (from opening low) | deleted as a gate; replaced by the three rally gates |
| `impulse_high` frozen at first threshold crossing | re-based to the highest high before the pullback |
| `pullback_max_candles = 8` | 3 |
| `pullback_max_depth_atr = 1.50` | 0.50 |
| `pullback_max_retrace = 0.95` | 0.382 |
| `volume_mult = 1.0` | 1.2 |
| entry at breakout bar close | next bar open |
| `impulse_max_candles`, `pullback_min_candles`, `sl_r` | dead parameters, never read |

## 3. Validation and event count

* Smoke test reproduces the user's trade exactly: entry **206.84** (10:30 open),
  stop **203.19** (10:15 low = pullback swing low), risk **1.88%**, 2-candle
  pullback, 0.21 ATR depth, 16.2% retrace, breakout volume **1.59×**.
* Rally gate passes **13,244 symbol-days = 12.58%** of the sample (~27/day
  market-wide).
* After the pullback + volume + risk filters: **2,262 events**, 420 of 483
  sessions, 218 symbols, **4.68 per session** (5.39 per session that trades).

## 4. Results (2025-01-01→2026-12-11, 483 sessions)

| Exit | Events | Gross | **Net** | Net CI90 | Net win% |
|---|---:|---:|---:|---|---:|
| shipped 2R / stop / 12:30 | 2,262 | **+0.027** | **−0.114** | [−0.161, −0.067] | 40.0 |
| hold to 15:25, same stop | 2,262 | **+0.077** | **−0.065** | [−0.133, +0.004] | 37.3 |

Exit mix: stop 804 (35.5%), time-barrier positive 685 (30.3%), time-barrier
negative 470 (20.8%), TP 303 (13.4%). Cost drag **0.141R** (median risk 0.76%).
Cumulative net over the sample: **−257.6R**.

Comparison on the same exit (hold) and the same period:

| Rule set | Events | Gross | Net |
|---|---:|---:|---:|
| widened ORB (window 09:20, hold) | 12,099 | +0.028 | −0.095 |
| **first-hour rally + hold** | 2,262 | **+0.077** | −0.065 |

So the rally filter nearly **triples gross R per trade** versus the unfiltered
widened sample. It is the first variant in this whole investigation with a
materially positive gross number and a coherent story (strong first-hour trend,
shallow pullback, volume-confirmed continuation).

It still does not clear cost, and it is not stable:

| Half-year | n | Gross (shipped) | Net (shipped) | Net (hold) |
|---|---:|---:|---:|---:|
| 2025 H1 | 666 | +0.030 | −0.098 | −0.023 |
| 2025 H2 | 477 | +0.066 | −0.091 | **+0.008** |
| 2026 H1 | 541 | +0.038 | −0.102 | −0.124 |
| 2026 H2 | 578 | −0.019 | −0.162 | −0.116 |

By risk quartile (net, shipped | hold):

| Quartile | n | Median stop | Gross | Cost | Net | Hold net |
|---|---:|---:|---:|---:|---:|---:|
| Q1 tight | 566 | 0.45% | −0.020 | 0.239 | −0.259 | −0.200 |
| Q2 | 565 | 0.66% | +0.032 | 0.146 | −0.114 | −0.105 |
| Q3 | 565 | 0.89% | +0.037 | 0.109 | −0.072 | +0.016 |
| Q4 wide | 566 | 1.34% | +0.060 | 0.071 | −0.011 | **+0.031** |

The only positive cells need **wide stops** (risk ≥ ~0.9% of price), i.e. days
where the breakout bar ran far from the pullback low. Those are exactly the
"tight risk" days the user's mental model prefers least. And the subset is not
stable: with risk ≥ 1.25%, hold net is **+0.050, −0.176, +0.086, −0.105** by
half-year — alternating signs, n=351.

## 5. What this says

1. **The parameter fix is real and directionally right.** Replacing the ORB
   anchor with a first-hour rally gate + re-based high + shallow pullback +
   next-open entry takes gross from +0.005 to +0.027 (shipped exit) and +0.077
   (hold) on a much smaller, better-selected sample. The user's read of the
   chart was correct; the code was validating the wrong high.
2. **Stop and entry were already what the user thought**, apart from one
   detail: the code's stop is the **minimum low of the pullback leg**, not
   "the 10:15 candle low". They coincide on SWIGGY because 10:15 was the lowest.
   Entry differs by 0.015% (breakout close vs next open).
3. **It still fails the two tests that matter.** Net is negative overall
   (−0.065 best), the CI touches zero only in the best exit, and the sign flips
   by half-year. Per the standing rule (positive in every walk-forward fold with
   an economic reason), this does **not** qualify.
4. **The residual gap is cost, not signal.** The rally rule finds ~0.08R of
   gross edge; costs are 0.14R because the median stop is 0.76%. Any path
   forward has to either widen the stop (fewer, bigger-risk trades) or cut the
   cost per round trip. More filters cannot close a 0.14R gap with 0.08R of
   gross.

## 6. Verdict

**Not promoted. No live change.** The rally-continuation rule is the strongest
translation of the user's idea tested so far and the only one with a positive
gross edge, but it is negative net, unstable across half-years, and the positive
subsets are post-hoc. The honest next step is **forward paper validation from
2026-12-12** with these thresholds frozen — not another variant on this period.
That is now running; see `docs/vishal-forward-freeze.md`.

One deviation to record: the breakout is measured against the **first-hour
high** (205.45), per the frozen spec. The user's wording ("broke high of the
10:15's pullback") points at the **pullback high** (205.17). Both trigger on
SWIGGY. The pullback-high version is a separate variant and has not been run.
