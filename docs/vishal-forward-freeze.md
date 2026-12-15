# Forward freeze — first-hour rally continuation (rally-v1)

**Frozen:** 2026-12-14, before any signal was recorded.
**Purpose:** settle, on data the research never touched, whether the first-hour
rally rule has positive net expectancy. This document is the contract. Changing
any number below starts a new version and resets the sample.

---

## 1. Why this rule and not the live one

The live detector (`vishal/`) validates an **opening-range** construct: it
measures an impulse from the opening low and freezes `impulse_high` at the
09:15 bar, updating it only until the impulse threshold is first crossed. On
SWIGGY 2026-12-11 that made it check a close above **197.47** while the
first-hour rally high was **205.45**, so it fired at 09:50 on a micro-swing and
then marked the day dead. The setup the user actually trades — rally in hour
one, small pullback, breakout of the pullback high, stop under the pullback
low, entry next open — was never evaluated.

This rule replaces the ORB anchor with a first-hour rally gate and a re-based
high. It is **research/paper only**; the live service is untouched.

## 2. The frozen rule (rally-v1)

First hour = 5-minute bars with time ≤ **10:15**.

| Gate | Threshold |
|---|---|
| net return `C(10:15)/O(09:15) − 1` | ≥ **+1.0%** |
| efficiency ratio `|ΔC| / Σ|bar-to-bar ΔC|` | ≥ **0.35** |
| close position `(C − minL)/(maxH − minL)` over the first hour | ≥ **0.70** |

Then, in order:

1. `rally_high` = highest high before the pullback; it is **re-based** while the
   rally keeps making new highs after 10:15.
2. Pullback starts on the first bar after the high whose low < `rally_high`.
   Limits: **≤ 3 candles**, depth **≤ 0.50 × daily ATR**, retrace
   **≤ 0.382** of `(rally_high − first-hour low)`. Applied to the **first
   pullback bar as well** (see revision log).
3. Opening low (0.1% tolerance) must never be undercut.
4. Confirmation: a bullish candle whose low ≥ `pullback_low × 0.998`.
5. Breakout: `close > rally_high` **and** `close > open`, volume >
   **1.2×** the prior-20-bar SMA, breakout bar between **10:15 and 11:00**.
6. Entry: **next bar open**. Stop: **pullback swing low** (minimum low of the
   pullback leg, not literally "the 10:15 candle").
7. Risk cap: stop distance ≤ **4%** of previous close. One trade per
   symbol-day.

Exits are recorded **both** ways, on the same entry and stop:

* **Shipped:** +2.0R target, stop at the pullback low, time barrier 12:30.
* **Hold:** exit at 15:25 or the stop, whichever comes first.

## 3. Data and mechanics

* Source: `data/bars/{5m,1d}/*.pkl`, the daily-refreshed Yahoo cache written by
  `lab.bars.fetch_all`. **Not** the frozen research store in
  `data/vishal/nfo-5m`, so the forward sample is independent of the backtest
  file.
* **ATR is lagged one session** (`atr_prev`). The research backtest used the
  same-day daily ATR, which is not knowable at 10:15. This is a deliberate
  look-ahead fix; it makes the forward rule slightly *different* from the
  backtest and is disclosed in §6.
* Volume SMA excludes zero-volume bars (Yahoo reports 0 for the 09:15 bar).
* **First-bar repair.** Yahoo's 5m endpoint truncates the 09:15 bar: its open is
  systematically below the official open (median −0.07%, up to −0.8%) and its
  volume is 0. The daily open is the true session open, is known at 09:15, and
  matched the complete 09:15 bar exactly on **180/180** sampled symbol-days. The
  harness therefore folds the daily open into the first bar
  (`open/high/low = min/max` covering it). On complete data this is a no-op,
  which is why the research backtest is unaffected. The intra-bar extreme
  between the auction and the first 5m print cannot be recovered; that residual
  bias is small and disclosed in §10.
* 5m pickles may be stored in descending order; the harness sorts by
  `(date, time)` before use.
* Universe: every `*.pkl` in `data/bars/5m` except `NIFTY` (~220 names).

## 4. Journal

Everything is written under `data/vishal/forward/`; the live
`data/vishal/state.json` and `trades.json` are never opened.

| File | Contents |
|---|---|
| `freeze.json` | frozen config, config hash, detector SHA-256, revision history |
| `signals.jsonl` | one line per setup: breakout/entry time, entry, stop, risk%, rally metrics, volume |
| `outcomes.jsonl` | one line per resolved signal: exit reason/price, gross R, cost R, net R, hold R, MFE, MAE |

## 5. Daily procedure

Bar cache refresh runs after the close via `lab.bars.fetch_all`
(`data/bars` was last written 2026-12-14 16:46). Then, after **15:30 IST**, from
the repo root:

```bat
.venv\Scripts\python.exe -m vishal.rally_forward run --date 2026-12-15
.venv\Scripts\python.exe -m vishal.rally_forward report
```

