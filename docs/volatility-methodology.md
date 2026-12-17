# Historical Volatility Profiling & Ranking — Methodology Package

**Status:** Proposed. Awaiting approval. No production code has been modified.
**Date:** 2026-12-17
**Universe:** 218 NSE F&O symbols (`data/fno_meta.json`)
**Evaluation cutoff:** 2026-12-16 (last completed session)
**Evidence base:** `data/volatility_audit/` (coverage, metric panel, validation report, recommendations)

This document is the gate before implementation. It contains the six requested
deliverables, the seven reconciliation requirements, explicit recommendations,
rejected alternatives, and unresolved limitations. Nothing here is implemented
yet.

---

## 0. Executive summary

| Question the feature must answer | Primary output |
|---|---|
| Which stocks are historically the most volatile? | Absolute cross-sectional rank of realized volatility / range / intraday vol |
| Which stocks are unusually volatile versus their own past? | Strictly-prior own-history percentile, with history count and confidence |
| Which stocks are expanding and worth monitoring? | Range-expansion ratio and short-vs-long RV ratio, with confidence |

Recommendations in one table:

| # | Recommendation | Rejected alternative |
|---|---|---|
| 1 | Keep **absolute** and **own-history relative** volatility as separate rankings | Collapsing them into one score |
| 2 | **No composite volatility score** in v1 | Weighted composite of level metrics |
| 3 | Default percentile reference = **expanding, strictly-prior own history** | Rolling-252 as silent default |
| 4 | **Midrank ECDF**, same symbol + metric + lookback, current observation excluded | Weak/strict ECDF, self-included percentile |
| 5 | Confidence labels from **prior observation count** `m`: none/very_low/low/medium/high | Assigning zero volatility or dropping short-history names |
| 6 | **Daily and intraday confidence are separate dimensions** | One blended "history" badge |
| 7 | Use **adjusted prices for returns and cross-day metrics**; raw same-day OHLC for range display | Using unadjusted closes for returns |
| 8 | Exclude **2026-12-17** from completed-session metrics | Treating the partial bar as a close |
| 9 | Drop synthetic holiday/stale zero-volume rows; keep validated special sessions | Blanket weekend removal or forward-fill |
| 10 | Cache per symbol, append incrementally, key by config + data fingerprint | Recomputing 5 years on every request |

Headline data facts:

- All 218 symbols are present in both the `1d` and `5m` caches.
- Cleaned completed-session daily calendar: **1,249 sessions** in the audit union
  calendar, 2021-11-29 → 2026-12-16. The implementation calendar (NIFTY sessions,
  unverified weekend fixture dates removed) has **1,247 completed sessions**
  through 2026-12-16; both exclude 2026-12-17.
- Minimum valid daily observations: **373** (ENRIN). All 218 currently classify as
  **mature** on daily history, but the categories still matter for new listings and
  for intraday history.
- 5m history is generally **1,226 sessions**, but APARINDS and ACUTAAS have only
  **65 sessions** (since 2026-09-10). Their daily history is full (1,250 rows).
- Raw daily data is **unadjusted**. A heuristic audit found 40 corporate-action-like
  gap events across 27 symbols; unadjusted returns can distort RV20 by up to **32×**.

---

# Part 1 — Data coverage report (218 stocks)

Full per-stock output: `data/volatility_audit/coverage.csv` (218 rows + header).
Narrative: `data/volatility_audit/audit_summary.md`.

## 1.1 Sources and definitions

| Item | Value |
|---|---|
| Universe | 218 keys of `data/fno_meta.json` |
| Daily cache | `data/bars/1d/*.pkl`, loaded via `lab.bars.load(sym, "1d")` |
| Intraday cache | `data/bars/5m/*.pkl`, `lab.bars.load(sym, "5m")` |
| Raw daily union calendar | 1,255 dates, 2021-11-29 → 2026-12-17 |
| Cleaned completed calendar | **1,249 sessions**, through 2026-12-16 |
| 5m union calendar | 1,226 sessions, 2022-01-03 → 2026-12-16 |
| Listing dates | **Not available locally.** First cache date is a lower-bound proxy only |
| Daily validity | finite OHLC, all > 0, `high >= max(open,close)`, `low <= min(open,close)` |
| Missing % | absent sessions within each stock's own `[first,last]` span |

The cache itself is capped by Yahoo's ~5-year `1d` range starting 2021-11-29, so a
first date of 2021-11-29 means "at least this old", not "listed that day".

## 1.2 Coverage summary

| Metric | Result |
|---|---:|
| Symbols in universe | 218 |
| Present in `1d` | 218 |
| Present in `5m` | 218 |
| Daily obs < 20 / < 60 / < 120 / < 250 | 0 / 0 / 0 / 0 |
| Minimum valid daily observations | 373 (ENRIN) |
| Median 5m bars per session | 75 (all 218) |
| Symbols with truncated 5m history | 2 (APARINDS, ACUTAAS) |
| Symbols with a 75-session gap | 1 (FORCEMOT) |

History categories (by valid daily observations):

| Category | Range | Count |
|---|---|---:|
| Insufficient | < 20 | 0 |
| Preliminary | 20–59 | 0 |
| Developing | 60–119 | 0 |
| Established | 120–249 | 0 |
| Mature | ≥ 250 | 218 |

This is a snapshot fact, not a permanent assumption: new F&O entrants will land in
the lower buckets, and intraday history is already unequal today.

## 1.3 Shortest daily histories (top 10 of 218)

| Symbol | First daily | Valid daily obs | Years | First 5m | 5m sessions |
|---|---|---:|---:|---|---:|
| ENRIN | 2025-06-19 | 373 | 1.49 | 2025-06-19 | 371 |
| ATHERENERG | 2025-05-06 | 405 | 1.62 | 2025-05-06 | 403 |
| VMM | 2024-12-18 | 497 | 2.00 | 2024-12-18 | 495 |
| SWIGGY | 2024-11-13 | 520 | 2.09 | 2024-11-13 | 518 |
| SAGILITY | 2024-11-12 | 521 | 2.09 | 2024-11-12 | 519 |
| WAAREEENER | 2024-10-28 | 532 | 2.14 | 2024-10-28 | 529 |
| HYUNDAI | 2024-10-22 | 536 | 2.15 | 2024-10-22 | 533 |
| PREMIERENE | 2024-09-03 | 570 | 2.29 | 2024-09-03 | 567 |
| JIOFIN | 2023-08-21 | 826 | 3.32 | 2023-08-21 | 823 |
| MANKIND | 2023-05-09 | 898 | 3.61 | 2023-05-09 | 895 |

