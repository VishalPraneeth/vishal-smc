# Why the model misses setups like SWIGGY 2026-12-11

**Date:** 2026-12-14. Research only. Nothing enabled, no live change.
**Status of this look:** exploratory, on **seen** data (2025-01-01→2026-12-11).
Not a holdout result, not a promotion, not pre-registered in advance. Artifacts:
`data/vishal/research/counterfactual_variants.{csv,log}`, `exit_study.log`,
`exit_study_win.csv`, `diag_swiggy.py`, `diag_swiggy2.py`.

---

## 1. The case, in the data

SWIGGY 2026-12-11. Daily volume 242,180,779 vs a 20-day average of 29,685,692
= **8.16×**. Opening bar 09:15: open 192.40, low **191.50**, high 197.35.
After 09:15 the session low was **193.09** — the opening low was never retested.

The detector's own trace:

| Rule | Value | Pass |
|---|---|---|
| impulse >= max(0.30×ATR 10.86, 0.15%×193.77) = 3.26 | 09:20: 197.35−191.50 = **5.85** | yes |
| impulse complete by 10:15 | 09:20 | yes |
| pullback begins (low < impulse high) | 09:25 low 193.09 | yes |
| depth <= 1.5 ATR, retrace <= 95% | 0.39 ATR / 72.8% | yes |
| confirmation candle | 09:30 bullish, no new low | yes |
| breakout close > pullback high | **09:50 close 199.10** > 197.47 | yes |
| volume > 1.0× 20-bar SMA | **1.10×** | yes |
| risk <= 4% of prev close | 6.01 = 3.10% | yes |
| **breakout time in [10:15, 11:00]** | **09:50** | **NO** |

The code then sets `INVALIDATED` (line 318) and **never re-arms**, so the
user's setup (pullback at the 10:15 candle, breakout at 10:25) is never
evaluated. That second setup would also have passed: entry 206.81, stop 203.19,
risk 1.87%, breakout volume 1.59× SMA20.

What the two trades were worth:

| Trade | Entry | Stop | Risk | Coded exit (2R/1R/12:30) | Hold to 15:25 |
|---|---:|---:|---:|---|---:|
| Model's rejected 09:50 | 199.10 | 193.09 | 3.10% | **+2.00R** (TP) | +2.98R |
| User's 10:25 | 206.81 | 203.19 | 1.87% | **+2.00R** (TP) | +2.81R |

So on this day the loss was **not** the exit and **not** the signal. It was two
mechanical rules: the 10:15 entry start and one attempt per symbol-day.

---

## 2. Coverage fix: 3.7× more trades, same edge

Detector replicated in numpy and verified against `detect_events_v4` on 5,396
symbol-days with **0 mismatches**. Test period 2025-01-01→2026-12-11 (455
sessions, 218 symbols). Costs via `lab.engine.cost_frac`.

| Variant | Events | Sessions | Gross | **Net** | Net CI90 | TP hit | SL hit | med risk% |
|---|---:|---:|---:|---:|---|---:|---:|---:|
| base (shipped) | 3,282 | 455 | +0.005 | **−0.127** | [−0.163,−0.092] | 8.1% | 26.1% | 0.81 |
| entry from 09:20 | 12,099 | 480 | +0.001 | −0.121 | [−0.149,−0.095] | 10.8% | 32.9% | 0.87 |
| re-arm (3 attempts) | 8,011 | 473 | +0.009 | −0.137 | [−0.168,−0.106] | 11.0% | 32.0% | 0.74 |
| both | 16,038 | 480 | +0.000 | −0.131 | [−0.157,−0.106] | 11.3% | 34.1% | 0.82 |

The window and one-shot rules are a **real coverage bug**. Fixing the window
takes 3.7× the setups (26.6 per session market-wide, matching the "2–3 a day"
intuition) and moves gross from +0.005 to +0.001. The setups were not hidden;
taking them does not pay.

Note: "re-arm" only recovers days where the first attempt was *invalidated*.
It does not take a second trade after a completed one, so on SWIGGY 2026-12-11
the widened run takes the 09:50 trade and still does not take the 10:25 one.
Taking both is a different rule (two trades per symbol-day) and doubles
concurrency.

---

## 3. The exit is not the constraint — the edge is