`run` = `scan` (detect and append new signals) + `resolve` (fill outcomes for
the day's signals) + `report`. On a non-trading date it prints zeros and exits
cleanly. `scan` is idempotent: a `(date, symbol)` already in `signals.jsonl` is
never appended twice. `resolve` refuses to close a signal on an incomplete
session (last bar before 15:25), so an intraday run cannot write a fake
`SESSION_END` outcome.

Replay without writing:

```bat
.venv\Scripts\python.exe -m vishal.rally_forward verify --date 2026-12-11
```

## 6. Pre-registered evaluation

Decide **only** when the journal has **≥ 100 resolved signals or 8 weeks**,
whichever comes later. No interim peeking that changes the rule.

**Primary metric:** mean `net_r` (shipped exit), using a **day-clustered**
bootstrap 90% CI (resample trading days, not trades — signals on the same day
share market beta).

Promotion requires **all three**:

1. mean `net_r` > 0 with the **90% CI lower bound > 0**;
2. mean `hold_net_r` > 0 (the edge must not depend on the 12:30 barrier);
3. positive mean `net_r` in **every calendar month** with ≥ 10 signals.

Anything else = **not promoted**, no live change, no re-tuning on the same
data. If it fails, the honest conclusion is that the rule has no net edge and
the next step is the cost side (§8 of the rally report), not another filter.

## 7. Day one — 2026-12-14

Recorded: **0 signals, 0 outcomes.** This is rule strictness, not missing data:
all 220 symbols had a full 75-bar session (09:15–15:25) and a daily row.
**20 symbol-days passed the rally gate** (BSE fell just below +1.0% once the
first bar was repaired) and every one failed a later filter:

| Failure | n | Examples |
|---|---:|---|
| No breakout — high never reclaimed | 6 | PERSISTENT (ER 0.73, close-pos 1.00, peaked at 10:15), COFORGE, HDFCLIFE, FORCEMOT |
| Opening low undercut after confirmation | 4 | SONACOMS, DELHIVERY, HCLTECH, DRREDDY |
| Breakout outside 10:15–11:00 | 3 | GODREJPROP 11:25, HINDALCO 11:20, HDFCAMC 15:25 |
| Breakout volume < 1.2× | 3 | LODHA 0.77×, MFSL 0.63×, LAURUSLABS 0.76× |
| Pullback retrace > 0.382 | 2 | MAXHEALTH 0.433, MPHASIS 0.483 |
| Pullback > 3 candles | 1 | ANGELONE (4) |
| Pullback depth > 0.5 ATR | 1 | CAMS 0.59 ATR |

The `NO_BREAKOUT` group is the important one: in those names the day's high was
set at or before 10:15 and never closed above again — a rally that faded, which
is exactly what the rule is designed to skip. Zero signals on a day like this is
the rule working, not failing.

## 8. Validation

* `verify --date 2026-12-11` reproduces both research events exactly:
  SWIGGY (10:25→10:30, entry 206.81, stop 203.19, 1.87%, 1.64×) and TMPV
  (11:00→11:05, entry 266.00, stop 261.70, 1.67%, 3.69×).
* SWIGGY smoke test reproduces the user's trade: entry 206.84, stop 203.19,
  risk 1.88%, 2-candle pullback, 0.21 ATR, 16.2% retrace, 1.59× volume.
* **Same-data equivalence:** replaying the last 20 sessions through the forward
  detector on the *research* store (`nfo-5m`) reproduces the backtest **20/20
  sessions, 123/123 events**, with both same-day and lagged ATR. The detector is
  the same logic; no divergence.
* **Cross-source agreement:** on `data/bars` the same replay matches **9/20**
  sessions exactly and 135 vs 123 events. Cause checked and understood: the
  stores' bars differ by a median of 0.0000% and p95 ~0.06% (max 0.4%), so the
  differences are threshold-boundary flips, not a logic difference. Margin
  analysis on the 2,262 events: only 3.8% sit within 5% of the +1% return cut,
  2.1% within 5% of the 0.382 retrace, 8.2% within 5% of the 1.2× volume cut;
  none within 5% of the 0.5 ATR depth cut.

## 9. Revision log

| Rev | Date | Change | Records affected |
|---|---|---|---|
| v1 | 2026-12-14 | initial freeze | 0 |
| v2 | 2026-12-14 | detector bug fix: depth/retrace limits were only applied from the **second** pullback bar, so a single deep bar (877 events were 1-bar pullbacks) bypassed the 0.5 ATR / 0.382 checks; also fixed an `UnboundLocalError` when a 1-bar pullback was confirmed and broke out immediately | 0 — no signals had been recorded under v1 |
| v3 | 2026-12-14 | first-bar repair: the truncated Yahoo 09:15 bar is folded into the daily open (see §3) | 0 — still no signals recorded |

The v2 fix removes **56 of 2,318** backtest events (2.4%), all of them
1-bar pullbacks that breached the written limits. Those 56 were better than
average (+0.172 gross R vs +0.031), so enforcing the rule moves the backtest
from net −0.109R to −0.114R — the negative verdict is unchanged. The frozen
spec in §2 is the corrected v2/v3 behaviour; the backtest was re-run to match.

Revision hashes are appended to `freeze.json` automatically, with the number of
signals and outcomes that existed under the superseded hash.

## 10. Known deviations from the research backtest

1. **Lagged ATR** (§3). On the 20-session replay it changed no event; it can
   only affect which symbol-days pass the depth filter at the margin.
2. **Volume SMA excludes zero-volume bars.** The backtest averaged in the
   09:15 zero, which lowered the SMA and made 1.2× slightly easier to clear.
   Forward is marginally stricter.
3. **Data source.** `data/bars` (Yahoo, refreshed daily) vs the frozen
   `nfo-5m` store. Bars agree to a median 0.0000% and p95 ~0.06%, but
   threshold flips move 1–2 symbols per session. This is measurement noise
   around the cuts, not a different rule.
4. **First-bar residual bias.** The repair fixes the open but cannot recover the
   09:15 bar's true intra-bar low/high between the auction and the first 5m
   print, so the opening low can be ~0.1% too high in rare cases. That makes
   the "opening low never broken" test marginally more permissive.
5. **Breakout must follow a separate confirmation bar.** A bar that both
   confirms and closes above `rally_high` is recorded as confirmation only.
   This is the frozen behaviour and is identical in the backtest; it is
   conservative.