Eleven symbols start more than one year after 2021-11-29: KFINTECH, MANKIND,
JIOFIN, PREMIERENE, HYUNDAI, WAAREEENER, SAGILITY, SWIGGY, VMM, ATHERENERG, ENRIN.
KAYNES starts 2022-11-22, just under the cutoff.

## 1.4 Known data anomalies and how they are treated

| Anomaly | Evidence | Treatment |
|---|---|---|
| Synthetic holiday bar 2026-01-15 | 207 stocks have flat OHLC at 09:00, volume 0; date is in `holidays.json` and absent from NIFTY | Drop the row; do not let it create a zero return |
| Partial 2026-12-17 | 499 daily rows; median volume 53.8% of prior 20-day median; 74% below 0.8× | Exclude from completed-session metrics; allow only in an explicit intraday as-of profile |
| FORCEMOT suspension | 33 flat zero-volume days + 42 absent sessions (2023-12-07 → 2024-02-06); 5m has the matching 75-session gap | Drop flat rows, treat absent sessions as missing; require full windows, no fill |
| Weekend rows | 6 weekend dates; 2024-01-20, 2024-03-02, 2024-05-18 (Sat), 2026-02-01, 2026-11-08 (Sun) | Keep only if validated as official special sessions; flag them |
| Special short sessions | 2025-10-21 has 12 5m bars; others 14/21/35 vs normal 75 | Daily bar is valid; exclude from intraday RV if bar count < 80% of normal |
| Zero-volume rows | 840 stock-days; FORCEMOT max 34 | Exclude flat/stale rows from returns; do not convert to zero return |
| Zero-range rows | 1,223 stock-days (high = low) | Flag; exclude from range metrics unless a real one-price session is confirmed |
| Stale last dates | BIRET/EMBASSY end 2026-12-15 | Mark stale; never forward-fill |
| Mixed daily timestamps | 00:00 / 09:00 / 09:15 / 18:15 within the same files | Key on normalized IST **date**; never use raw time as availability |
| Duplicate dates | 0 after IST normalization | Assert uniqueness on every refresh |

## 1.5 Daily versus intraday coverage

These are **separate** quality dimensions:

| Dimension | Typical coverage | Worst case |
|---|---|---|
| Daily | 1,250–1,255 rows, 2021-11-29 → 2026-12-16 | ENRIN 373 rows |
| 5m | 1,226 sessions, 2022-01-03 → 2026-12-16 | APARINDS/ACUTAAS 65 sessions |

APARINDS and ACUTAAS are the canonical example: full daily history, short 5m
history. Their daily RV20/RV60 percentiles use ~1,228/1,188 prior observations
(**high** confidence). Their intraday metrics use 65 sessions (**low** confidence).
The UI must show both badges independently; the daily profile is never downgraded
because the 5m cache is short.

---

# Part 2 — Metric comparison and methodology

## 2.1 Conventions

- Trading year: **252** sessions.
- Daily returns: `r_t = ln(C_t / C_{t-1})`, using **adjusted** closes.
- Volatility is reported in **percent per annum** (`×100`).
- All rolling metrics require a **full window**; no partial windows.
- Missing sessions are skipped per symbol; returns are never computed across a gap
  longer than the metric's own consecutive-row requirement.
- Same-day OHLC is used only for same-day range metrics; cross-day metrics use
  adjusted prices.

## 2.2 Realized volatility (close-to-close)

`RV_w = sqrt( (252 / w) · Σ_{i=1..w} r_i² ) × 100`

Zero-mean convention (no subtraction of the window mean). For 20–252 daily returns
the difference is negligible, and it is the standard estimator. Windows evaluated:
10, 20, 60, 120, 252.

| Metric | Minimum bars | Status |
|---|---:|---|
| RV10 | 11 | Research only; too noisy for default ranking |
| RV20 | 21 | **Keep** — short-horizon headline |
| RV60 | 61 | **Keep** — medium-horizon headline |
| RV120 | 121 | Drop from default ranking (ρ ≈ 0.92 with RV60) |
| RV252 | 253 | **Keep** — long-run baseline |

## 2.3 Range-based volatility

| Metric | Formula | Minimum bars | Status |
|---|---|---:|---|
| ATR14% | mean TR(14) / close × 100; TR = max(H−L, \|H−C₋₁\|, \|L−C₋₁\|) | 15 | Drop (redundant with ATR20) |
| ATR20% | same with 20 | 21 | **Keep** — canonical range metric |
| ADR20% | mean((H−L)/C) × 100 | 20 | **Keep** — raw observed range, user-requested |
| Parkinson20 | `sqrt(mean(ln(H/L)²)/(4 ln2) × 252) × 100` | 20 | Diagnostics only (ρ ≥ 0.95 with ADR) |
| Garman-Klass20 | `sqrt(mean(0.5 ln(H/L)² − (2ln2−1) ln(C/O)²) × 252) × 100` | 20 | Diagnostics only |

ATR and ADR are **ρ ≈ 0.978** in the latest cross-section. They are both retained
because the user explicitly asked for ATR% and average daily range as separate
views, but they are one analytical family: never combine them, and label ADR as
the raw observed range. Parkinson and GK add almost nothing beyond ADR at this
universe and are computed only for validation.

## 2.4 Intraday volatility (5m)

| Metric | Definition | Status |
|---|---|---|
| IV-RV20 | annualized realized vol of 5m log returns over 20 sessions: `sqrt(mean(r_5m²) × 75 × 252) × 100` | **Keep** — integrated intraday variance |
| IV-RV60 | same over 60 sessions | Display only |
| Mean abs 5m return | `mean(|r_5m|) × 100` | Redundant with IV-RV20 (ρ ≈ 0.97) |
| First-hour vol | annualized 5m RV over the first 12 bars | Diagnostics; level redundant |
| First-hour share | first-hour variance / full-day variance | **Keep** — shape, not level |
| Opening gap | `ln(O_day / C_prev_close)`, absolute mean over 20 | **Keep** — overnight risk |
| Intraday range expansion | 5-day / 60-day intraday high-low range | **Keep** as cross-check on daily expansion |

