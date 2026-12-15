# 2026-12-15 — long and short dry run

**Session:** 2026-12-15, completed (5m cache through 15:25 IST).
**Source:** `data/bars` (cache), not the training zip (which ends 2026-12-11).
**Cost assumption:** 10 bps round trip; `net_r = gross_r − 0.0010 / (risk / entry)`.

## Provenance

| | Long | Short |
|---|---|---|
| Model | `data/vishal/orh_pb_output/model.pkl` | `data/vishal/orh_pb_output_short/model.pkl` |
| Model sha256 (first 16) | `57351552c00ea224…` | `ea2fd20d11ea460e…` |
| Events used for training | 7,921 | 10,625 |
| Test rows (2025+) | 3,701 | 4,733 |
| Test AUC | 0.520 | 0.523 |
| Test net R | −0.208R | −0.182R |
| Config | `run_v7_config.json` | `run_short_v1_config.json` |

Pipeline sha256: `4b603c971a1e467a…`. History was replayed from 2026-12-14 before
scoring today (1 long event, 21 short events), so the stock-personality features
are current.

## Long

**1 setup.**

| Symbol | Trigger | Proba | Entry | Stop | Risk | Gross | Net | Exit |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| MPHASIS | 11:20 | 0.325 | 2,525.60 | 2,508.00 | 0.73% | −0.40R | **−0.54R** | TIME_BARRIER_NEGATIVE |

- Model's best and only pick: MPHASIS at p=0.325, net −0.54R.
- All long setups: mean gross −0.40R, mean net −0.54R, wins 0/1.
- Random-pick baseline is the same single setup.
- Cross-checked with `probe_day.py MPHASIS 2026-12-15`: same 11:20 trigger,
  entry 2,525.60, stop 2,508.00.

## Short

**16 setups.** Prices below are real short-side prices; the detector runs on the
mirrored session.

| # | Symbol | Trigger | Proba | Trigger close | Entry | Stop | Risk | Gross | Net | Exit |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | POWERGRID | 10:35 | 0.817 | 264.30 | 264.30 | 264.95 | 0.24% | −1.00R | −1.42R | STOP_HIT |
| 2 | COCHINSHIP | 10:05 | 0.738 | 1,102.80 | 1,102.50 | 1,105.00 | 0.22% | −1.00R | −1.45R | STOP_HIT |
| 3 | IDFCFIRSTB | 10:20 | 0.605 | 82.33 | 82.36 | 82.64 | 0.34% | −1.00R | −1.30R | STOP_HIT |
| 4 | INDUSINDBK | 12:10 | 0.584 | 970.00 | 970.00 | 971.95 | 0.19% | −1.00R | −1.53R | STOP_HIT |
| 5 | PREMIERENE | 10:30 | 0.538 | 786.15 | 786.15 | 788.40 | 0.28% | −1.00R | −1.37R | STOP_HIT |
| 6 | GODFRYPHLP | 10:55 | 0.508 | 1,693.40 | 1,694.20 | 1,700.00 | 0.34% | −1.00R | −1.30R | STOP_HIT |
| 7 | ACUTAAS | 12:05 | 0.495 | 4,198.00 | 4,196.00 | 4,217.40 | 0.50% | −1.00R | −1.21R | STOP_HIT |
| 8 | RADICO | 10:35 | 0.455 | 4,496.80 | 4,496.60 | 4,525.00 | 0.61% | +2.00R | +1.83R | TARGET_HIT |
| 9 | BSE | 10:50 | 0.442 | 4,060.00 | 4,060.20 | 4,079.70 | 0.47% | +0.40R | +0.19R | TIME_BARRIER_POSITIVE |
| 10 | KOTAKBANK | 11:35 | 0.435 | 515.25 | 515.30 | 516.85 | 0.29% | +0.19R | −0.15R | TIME_BARRIER_POSITIVE |
| 11 | RVNL | 10:40 | 0.424 | 182.90 | 182.95 | 183.59 | 0.35% | −1.00R | −1.29R | STOP_HIT |
| 12 | VMM | 11:10 | 0.392 | 79.85 | 79.83 | 80.53 | 0.83% | +0.44R | +0.32R | TIME_BARRIER_POSITIVE |
| 13 | ALKEM | 11:35 | 0.355 | 5,155.00 | 5,155.00 | 5,165.50 | 0.20% | −1.00R | −1.51R | STOP_HIT |
| 14 | SYRMA | 11:05 | 0.310 | 1,616.90 | 1,616.50 | 1,631.00 | 0.86% | +0.37R | +0.25R | TIME_BARRIER_POSITIVE |
| 15 | BANDHANBNK | 10:55 | 0.260 | 153.81 | 153.81 | 155.42 | 1.01% | −1.00R | −1.10R | STOP_HIT |
| 16 | KFINTECH | 10:50 | 0.197 | 989.10 | 989.10 | 998.00 | 0.87% | +0.48R | +0.36R | TIME_BARRIER_POSITIVE |

### Short summary

- **All 16:** mean gross **−0.38R**, mean net **−0.67R**, gross wins **6/16**.
- **Model top 5** (POWERGRID, COCHINSHIP, IDFCFIRSTB, INDUSINDBK, PREMIERENE):
  all five stopped out. Mean **−1.00R gross / −1.41R net**.
- **Model bottom 11:** six winners (including the only +2R, RADICO); mean
  **−0.10R gross / −0.33R net**.
- Model's best pick: **POWERGRID p=0.817 → STOP_HIT, −1.42R net**.
- First-by-time baseline: COCHINSHIP, −1.00R gross.
- The only target hit, RADICO +2R, was ranked **8th of 16** by the model.
- Cross-checked with `probe_day.py` on POWERGRID and RADICO: same triggers,
  entries and stops as the dry run.

## Reading this

- **Both sides lost today.** Long had one setup at −0.54R net. Short produced
  volume (16 setups) but still averaged −0.67R net after costs.
- **The short model's ranking was inverted today.** It put all five worst
  outcomes at the top and all six winners below them. That is one session, but
  it is consistent with the test AUC of 0.523 — there is still no demonstrated
  selection power.
- **Short setups are plentiful** (16 versus 1 long), matching the training
  frequency (9.3/day versus 7.1/day). More signals did not mean positive
  expectancy.
- **This is not forward evidence.** 2026-12-15 is already inside the cache and
  has been looked at. The only clean forward test remains the frozen rally-v1
  journal, which had 0 signals today.
- **Data-source caveat:** today's signals come from the 5m cache, while training
  used the zip. Cache-vs-zip differences can change micro flag structure and
  therefore the event set. Spot checks matched, but event-by-event comparison
  with the training store is not exact.

Files: `data/vishal/research/dry_run_today.py` (now supports `short`),
`data/vishal/orh_pb_output/`, `data/vishal/orh_pb_output_short/`.