Frozen exits on all 12,099 events. Conservative bar handling (stop checked on
the bar's low before the running high is updated).

| Exit | Gross | **Net** | Net CI90 |
|---|---:|---:|---|
| fixed 2R/1R/12:30 (shipped) | +0.001 | **−0.121** | [−0.149,−0.095] |
| hold to 15:25, 1R stop, no TP | **+0.028** | **−0.095** | [−0.135,−0.054] |
| trail 1R behind high, BE at +1R | +0.013 | −0.109 | [−0.134,−0.084] |
| trail 0.5R behind high, BE at +1R | +0.015 | −0.108 | [−0.120,−0.096] |
| *MFE ceiling (unattainable)* | *+1.293* | *+1.171* | — |

Distribution of the move after entry:

| MFE ≥ | 1R | 1.5R | 2R | 3R | 4R | 5R |
|---|---:|---:|---:|---:|---:|---:|
| share | 46.5% | 30.8% | 20.2% | 9.0% | 4.3% | 2.3% |

mean MFE +1.29R, median +0.90R, p95 +3.79R, max +17.11R.
mean MAE −1.24R, median −0.93R.

Reading:

* Letting it run **does** help: hold beats the shipped exit by **+0.027R gross**
  (−0.095 vs −0.121 net). The 12:30 barrier and the 2R cap are leaving that on
  the table.
* It is still **negative**, with the CI entirely below zero. Even with **zero
  costs**, the best exit is +0.028R.
* The MFE ceiling (+1.29R) shows the move exists, but so does the adverse
  excursion (−1.24R). Capturing the former without being hit by the latter is a
  timing problem — precisely what the classifier failed at (AUC 0.507 on
  net-positive trades). Simple trailing does not solve it: its stops are hit on
  noise, which is why trail 1R captures 0.013R of a 1.29R ceiling.

---

## 4. The cost arithmetic that "small risk, big RR" hides

Round-trip cash cost here is ≈ 0.10% of price, so **cost in R = 0.10% ÷ stop%**.

| Median stop | Cost per trade | Gross needed to break even |
|---:|---:|---:|
| 0.50% | 0.21R | +0.21R |
| 0.87% (actual) | 0.12R | +0.12R |
| 1.55% | 0.06R | +0.06R |
| 3.10% (SWIGGY trade) | 0.03R | +0.03R |

A tight stop multiplies R per unit of move and multiplies cost per R by the same
factor. They cancel. SWIGGY looked fat because its stop was 1.87–3.10%.

By risk quartile (widened sample):

| Quartile | n | Median stop | Gross | Cost | **Net** | TP hit |
|---|---:|---:|---:|---:|---:|---:|
| Q1 tight | 3,025 | 0.50% | −0.005 | 0.208 | **−0.213** | 17.4% |
| Q2 | 3,025 | 0.74% | −0.009 | 0.129 | −0.137 | 12.1% |
| Q3 | 3,024 | 1.03% | −0.004 | 0.094 | −0.097 | 8.4% |
| Q4 wide | 3,025 | 1.55% | +0.023 | 0.060 | **−0.037** | 5.5% |

Wider stops cut cost, but the TP-hit rate collapses. No quartile clears cost.

Net by half-year (widened): 2025H1 −0.097, 2025H2 −0.133, 2026H1 −0.102,
2026H2 −0.147. Negative in all four.

---

## 5. Verdict

1. **The model's detection logic is wrong for this idea.** An *opening-range*
   breakout normally completes 09:30–10:15; requiring the entry after 10:15
   rejects the cleanest instances, and one-attempt-per-day discards every
   second setup. Both are real, fixable bugs.
2. **Fixing them does not create edge.** 12,099 trades, gross +0.001R. The
   coverage bug was hiding the absence of edge, not an edge.
3. **The exit costs 0.027R, not the trade.** Holding to 15:25 is the best of
   four frozen exits at +0.028R gross, still −0.095R net.
4. **The right tail is real but unreachable with these exits**: 20% of trades
   see 2R, 9% see 3R, but mean MAE is −1.24R, so trailing stops eat the tail.
   Separating the two is a prediction problem, and the classifier is at 0.507.

**Not promoted. No live change.** The one untested element of the user's
description is the **daily-volume / opening-low-hold confirmation**, which the
detector does not use at all (only 5m volume vs a 20-bar SMA). That is the only
remaining legitimate hypothesis, and it must be frozen in writing before it is
run, then confirmed on forward data from 2026-12-12 — not on this period.