Intraday metrics exclude overnight moves by construction. They must never be
compared directly with daily RV as if they measured the same thing.

## 2.5 Behavioural metrics

| Metric | Definition | Status |
|---|---|---|
| Downside semi-vol 60 | `sqrt((252/60) Σ r_i² · 1[r_i<0]) × 100` | **Keep** — asymmetry |
| Upside semi-vol 60 | same for `r_i>0` | Display alongside downside |
| Semi-vol ratio | downside / upside | **Keep** — asymmetry score |
| Gap abs 20 | mean absolute overnight gap × 100 | **Keep** |
| Move frequency 2%/3%/5% | share of 60-day returns beyond threshold | One threshold only (2%); redundant with level |
| Range outlier frequency 60 | share of days with range > 2× trailing median | **Keep** — tail behaviour |
| Volatility clustering | lag-1 autocorrelation of \|r\| over 60 | **Keep** — persistence |
| RV5/RV20 | short-vs-medium expansion | **Keep** — expansion |
| Range expansion 5/60 | ADR5 / ADR60 | **Keep** — primary expansion metric |

Directional price performance is explicitly **out of scope** for this feature.

## 2.6 Redundancy findings (latest cross-section, 2026-12-16)

The following collapsed into one component at |Spearman| ≥ 0.85:

`atr14_pct, atr20_pct, gk20, iv_fh20, iv_range20_pct, iv_rv20, mad5m20, parkinson20, rng20_pct, rv60, rv120, rv252`

Selected pairs:

| Pair | Spearman |
|---|---:|
| ADR20 vs ATR20 | 0.978 |
| ADR20 vs Parkinson20 | 0.988 |
| ADR20 vs GK20 | 0.977 |
| IV-RV20 vs mean-abs-5m | 0.970 |
| RV60 vs RV120 | 0.924 |
| RV120 vs RV252 | 0.893 |
| RV20 vs RV60 | ~0.79 (cross-sectional, time-averaged) |
| Absolute RV20 vs own-history percentile | ~0.70 |

**Conclusion:** a weighted composite of level metrics would be dominated by one
component and would add no information. Level, relative position, asymmetry,
expansion and gap behaviour are the distinct dimensions.

## 2.7 Final metric set for v1

| Group | Stored and displayed | Notes |
|---|---|---|
| Daily level | RV20, RV60, RV252 | Distinct horizons only |
| Range | ATR20%, ADR20% | Flagged as near-duplicates |
| Intraday | IV-RV20, first-hour share, IV gap 20 | Separate confidence |
| Behaviour | downside vol 60, upside vol 60, semi-vol ratio, gap abs 20, range outlier freq 60, \|r\| autocorr 60 | Independent dimensions |
| Expansion | RV5/RV20, ADR5/ADR60 | Separate from level |
| Percentiles | own-history percentile for every displayed metric | Same metric/lookback |

Eight user-facing ranking views (per the requirement):

1. Absolute RV (20/60/252 selectable)
2. ATR%
3. Average daily range
4. Intraday volatility
5. Own-history relative percentile
6. Volatility expansion
7. Downside volatility
8. Volatility stability (inverse of day-to-day percentile churn / RV-of-RV)

These are independent sort keys, not components of a score.

---

# Part 3 — Unequal-history handling strategy

## 3.1 Categories

Configurable defaults:

| Prior valid observations `m` | Label | Display | Eligible for relative ranking |
|---:|---|---|---|
| < 20 | `none` | No percentile; show "insufficient history" | No |
| 20–59 | `very_low` | Hide or show with warning | No |
| 60–119 | `low` | Display with caution | No |
| 120–249 | `medium` | Display and rank | Yes |
| ≥ 250 | `high` | Full confidence | Yes |

`m` is the count of **prior valid observations of the same metric and lookback**,
not raw bars. Required total bars = `w + 1 + m`:

| Metric | Compute RV | m=60 | m=120 | m=250 |
|---|---:|---:|---:|---:|
| RV20 | 21 | 81 | 141 | 271 |
| RV60 | 61 | 121 | 181 | 311 |
| RV252 | 253 | 313 | 373 | 503 |

## 3.2 Rules

1. **No forward-fill.** Missing sessions stay missing.
2. **No fabricated volatility.** A metric is computed only with a full window.
3. **No zero volatility** for insufficient history. Status is `unavailable` with a
   reason, distinct from a genuine low value.
4. **No silent lookback changes.** The lookback is part of the metric identity and
   is shown with the value.
5. **No exclusion from every ranking.** Short-history names still get absolute RV
   once the window is complete, and can appear in absolute rankings with a low
   confidence badge.
6. **Show history and confidence next to every rank.**
7. **Common comparison windows** across stocks for cross-sectional ranks; each
   stock's own history for relative percentiles.
8. **Distinguish unavailable from low.** `null` + reason, never `0`.

## 3.3 Separate confidence dimensions

| Dimension | Inputs | Example |
|---|---|---|
| Daily confidence | valid daily obs, `m` for each daily metric | APARINDS/ACUTAAS: high |
| Intraday confidence | 5m sessions, bars per session, short-session share | APARINDS/ACUTAAS: low (65 sessions) |

A single blended badge is rejected. The profile payload carries
`daily_confidence` and `intraday_confidence` separately, plus the raw counts.

## 3.4 Worked unequal-history examples

| Symbol | Daily obs | Daily conf | 5m sessions | Intraday conf | Consequence |
|---|---:|---|---:|---|---|
| APARINDS | 1,250 | high | 65 | low | Daily RV/pct fully valid; IV-RV20 computed but low confidence |
| ACUTAAS | 1,250 | high | 65 | low | Same |
| ENRIN | 373 | high | 371 | high | All daily metrics valid; RV252 has 373−253 = 120 prior obs → medium |
| SWIGGY | 520 | high | 518 | high | RV252 percentile has ~267 prior obs → high |
| FORCEMOT | 1,213 | high | 1,151 | high | RV windows crossing the suspension gap are unavailable until refilled |

ENRIN's RV252 is computable (373 ≥ 253) but its **percentile** has only ~120 prior
observations, so it is `medium`, not `high`. This is exactly the distinction the
current categories must preserve.

---

# Part 4 — Validation methodology

Full report: `data/volatility_audit/validation_report.md`.
Machine-readable: `data/volatility_audit/recommendations.json`.

## 4.1 Historical percentile specification

For a fixed symbol, metric and lookback, at evaluation date `t`:

```
p_t = ( L_t + 0.5 · E_t ) / m_t
L_t = #{ x_i <  x_t : i < t, x_i valid }
E_t = #{ x_i == x_t : i < t, x_i valid }
m_t = #{ x_i valid : i < t }
p_t = null if m_t == 0
```

| Parameter | Decision |
|---|---|
| Reference set | Same symbol, same metric, same lookback, strictly prior valid observations |
| Comparison window | **Expanding** over all prior valid history by default |
| Alternative window | Rolling 252, only if explicitly labelled in config and UI |
| Current observation | **Excluded** |
| Ties | Midrank (`0.5` weight) |
| Bounds | [0, 1] |
| Evaluation cutoff | Last completed session, or explicit as-of date |
| Minimum display `m` | 60 (`low`) |
| Minimum relative-ranking `m` | 120 (`medium`) |
| High confidence `m` | 250 |

**Overlapping rolling windows.** Consecutive RV20 observations share 19 of 20
returns, and consecutive RV60 observations share 59 of 60. The ECDF therefore
treats highly autocorrelated observations as if they were separate draws. This is
acceptable for a **descriptive rank**, but:

- the effective independent sample is roughly `m / w`, not `m`;
- no binomial confidence interval or p-value should be attached to `p_t`;
- validation of percentile accuracy must use long benchmarks, not nominal `m`;
- the UI should show `m` (observations) and the lookback, not a false precision.

**Why expanding is the default.** Expanding uses all available own history and is
stable for mature names. A rolling 252 window is a regime choice: it changes
top-decile membership by ~28% (RV20) and ~41% (RV60). If a rolling window is ever
used, it must be a visible configuration, not a hidden implementation detail.

**Evaluation cutoff.** `t` is the last completed session (2026-12-16) or an
explicit as-of date. A daily bar is included only after the session is complete.
The same-day close is never included in a pre-close run.

## 4.2 Percentile definition sensitivity

2,500 random observations per lookback, mean `m` ≈ 664 (RV20) / 638 (RV60):

| Alternative | Mean abs diff | Max abs diff |
|---|---:|---:|
| Weak ECDF `#<=x / m` | 0.0000 | 0.0016 |
| Strict ECDF `#<x / m` | 0.0000 | 0.0016 |
| Linear interpolation | 0.0006 | 0.0041 |
| Self-included midrank | 0.0006 | 0.0041 |

At large `m` the definitions are practically identical. Midrank strictly-prior is
chosen because it is symmetric, bounded, and causal.

## 4.3 Accuracy versus long history

Benchmark `m ≥ 500`, monthly 2024-01 → 2026-12:

| Lookback | `m` | MAE | Same decile | Cross-sectional Spearman |
|---|---:|---:|---:|---:|
| RV20 | 20 | 0.286 | 17.4% | 0.446 |
| RV20 | 60 | 0.188 | 24.0% | 0.686 |
| RV20 | 120 | 0.141 | 29.0% | 0.786 |
| RV20 | 250 | 0.097 | 37.3% | 0.882 |
| RV60 | 20 | 0.334 | 14.5% | 0.255 |
| RV60 | 60 | 0.274 | 17.9% | 0.443 |
| RV60 | 120 | 0.205 | 23.1% | 0.600 |
| RV60 | 250 | 0.136 | 29.4% | 0.777 |

`m=20` is too noisy. `m=60` is usable only as a low-confidence display. `m=120`
is the minimum for relative selection. `m=250` is high confidence.

## 4.4 Ranking stability

Adjacent-session cross-sectional Spearman (mean over 2021–2026):

| Metric | h=1 mean | h=5 mean |
|---|---:|---:|
| RV10 | 0.939 | 0.684 |
| RV20 | 0.976 | 0.870 |
| RV60 | 0.995 | 0.974 |
| ATR20 | 0.991 | 0.942 |
| ADR20 | 0.993 | 0.950 |
| Downside vol 20 | 0.963 | 0.818 |
| Relative RV20 | 0.956 | 0.778 |

Longer lookbacks are much more stable. RV10 is too noisy for a default ranking.
Slow range metrics (ATR/ADR) are the most persistent.

Cross-lookback Spearman (same family):

| Family | 20 vs 60 | 60 vs 120 | 20 vs 120 |
|---|---:|---:|---:|
| RV | 0.785 | 0.902 | 0.714 |
| ATR | 0.860 | 0.910 | 0.740 |
| ADR | 0.903 | 0.957 | 0.858 |
| Downside vol | 0.720 | 0.866 | 0.634 |
| Relative RV | 0.634 | 0.751 | 0.536 |

Lookback is a real horizon choice, not a cosmetic one. The UI must label it.

## 4.5 Outlier sensitivity and normalization

| Statistic (daily cross-section median) | RV20 raw | RV20 log | RV60 raw | RV60 log |
|---|---:|---:|---:|---:|
| Skewness | 1.45 | 0.12 | 1.06 | 0.08 |
| Excess kurtosis | 3.24 | 0.29 | 1.74 | 0.11 |
| Max / median | 3.36 | — | 2.64 | — |
| Max raw z | 5.21 | — | 4.43 | — |
| Max robust z | 6.52 | — | 5.25 | — |
| Names with \|z\| > 3 | 7 raw | 15 robust | 5 raw | 10 robust |

Winsorization at 1/99 or 2/98 changes top-decile membership **not at all**
(overlap = 1.000) and mean absolute percentile-rank change = 0.0002. Therefore:

- rank on raw RV or log RV via **cross-sectional percentile rank** (identical order);
- if a z-score is needed for display, use `log RV → winsorize 1/99 → 0.6745·(x−median)/MAD`;
- **do not** use raw mean/std z-scores, which compress the right tail.

## 4.6 Absolute versus relative volatility

Historical top-decile overlap (`m ≥ 120`):

| Metric | Rank Spearman | Top-10% overlap | Top-20 names overlap |
|---|---:|---:|---:|
| RV20 | 0.704 | 0.558 | 0.484 |
| RV60 | 0.541 | 0.442 | 0.336 |

Latest snapshot (2026-12-16):

| Metric | Rank Spearman | Top-10% overlap | Top-20 names overlap |
|---|---:|---:|---:|
| RV20 | 0.719 | 0.50 | 0.40 |
| RV60 | 0.402 | 0.34 | 0.35 |

Absolute-only RV20 names included OLAELEC, SWIGGY, BBOX, STLTECH, PFOCUS.
Relative-only names included HCLTECH, TCS, DABUR, ICICIBANK, BRITANNIA.

**Conclusion:** they answer different questions and must remain separate rankings.

## 4.7 Look-ahead validation

Perturbing all 178,867 bars after 2025-06-30 across 501 symbols produced **0.0**
change in RV20/RV60/ATR/ADR/downside vol and **0.0** change in prior-only
percentiles and `m` through the cutoff. Correct as-of construction is causal.

Traps confirmed:

| Trap | Evidence | Guard |
|---|---|---|
| Same-day daily bar before close | 2026-12-16 vs 12-15 changes mean \|Δp\| by 0.028 (RV20); top-decile overlap 0.92 | Use last completed session only |
| Raw timestamp as availability | 00:00/09:00/09:15/18:15 are cache vintages, not release times | Key on IST date |
| Partial 2026-12-17 | 499 rows, median volume 53.8% | Exclude from completed metrics |
| 5m cache range | `RANGE["5m"]="60d"` but cache has 1,226 sessions | Slice explicitly; never infer from cache length |
| Stale symbols | BIRET/EMBASSY end 12-15 | Staleness check; no forward-fill |

## 4.8 Corporate-action validation

Unadjusted data produces false volatility. A heuristic audit found **40 gap events
across 27 symbols** (factor 1.148–4.992). Impact on RV20:

| Threshold | Stock-days |
|---|---:|
| raw/adj ratio > 1.05 | 744 |
| > 1.5 | 414 |
| > 2 | 255 |
| > 5 | 160 |
| max ratio | **32.0×** (CGCL, 2024-01-05: 489.9% raw vs 15.3% adjusted) |

Event-window `[0,+20]` observations: 818; mean raw-minus-adjusted percentile
+0.1435; 36.3% differ by > 0.10; **173** observations had raw percentile ≥ 0.8
but adjusted < 0.8 (154 with `m ≥ 60`).

The cross-section masks this: event-date Spearman stays ≥ 0.988 because one
distorted name barely moves a 450-name ranking. Single-name percentiles and any
per-stock signal are still corrupted. This is why aggregate rank stability is not
sufficient evidence of clean data.

## 4.9 Validation tests to implement

1. **As-of invariance:** perturb/delete all bars after several cutoffs; assert
   bitwise or tolerance-identical metrics and percentiles through the cutoff.
2. **Percentile correctness:** brute-force O(m²) check on random and tie-heavy
   synthetic panels; verify strictly-prior indexing, midrank, bounds, `m`.
3. **Thresholds:** synthetic symbols with 0/15/20/60/120/250 prior obs verify
   labels, required-bars formula, and exclusion below `m=120`.
4. **Unequal history:** synthetic missing dates and short histories verify
   own-row consecutive metrics, full-window requirement, exact-date alignment.
5. **Corporate actions:** synthetic split/bonus events verify return continuity,
   adjusted ATR/gap, and that raw prices are preserved for display.
6. **Partial session:** assert 2026-12-17 never enters completed metrics.
7. **Quality filters:** holiday/weekend/zero-volume/stale fixtures.
8. **Ranking:** cross-sectional percentile ranks, ties, missing counts, robust z.
9. **Determinism:** same inputs + config → identical output hash.
10. **Incremental equivalence:** append-only cache equals full recompute.

---

# Part 5 — Proposed architecture

## 5.1 Package layout

New top-level `volatility/` package, independent of Smart Money:

| Module | Responsibility |
|---|---|
| `volatility/__init__.py` | Version, schema constants |
| `volatility/config.py` | `VolConfig` dataclass, defaults, `config_hash()` |
| `volatility/data_quality.py` | Load, IST date normalization, calendar validation, filters, corporate-action adjustment, coverage |
| `volatility/metrics.py` | Pure metric functions (RV, ATR, ADR, Parkinson, GK, semi-vol, gap, expansion, intraday) |
| `volatility/profile.py` | Per-symbol profile assembly, percentiles, confidence |
| `volatility/ranking.py` | Cross-sectional ranks, robust z, sorting/filtering |
| `volatility/store.py` | Cache read/write, fingerprints, incremental append |
| `volatility/validation.py` | Invariants and self-checks |
| `volatility/service.py` | Orchestration used by the API |
| `volatility/refresh.py` | Optional CLI to update after close |

Rules:

- Read-only use of `lab.bars.load`; **no network calls** inside volatility modules.
- No writes outside `data/volatility/`.
- No imports from `sm`, `sx`, `leaders`, or `vishal` ranking logic.
- `app.py` gets one isolated API block and one optional boot warm-up thread.

## 5.2 Data flow

```
lab.bars.load(sym, "1d"/"5m")
  → data_quality.normalize()      # IST dates, dedupe, calendar, filters
  → data_quality.adjust()         # corporate actions (returns/cross-day)
  → metrics.compute()             # per-symbol metric frame
  → profile.percentiles()         # strictly-prior ECDF
  → store.write()                 # per-symbol cache + snapshot
  → ranking.cross_section()       # ranks on a given as-of date
  → service.payload()             # API response
```

## 5.3 Storage

Under `data/volatility/` (gitignored data area). Per-config results live in
`data/volatility/{config_hash}/` so changing a default never mixes definitions:

| Path | Content |
|---|---|
| `corporate_actions.json` | Verified actions with source and effective factor (config-independent) |
| `special_sessions.json` | Optional verified weekend/official special sessions to retain (unverified weekends are excluded) |
| `{config_hash}/manifest.json` | Schema version, config hash, universe hash, as-of cutoff, counts, `built_at` |
| `{config_hash}/coverage.json` | Per-symbol history/confidence summary plus `_sources` signatures for skip/rebuild |
| `{config_hash}/meta/{SYMBOL}.json` | Cleaning and corporate-action metadata for one symbol |
| `{config_hash}/daily/{SYMBOL}.pkl` | Date-indexed daily metrics (`p_*`, `m_*`) and raw close for display |
| `{config_hash}/intraday/{SYMBOL}.pkl` | Date-indexed 5m metrics, percentiles and valid-session counts |
| `{config_hash}/snapshots/{asof}.json` | Cross-sectional ranking snapshot written on demand; `latest.json` alias |

Frames are pandas pickles (the repo already stores bars this way; no extra
parquet dependency) and JSON for manifests/metadata; writes are atomic via a
temp file plus `os.replace`. Cache key =
`(schema_version, config_hash, symbol, source_signature, cutoff)`; a config
change creates a new directory, and unchanged symbols are skipped on refresh.
No ranking snapshot explosion: rank requests recompute in memory from the
per-symbol frames and cache per `(config_hash, as_of)`.

## 5.4 Incremental computation

- First build: compute the full per-symbol series once.
- Daily update: append only new completed sessions; recompute the tail
  `max_window + 1` rows; update percentiles by appending the new observation.
- Never recompute 252-day windows for every request.
- Snapshot for an as-of date is immutable once written; recompute only if the
  underlying data or config changes.
- A full rebuild is a CLI action, not a page-load action.

## 5.5 API

| Endpoint | Purpose |
|---|---|
| `GET /api/volatility/meta` | Config, as-of date, universe count, coverage summary |
| `GET /api/volatility/ranking?date=&metric=&lookback=&min_conf=&limit=` | Ranked table |
| `GET /api/volatility/profile?symbol=&date=` | Full profile |
| `GET /api/volatility/coverage` | Per-symbol history/confidence |
| `POST /api/volatility/refresh` | Optional local refresh (guarded, no network in modules) |

Ranking row fields: `symbol`, `close`, `metric`, `lookback`, `value`, `rank`,
`percentile_rank`, `pct_own_history`, `m`, `confidence`, `daily_confidence`,
`intraday_confidence`, `history_sessions`, `status`.

## 5.6 Frontend

- New `web/volatility.html` mounted as a part in `web/index.html`, following the
  existing page pattern.
- Sortable/filterable table for the eight ranking views.
- Confidence and history shown in every row; unavailable rows show a reason, not 0.
- Individual stock profile panel with a compact historical volatility band
  (e.g., RV20 percentile sparkline) that does not add lagging indicators to the
  existing chart analytics.
- A visible "as of" date and a "partial/live" badge when an intraday as-of profile
  is being viewed.

## 5.7 Determinism and reproducibility

- Sorted symbol iteration; explicit float rounding at the payload boundary.
- `config_hash` and `data_fingerprint` stored with every snapshot.
- Every result records metric definition version, parameters, and cutoff date.
- Same inputs → same output, verified by a hash test.

---

# Part 6 — Limitations and risks

## 6.1 Data limitations

1. **No authoritative listing dates.** First cache date is a lower bound only.
2. **No adjusted-price feed in the repo.** The audit's 40-event heuristic is not a
   production source of truth; missing or misclassified actions will distort
   historical percentiles.
3. **Yahoo data quality.** Bad prints, stale rows, and unadjusted prices are
   possible. The cache is not an exchange-grade feed.
4. **5m coverage is partial.** Only 220 equities have 5m data; 60m only 215. The
   5m cache is accumulated history, not reproducible from a fresh 60-day fetch.
5. **Intraday short sessions.** 12–35 bar days exist; naive annualization inflates
   or deflates intraday vol.
6. **Survivorship.** The universe is the current F&O list, not historical
   membership. Historical cross-sections are therefore not point-in-time universe
   correct.
7. **Stale symbols.** BIRET/EMBASSY end 2026-12-15 and must not be forward-filled.
8. **Partial current session.** 2026-12-17 is incomplete; using it corrupts the
   latest snapshot.

## 6.2 Statistical limitations

1. **Overlapping windows.** Rolling RV observations are autocorrelated; `m` is not
   an independent sample size.
2. **Regime dependence.** Expanding percentiles blend regimes; rolling windows
   react faster but are a deliberate regime choice.
3. **Cross-sectional composition.** Ranks depend on which 218 names are in the
   universe; adding/removing names changes percentile ranks.
4. **No sector/β neutralization.** High absolute vol may reflect sector or market
   beta rather than stock-specific behaviour.
5. **Short-history bias.** Names with `m < 120` are excluded from relative
   selection; this is honest but means newer listings are under-represented.
6. **Tail sensitivity.** Rank-based methods are robust, but a single extreme event
   can still dominate short-window metrics.
7. **No composite score.** This is deliberate: level metrics collapse into one
   component, so a composite would be statistically redundant and hard to explain.

## 6.3 Operational risks

1. **Corporate-action source decision is unresolved** (see open decisions).
2. **Refresh timing.** Running before the close would include a partial daily bar;
   the service must enforce the completed-session cutoff.
3. **Cache drift.** `lab.bars` may refresh/replace files; fingerprints and
   duplicate-date assertions are required.
4. **Storage growth.** 218 symbols × daily + 5m metrics is manageable, but
   snapshots must be pruned or keyed by date.
5. **UI confusion.** Two confidence badges and multiple lookbacks can confuse
   users; labels and tooltips are part of the deliverable.
6. **Silent metric changes.** Any change to formulas, thresholds, or windows must
   bump the config hash and be visible in the UI.

## 6.4 Explicit unresolved decisions (need approval)

| # | Decision | Recommendation |
|---|---|---|
| 1 | Corporate-action data source | Use an authoritative adjusted-price/action feed; if none, mark affected windows unavailable rather than guess |
| 2 | Default percentile window | Expanding; rolling-252 available but labelled |
| 3 | Relative-ranking minimum `m` | 120 (`medium`); 250 for high confidence |
| 4 | Intraday short-session policy | Exclude sessions with < 80% of normal bars from IV; keep daily bar |
| 5 | Universe for cross-section | 218 F&O for ranking; 501 equities optional reference only |
| 6 | ATR and ADR both shown | Yes, flagged as ρ ≈ 0.98 family |
| 7 | Intraday confidence thresholds | Same labels, but counted in 5m sessions |
| 8 | Refresh cadence | After market close; manual intraday as-of only |

---

## 7. Rejected alternatives (with reasons)

| Rejected | Reason |
|---|---|
| Forward-fill missing prices | Fabricates returns and volatility; violates point-in-time integrity |
| Zero volatility for short history | Conflates "unknown" with "calm"; biases rankings |
| Single composite volatility score | Level metrics collapse into one component; no incremental value demonstrated |
| Raw mean/std z-score for ranking | Compresses the right tail; robust MAD flags ~2× more extremes |
| Rolling-252 as hidden default | Changes top-decile membership by 28–41%; must be explicit |
| 10-day RV as primary ranking | Noisy (adjacent Spearman 0.939, h=5 0.684) |
| RV120 as a separate ranking | ρ ≈ 0.92 with RV60; redundant |
| Parkinson/GK as separate rankings | ρ ≥ 0.95 with ADR; diagnostics only |
| ATR14 and ATR20 both | ρ ≈ 0.965; keep ATR20 |
| Mixing lookbacks in one percentile | Violates same-metric/same-lookback comparability |
| Using raw timestamps as availability | Timestamps are cache vintages, not release times |
| Including same-day close before market close | Look-ahead bias |
| Penalizing daily confidence for short 5m | Different dimensions; APARINDS/ACUTAAS daily history is full |
| Blanket weekend removal | Official special sessions exist and are valid |
| Blanket zero-volume zero-return | Stale/suspended rows are not genuine zero-vol observations |

---

## Appendix A — Example 218-stock ranking table (truncated, 2026-12-16)

Top 10 by absolute RV20. All values are illustrative outputs from the audit.

| # | Symbol | Close | RV20% | RV60% | ATR20% | ADR20% | IV-RV20% | p20 | p60 | Expansion | Down vol 60 | Daily conf | Intraday conf |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|
| 1 | APLAPOLLO | 1589.7 | 100.79 | 63.88 | 5.54 | 4.12 | 43.71 | 0.996 | 0.989 | 0.62 | 58.97 | high | high |
| 2 | SWIGGY | 219.3 | 70.60 | 65.19 | 5.06 | 5.86 | 41.71 | 0.916 | 0.972 | 1.91 | 51.08 | high | high |
| 3 | PATANJALI | 330.0 | 68.55 | 52.64 | 4.58 | 3.89 | 43.60 | 0.938 | 0.903 | 2.29 | 42.85 | high | high |
| 4 | PIIND | 1312.0 | 66.22 | 63.43 | 4.39 | 3.57 | 35.93 | 0.984 | 1.000 | 1.79 | 60.23 | high | high |
| 5 | DATAPATTNS | 5049.0 | 53.86 | 49.20 | 4.01 | 4.16 | 34.26 | 0.724 | 0.566 | 1.26 | 26.54 | high | high |
| 6 | MAHABANK | 94.8 | 49.77 | 42.78 | 4.41 | 4.03 | 32.14 | 0.865 | 0.766 | 1.53 | 30.55 | high | high |
| 7 | CROMPTON | 204.6 | 48.29 | 40.21 | 3.68 | 3.47 | 33.35 | 0.968 | 0.960 | 1.26 | 29.85 | high | high |
| 8 | PRESTIGE | 1736.7 | 45.87 | 39.23 | 3.65 | 3.53 | 33.06 | 0.826 | 0.605 | 0.97 | 22.27 | high | high |
| 9 | TATAELXSI | 3658.6 | 45.84 | 39.12 | 4.09 | 3.77 | 28.65 | 0.865 | 0.812 | 1.08 | 23.93 | high | high |
| 10 | CUB | 195.2 | 45.50 | 42.59 | 5.17 | 4.41 | 35.68 | 0.911 | 0.949 | 0.99 | 32.15 | high | high |

Top 10 by own-history relative percentile (RV20, `m ≥ 120`):

| # | Symbol | RV20% | Absolute rank | p20 | m20 | Confidence |
|---:|---|---:|---:|---:|---:|---|
| 1 | APLAPOLLO | 100.79 | 1 | 0.996 | 1233 | high |
| 2 | PIIND | 66.22 | 4 | 0.984 | 1233 | high |
| 3 | HCLTECH | 43.83 | 13 | 0.983 | 1233 | high |
| 4 | DABUR | 35.71 | 42 | 0.973 | 1233 | high |
| 5 | CROMPTON | 48.29 | 7 | 0.968 | 1233 | high |
| 6 | HEROMOTOCO | 39.02 | 26 | 0.965 | 1233 | high |
| 7 | ICICIBANK | 30.93 | 73 | 0.963 | 1233 | high |
| 8 | TCS | 36.41 | 39 | 0.959 | 1233 | high |
| 9 | PATANJALI | 68.55 | 3 | 0.938 | 1233 | high |
| 10 | BRITANNIA | 30.55 | 79 | 0.929 | 1233 | high |

Note how HCLTECH, DABUR, ICICIBANK, TCS and BRITANNIA appear in the relative top
10 while sitting at absolute ranks 13–79. That is the intended separation.

## Appendix B — Example individual stock profile payload

`GET /api/volatility/profile?symbol=APLAPOLLO&date=2026-12-16`

```json
{
  "symbol": "APLAPOLLO",
  "as_of": "2026-12-16",
  "close": 1589.7,
  "status": "ok",
  "history": {
    "daily_sessions": 1255,
    "first_daily_date": "2021-11-29",
    "last_daily_date": "2026-12-16",
    "five_m_sessions": 1226,
    "daily_confidence": "high",
    "intraday_confidence": "high"
  },
  "metrics": {
    "rv20": 100.79,
    "rv60": 63.88,
    "rv252": 41.11,
    "atr20_pct": 5.54,
    "adr20_pct": 4.12,
    "iv_rv20": 43.71,
    "iv_first_hour_share": 0.388,
    "downside_vol60": 58.97,
    "upside_vol60": 27.02,
    "semivol_ratio60": 2.18,
    "gap_abs20": 1.86,
    "range_expansion_5_60": 0.62,
    "rv5_rv20": 0.105,
    "absret_autocorr60": 0.299
  },
  "percentiles": {
    "rv20": {"p": 0.996, "m": 1233, "confidence": "high", "window": "expanding"},
    "rv60": {"p": 0.989, "m": 1193, "confidence": "high", "window": "expanding"},
    "atr20_pct": {"p": null, "m": 0, "confidence": "none", "reason": "not yet stored"},
    "iv_rv20": {"p": null, "m": 0, "confidence": "none", "reason": "intraday percentile pending"}
  },
  "ranks": {
    "absolute_rv20": {"rank": 1, "of": 218, "percentile": 1.0},
    "relative_rv20": {"rank": 1, "of": 218, "percentile": 0.996},
    "absolute_rv60": {"rank": 3, "of": 218, "percentile": 0.99},
    "relative_rv60": {"rank": 2, "of": 218, "percentile": 0.989}
  },
  "flags": ["downside_dominated", "volatility_contracting"]
}
```

Fields that are `null` are genuinely unavailable and carry a reason; they are never
reported as `0`. The `flags` are descriptive, not signals.

## Appendix C — Corporate-action demonstration

Unadjusted vs back-adjusted RV20 and own-history percentile:

| Symbol | Ex-date | Factor | Raw RV20% | Adjusted RV20% | Raw p20 | Adjusted p20 |
|---|---|---:|---:|---:|---:|---:|
| GPIL | 2024-01-01 | 4.99 | 563.5 | 33.7 | 1.000 | 0.386 |
| CGCL | 2024-01-01 | 4.03 | 490.1 | 21.3 | 1.000 | 0.376 |
| MOTILALOFS | 2022-01-03 | 3.98 | 492.5 | 26.4 | 1.000 | 0.000 |
| HEGAM | 2026-09-07 | 2.80 | 351.1 | 38.9 | 1.000 | 0.474 |
| VEDL | 2026-04-30 | 2.67 | 371.8 | 39.0 | 1.000 | 0.621 |
| SIEMENS | 2022-10-24 | 1.69 | 190.9 | 25.9 | 0.902 | 0.298 |
| PAYTM | 2024-02-02 | 1.25 | 116.0 | 30.3 | 1.000 | 0.113 |

**Method to implement:**

1. Obtain verified split/bonus/rights factors with ex-dates from an authoritative
   source; store in `corporate_actions.json` with source and verification status.
2. Build a cumulative adjustment factor per symbol: for each date `t`, multiply by
   `1/f` for every action with ex-date after `t`.
3. Apply to O/H/L/C for returns and any cross-day metric (RV, ATR true range,
   gaps, semi-vol).
4. Keep raw OHLC for price display and same-day range analytics; same-day ratios
   are invariant to a split.
5. If an action is missing or unverified, mark the affected metric window
   `unavailable` rather than emit a distorted value.
6. Validate with a return-jump test: any |log return| above a threshold without a
   known action is a data-quality flag, not a volatility event.

This directly prevents a 5:1 split from appearing as a −80% return and inflating
20-day realized volatility by an order of magnitude.

## Appendix D — Concrete absolute vs relative rank example

**RELIANCE, RV60, 2026-12-16**

| Measure | Value | Interpretation |
|---|---:|---|
| RV60 | 30.91% | Medium absolute volatility |
| Absolute rank | 0.369 (37th percentile) | Middle of the 218-stock universe |
| Own-history percentile | 0.939 (94th) | Near the top of its own 60-day RV history |
| Prior observations `m` | 1,193 | High confidence |

Why they differ: the absolute rank compares RELIANCE's 30.91% with the whole
universe, which contains many structurally more volatile small and mid caps. The
own-history percentile compares 30.91% only with RELIANCE's own past 60-day RV
observations, which are typically lower. A 31% RV is unremarkable versus the
universe but unusually high for RELIANCE itself.

The same divergence appears at 20 days in the opposite direction:

| Symbol | RV20 | Absolute rank | Own-history p20 | Why |
|---|---:|---:|---:|---|
| OLAELEC | 78.20 | 0.994 | 0.870 | High absolute, but its own history is also high |
| HCLTECH | 43.83 | 0.919 | 0.983 | High absolute and near its own record |
| TCS | 36.41 | 0.796 | 0.959 | Mid-pack absolute, elevated for itself |
| DABUR | 35.71 | 0.779 | 0.973 | Mid-pack absolute, elevated for itself |
| RELIANCE | 21.08 | 0.164 | 0.557 | Recently calm in absolute terms, normal for itself |

This is why the feature reports both ranks and never substitutes one for the other.

## Appendix E — Default configuration (proposed)

```python
VolConfig(
    annualization_days=252,
    intraday_bars_per_day=75,
    rv_windows=(20, 60, 252),
    range_window=20,
    intraday_window=20,
    percentile_window="expanding",      # or "rolling_252"
    percentile_min_display_m=60,
    percentile_min_rank_m=120,
    percentile_high_confidence_m=250,
    confidence_thresholds=(20, 60, 120, 250),
    partial_session_policy="exclude",
    zero_volume_policy="exclude_flat",
    special_session_min_bar_ratio=0.80,
    corporate_action_source=None,       # unresolved; required for production
    universe="fno_218",
    as_of_cap="2026-12-16",             # approved completed-session cutover
)
```

---

## Approval checklist

Before implementation begins, please confirm:

1. The six-part methodology and the metric set in §2.7.
2. No composite score in v1.
3. Expanding percentile default, with rolling-252 as a labelled option.
4. Confidence thresholds and the separate daily/intraday dimensions.
5. Corporate-action source and the "mark unavailable rather than guess" policy.
6. 2026-12-16 as the completed-session cutoff and 2026-12-17 exclusion.
7. The eight independent ranking views and the two example outputs.
8. Any of the eight unresolved decisions in §6.4.

No production modules will be created or modified until this package is approved.
