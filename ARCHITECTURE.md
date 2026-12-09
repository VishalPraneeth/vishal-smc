# Market Lab — Architecture

A single-user NSE dashboard that runs on your own computer and opens at
`http://localhost:8810`. It has no database, no cloud service, no login and no
build step for the Python side: a small HTTP server serves five HTML files and a
set of JSON APIs, while background Python threads keep the market state warm.

This document describes how the pieces fit together, where data comes from,
what runs on a timer, where state lives, and how to extend it.

---

## 1. Design goals and constraints

- **Single user, local first.** One person, one machine, one browser. The
  server binds to loopback only and keeps everything in memory or in files under
  `data/`.
- **Useful when NSE is unavailable.** NSE's public endpoints can block an IP
  (HTTP 403 / redirect to `www.nseindia.in`). The app must keep working from
  cached files and Yahoo Finance, clearly marking delayed data.
- **No heavyweight stack.** Python 3.10+, `numpy`, `pandas`, `tzdata`, the
  standard-library HTTP server, and plain browser JavaScript. No React/Vue, no
  database, no message queue.
- **Polite scraping.** Requests are spaced out, cached, and stopped when a
  provider says "too many requests" or blocks the IP.
- **Phone and desktop from the same files.** A tabbed shell adapts navigation
  and page layout to the screen; pages keep their own state when hidden.

---

## 2. System at a glance

```text
┌──────────────────────────────────────────── Browser ────────────────────────────────────────────┐
│ web/index.html — the shell                                                                      │
│   sidebar / icon rail / mobile top bar + bottom tabs · hash router · lazy part mounting         │
│   ┌───────────────────────┐   ┌───────────────────────┐   ┌───────────────────────┐             │
│   │ smart.html             │   │ sector.html            │   │ lab.html            │             │
│   │ Smart Money tape       │   │ Sector Map + drilldown │   │ Swing Lab           │             │
│   │ (shadow root)          │   │ (shadow root)          │   │ (shadow root)       │             │
│   └───────────┬───────────┘   └───────────┬───────────┘   └───────────┬───────────┘             │
└───────────────┼───────────────────────────┼───────────────────────────┼─────────────────────────┘
                │  JSON over HTTP (localhost:8810)                        │
┌───────────────▼───────────────────────────▼───────────────────────────▼──────────────────────────┐
│ app.py — ThreadingHTTPServer                                                                     │
│   static files from web/ · /api/* view models · cache · start/stop of background engines         │
└───────┬───────────────────┬────────────────────┬────────────────────┬────────────────────────────┘
        │                   │                    │                    │
┌───────▼────────┐  ┌───────▼─────────┐  ┌───────▼─────────┐  ┌───────▼──────────┐
│ sm/feed.py     │  │ sx/live.py      │  │ sx/universe.py  │  │ lab/ engines     │
│ Smart Money    │  │ sector live     │  │ Nifty 500 +     │  │ backtests, live  │
│ tape + charts  │  │ state + replay  │  │ classification  │  │ trades, journal  │
└───────┬────────┘  └───────┬─────────┘  └───────┬─────────┘  └───────┬──────────┘
        │                   │                    │                    │
        └───────────────────┴──────────┬─────────┴────────────────────┘
                                       │
                     ┌─────────────────▼─────────────────┐
                     │ data/ (JSON + pandas pickles)     │
                     │ in-memory state (dicts,DataFrames)│
                     └─────────────────┬─────────────────┘
                                       │
        ┌──────────────────────────────┼──────────────────────────────┐
        │                              │                              │
   NSE public endpoints          Yahoo Finance                 Free news feeds
   (quotes, lists, filings)      (spark, candles, daily)      (Google/RBI/SEBI RSS)
```

The critical split is **request handling** (`app.py`, stateless and fast) versus
**data engines** (background daemon threads that own the state). The browser
never triggers a full market download; it reads the latest snapshot.

---

## 3. Runtime topology and startup

`python -u app.py` (via `run.bat` / `run.sh`) does the following:

1. Loads the Nifty 500 list from the cached file or NSE's archive.
2. Loads `data/classification.json` if present.
3. Starts the background engines as daemon threads:
   - `sm.feed.run` — Smart Money tape.
   - `sx.live.run` — sector/index live state and replay snapshots.
   - `lab.live.run` — intraday trades, paper journal, bar extension.
   - `lab.swing_live.run` — swing scan and summary.
   - a slow universe loop — classification and daily history, refreshed hourly
     (individual stocks only refresh weekly).
   - a multi-source news warmer — sector headlines every 10 minutes while the
     session is active, every 30 minutes otherwise (Google News, RBI and SEBI
     are enabled by default).
4. Starts `ThreadingHTTPServer` on `127.0.0.1:8810`.

All live engines gate their price work on `sx.market.is_active()`: the
09:15–15:30 session plus a 15-minute buffer on each side (09:00–15:45 IST,
trading days only). Outside that window they keep the last close in memory and
make no NSE/Yahoo price calls, apart from filling an empty state on a cold start
and refreshing the F&O list / sector members once a day.

One OS process, many daemon threads. The workload is mostly network I/O and
pandas work, so threads are adequate; there is no multiprocessing and no worker
queue. Shared dictionaries are read/written with locks only where a partial
write would corrupt a response (`sm.feed.STATE`, `sx.live.S`).

There is no persistence of live state across restarts. On boot, engines restore
what they can from `data/` (F&O universe, classification, daily bars, previous
replay files) and fetch the rest.

---

## 4. Frontend architecture

### 4.1 The shell (`web/index.html`)

The shell is not a framework. It is ~250 lines of HTML/CSS/JS that provide:

- **Navigation**
  - Desktop ≥1024 px: 216 px sidebar; a hamburger collapses it to a 68 px icon
    rail and expands it back. The choice is saved in
    `localStorage["smc.nav"]` and applied before the first paint.
  - Tablet 768–1023 px: 68 px icon rail.
  - Phone <768 px: sticky top bar (page name, IST clock, market pill) and bottom
    tabs with safe-area padding.
- **Routing** — hash routes, no server-side routes:

  | Route | Page |
  |---|---|
  | `#/smart` (default) | Smart Money |
  | `#/sectors` | Sector Map horizon |
  | `#/sectors/<Sector>` | one sector |
  | `#/sectors/stock/<SYMBOL>` | one stock |
  | `#/lab` | Swing Lab |

  Legacy links `#/sector/Bank` and `#/stock/RELIANCE` are rewritten with
  `history.replaceState` to `#/sectors/Bank` and `#/sectors/stock/RELIANCE`.
  Unknown hashes fall back to `#/smart`.
- **Lazy mounting** — a part is fetched and mounted the first time its route is
  visited, then kept hidden in the DOM. Returning to it restores search text,
  scroll position and open chart state.
- **Lifecycle** — each part registers:

  ```js
  window.__parts.smart   = { show, hide, route? }
  window.__parts.sectors = { show, hide, route  }
  window.__parts.lab     = { show, hide }
  ```

  The shell calls `hide()` on the outgoing part and `show()` on the incoming
  one. Every part also keeps an `ACTIVE` flag; all timers and animation loops
  check it, so a hidden page makes no API calls. `show()` performs one immediate
  refresh, then normal polling resumes.
- **Market chrome** — the shell polls `/api/market` every 30 seconds while the
  session is active (once a minute otherwise) for the open/closed dot, publishes
  the result as `window.MKT = {open, active}` and fires a `market` event when it
  changes. Parts read `window.MKT.active` to pick their fast or closed cadence.
  An IST clock renders from the browser clock.
- **Scroll memory** — the shell stores `window.scrollY` per page before hiding
  it and restores it on return.

### 4.2 Shadow-DOM part mounting

Each part (`smart.html`, `sector.html`, `lab.html`) is a complete standalone
page. The shell mounts it as follows:

1. Fetch the HTML and parse it with `DOMParser`.
2. Attach a shadow root to the host (`#smart-host`, `#sector-host`, `#lab-host`).
3. Inject the shared compiled Tailwind bundle `web/tw.css`, then the page's own
   `<style>` text. The page CSS is rewritten so `:root` becomes `:host` and
   `html,body{...}` becomes `:host{display:block;...}`.
4. Extract the page's single inline `<script>` block and execute it inside a
   `new Function`, passing a Proxy of `document` that scopes
   `getElementById`, `querySelector` and `querySelectorAll` to the part's shadow
   root.

Two consequences for extension work:

- **One inline script per part.** Each `<script>` is executed in its own function
  scope, so top-level `const`/`let` from one script block are not visible to
  another. Keep each part's code in one block.
- **All DOM lookups must go through the scoped `document`.** A part sees its own
  shadow root, not the other pages.

Parts can still use `window`, `location`, `history`, `fetch`, `devicePixelRatio`
and global libraries normally. Cross-part calls use the deliberately exposed
globals (`window.go`, `window.openChart`, `window.labShow`, `window.__parts`).

### 4.3 Page map and polling

| Part | File | Main APIs | Refresh |
|---|---|---|---|
| Smart Money | `web/smart.html` | `/api/sm/live` (light 4 s, full paths 30 s), `/api/sm/chart`, `/api/sm/quote`, `/api/lab/trades`, `/api/research` | 4 s tape active / 60 s closed; 3 s live candle / 60 s closed; 60 s chart table / 300 s closed; on demand for research |
| Sector Map | `web/sector.html` | `/api/horizon`, `/api/sector`, `/api/stock`, `/api/tick`, `/api/chart`, `/api/search`, `/api/research` | 1 s `/api/tick` active / 60 s closed for on-screen symbols; 30 s full reload / 300 s closed; 3 s chart candle / 60 s closed; replay is client-side |
| Swing Lab | `web/lab.html` | `/api/lab/swing`, `/api/lab/summary`, `/api/lab/trades`, `/api/lab/journal`, `/api/research` | on mount/show; 30 s live badge active / 300 s closed; charts on demand |
| Market Leaders | `web/leaders.html` | `/api/leaders/state`, `/api/leaders/config`, `/api/leaders/pin`, `/api/leaders/reset`, `/api/leaders/candles`, `/api/leaders/bars` | 4 s state + forming bars active / 30 s closed; full 5 m history every 120 s active; charts on demand |

`/api/market`, `/api/tick` and `/api/sm/live` all include an additive `active`
boolean, so a part can choose its cadence from the same response it already
fetches and also works standalone without the shell.

Rendering technologies:

- **Canvas** — Smart Money ladder/tape, waterfall, beads, sector bubble layout.
- **SVG** — sector horizon scatter, radial sector map, constituent treemap,
  sparklines.
- **lightweight-charts** — candle modals (5 m default for stocks, IST labels;
  FVG layer off by default; Supertrend ATR(14), multiplier default 1.5; floor
  pivots off/daily/weekly, daily by default).
- **Market Leaders grid** — eight independent lightweight-charts panels (4×2 on
  desktop, 2 columns on tablet, 1 on phone), each a plain 5 m candlestick series
  plus a volume histogram and nothing else (no EMA/SMA/RSI/MACD/VWAP/Supertrend/
  Bollinger/order blocks/FVG/structure/liquidity/pivots). Panels share one
  visible time range and a synchronized crosshair but keep independent price
  scales; expand/restore reflows in place without rebuilding the chart.
- **Pivot overlays** — one `Pivots` select in each chart modal. Daily levels use
  the previous completed session; weekly levels use the previous completed
  week. P is a blue solid line, resistance red dashed, support green dashed.
  The right panel lists the five levels with distance from the last price in
  points and percent. Coincident levels are drawn once. Levels are additive
  fields in the chart response and do not change the candle payload.
- **Tailwind utilities** — layout/mobile helpers in `web/tw.css`, built from
  `web/src/tw.css`.

The phone breakpoint (`max-width: 820px` in the compiled bundle) hides the heavy
Smart Money canvas and shows a 218-row mobile list instead. The sector horizon
keeps a readable fixed-width SVG inside a horizontally scrollable wrapper.

---

## 5. Backend modules

### 5.1 `app.py` — HTTP layer and view models

- Serves `web/` as static files (`/`, `/smart.html`, `/sector.html`, `/lab.html`,
  `/leaders.html`, `/tw.css`).
- Dispatches `/api/*` routes to engine functions.
- Builds the response models: `horizon()`, `sector_view()`, `stock_view()`,
  `stock_row()`, `tick()`, `search()`, `chart()`.
- Small TTL cache `_C` for expensive aggregates (sector series, themes/market
  headlines).
- Houses Yahoo fallbacks used when NSE is blocked:
  - `day_pct`, `hist_last`, `yahoo_day` — today's move from today's partial
    daily bar.
  - `sector_move`, `nifty_move` — NSE live index → Yahoo spark → daily bar →
    median of members.
  - `stock_row` — NSE quote → Yahoo spark → last daily close; adds market value,
    week/month/3-month moves, 50-DMA state, volume ratio.
- `boot()` starts all background threads before the HTTP server begins serving.

### 5.2 `sm/` — Smart Money tape

| Module | Responsibility |
|---|---|
| `sm/feed.py` | F&O universe, Yahoo spark batches, NSE metadata, daily levels, 5-minute bars, SMC reads, snapshot, chart, quote |
| `sm/market.py` | IST clock, holidays, market status, HTTP helpers with NSE cooldown |
| `sm/smc.py` | Structure breaks, order blocks, fair-value gaps, liquidity, chart events |
| `sm/structure.py` | Swings, HH/HL/LH/LL, BOS/CHoCH, support/resistance, ATR, regime |

Key behaviors:

- **Universe is the real derivatives list (~218 stocks), not the Nifty 500.**
  `fno_list()` tries NSE's market-watch API, then `data/fno_meta.json`, then the
  archive CSV `fo_mktlots.csv` (excluding index rows), and only as a last resort
  the 497-stock classification file.
- **Prices** come from Yahoo's batch spark endpoint (20 symbols per call,
  1-minute closes). While `is_active()` is true the loop wakes every 4 s and
  cycles stocks every 12 s (60 s if throttled); outside the session it makes no
  price calls at all and holds the last snapshot.
- **NSE metadata** (official open/high/low/value/free-float) refreshes every
  5 minutes while active; the F&O list refreshes once a day when inactive.
- **Daily levels** (previous day high/low, normal range) load once per day.
- **5-minute bars** are built from the 1-minute closes and fed to `smc.read`.
- `snapshot(paths=False)` omits the minute-by-minute path arrays to keep the
  4-second payload small; a full snapshot with paths is fetched every 30 s.

### 5.3 `sx/` — Sector Map

| Module | Responsibility |
|---|---|
| `sx/live.py` | Live index quotes, Nifty 500 watch, sector members, Yahoo sparks, 5-minute day snapshots for replay |
| `sx/universe.py` | The 20 map sectors, Nifty 500 list, NSE classification, one year of daily bars, stats, sector series |
| `sx/news.py` | Compatibility facade over the top-level `news/` engine (multi-source free RSS, multi-label tags, dedup, 15-minute cache) |
| `sx/smc.py`, `sx/structure.py` | Same chart-structure logic as `sm/`, used for sector/stock chart modals |
| `sx/pivots.py` | Floor pivots (P, R1, R2, S1, S2) from the last completed IST session/week, with per-symbol bar and result caches |
| `sx/market.py` | Same IST/HTTP/cooldown helper as `sm/market.py` |

The sector universe is the 20 hand-curated groups in `sx/universe.py` (IT, Bank,
PSU Bank, Financial Services, Pharma, Healthcare, Auto, FMCG, Metal, Energy,
Realty, Cement, Chemicals, Media, Infra, Defence, Railways, Tourism, Consumer
Durables, Capital Markets). Each maps to an NSE index and to one of six display
groups.

While NSE is blocked, sector moves and constituent prices fall back to Yahoo
daily bars; the UI shows a "delayed" badge where applicable.

#### 5.3.1 `news/` — multi-source free news engine

`sx/news.py` is a thin facade; the implementation is the top-level `news/`
package. It keeps the old public functions and fields while adding multi-source
fetching, normalisation, multi-label classification and deduplication.

| Module | Responsibility |
|---|---|
| `news/engine.py` | Per-query/per-source caching, concurrent fetch, retries, stale fallback, `source_status()`, legacy field mapping |
| `news/sources/` | Common adapter interface + Google News, RBI press/notifications, SEBI, Economic Times, Mint, Business Standard, Moneycontrol, PIB, Upstox and NSE/BSE placeholders |
| `news/normalizer.py` | RSS 2.0 / RDF / Atom parsing, HTML stripping, IST-aware dates, URL canonicalisation, standard article schema |
| `news/classifier.py` | Rule-based multi-label tags and stock/sector relevance from NSE symbols, aliases and sector vocabulary |
| `news/deduplicator.py` | URL, normalised-title, similarity and event-level deduplication with `related_sources` / `coverage_count` |
| `news/cache.py` | Thread-safe TTL cache, per-key locks and per-publisher rate limiter |
| `news/config.py` | Source registry, preserved `QUERY` dictionary, sector vocabulary, tunables and `NEWS_ENABLE_*` flags |

Enabled by default: Google News RSS, RBI press releases, RBI notifications and
SEBI. Publisher feeds (Economic Times, Mint, Business Standard, Moneycontrol,
PIB) are default-off pending terms/availability review. Upstox and NSE/BSE
corporate announcements are documented future integrations, not scrapers.

Every article keeps `time`, `title`, `source`, `link` and `tag` for the existing
cards, and adds `tags`, `symbols`, `sectors`, `published_at`, `fetched_at`,
`relevance_score`, `related_sources` and `coverage_count`. `tag` stays
`RESULTS` / `POLICY` / `NEWS`; `tags` carries the full classification.

Deduplication runs five stages: canonical URL, normalised headline, token
similarity (threshold 87 within 48 hours), same-company/same-event matching
(threshold 74), then canonical selection. Official announcements win; direct
publisher URLs beat Google redirects; Google and the publisher's original count
as one publisher. RapidFuzz is used only if already installed, otherwise a
stdlib `difflib` fallback runs.

Source availability, permission status, environment flags and response examples
are documented in [`docs/news-sources.md`](docs/news-sources.md).

### 5.4 `lab/` — Swing Lab and research

| Module | Responsibility |
|---|---|
| `lab/setup.py` | First-run daily history download + swing backtest + summary |
| `lab/bars.py` | Yahoo 5 m (60 days), 1 h (2 years), 1 d (5 years) bar cache under `data/bars/` |
| `lab/features.py` | Look-ahead-free indicators |
| `lab/strategies.py` | Strategy library (long-defined, mirrored for shorts) |
| `lab/engine.py` | Backtest engine with costs and exits |
| `lab/swing.py` | Multi-day delivery backtest |
| `lab/analyze.py`, `lab/adaptive.py`, `lab/panel.py`, `lab/regime.py` | Cross-sectional tests, rotation, regime filters |
| `lab/report.py` | Builds `data/lab_summary.json` for the Lab panel |
| `lab/live.py` | Live strategy trades for any chart, paper journal, bar extension |
| `lab/swing_live.py` | Swing radar, open positions, summary JSON |
| `lab/research.py` | Plain-language company note from filings/Wikipedia, cached 12 h |

The Lab is intentionally compute-on-your-own-machine: `install.bat` / `install.sh`
runs `python -m lab.setup`, which downloads history and runs the backtests. The
server only reads the resulting summaries/trades.

### 5.5 `leaders/` — Market Leaders watchlist

The Market Leaders page does not rank anything itself. It consumes the existing
`sm.feed` bull/bear ranking and turns it into a stable eight-slot watchlist.

| Module | Responsibility |
|---|---|
| `leaders/watchlist.py` | Pure, thread-safe watchlist engine: config, pins, stability streaks, reconciliation, session roll, JSON persistence |
| `leaders/service.py` | Adapter: reads `sm.feed.STATE`, builds `/api/leaders/*` payloads, freshness, candle/live-bar glue |

Selection rules:

- **Bullish** candidates are the stocks `sm.feed` already flags `bull` (displaced
  above the open), **bearish** the `bear` set (below the open); order is the
  feed's own rank. No second score is computed.
- Bullish and bearish allocations are independent (0–8) with `bull + bear ≤ 8`;
  unused slots render as empty panels. Both counts, the stability threshold
  (1–6, default 2) and the "keep pins next session" flag persist in
  `data/leaders.json` and survive reloads.
- **Pins never move and never leave**, even when the stock drops out of the
  ranking or flips side; a pinned stock counts toward its direction's allocation
  but is retained as a quota exception, and the whole watchlist is still capped
  at eight.
- **Unpinned incumbents** stay while they remain inside their direction's
  allocation. A challenger replaces one only after it has held an allocation
  place for `stability` consecutive evaluations **and** has a strictly better
  rank. Empty slots fill at once without waiting for a streak.
- A **new NSE session** (IST date roll, holidays/session boundaries respected via
  `sm.market`) clears temporary pins, re-picks the watchlist and keeps the saved
  preferences. Pins survive the roll only when persistence is enabled.
- A **cold start** (feed has no stock rows yet) keeps the persisted watchlist
  instead of treating "no ranking" as "empty ranking".

Charts read `sm.feed.candles()` for cached 5 m history (timestamps snapped to
5-minute boundaries, last ~460 bars) and `sm.feed.live_bars()` for the forming
candle rebuilt from the one-minute spark feed the app already polls. No extra
market-data connection or WebSocket is opened. Each slot's LIVE/STALE state uses
the feed age plus the per-symbol quote age (≤180 s); stale quotes are never
labelled LIVE.

### 5.6 `vishal/` — ORH Pullback Breakout

The **Vishal's Strategy Live** screen implements one intraday stock strategy,
`ORH_PB` (Opening Range Hold + Pullback Breakout, 5 m), and integrates it with
the existing Lab/chart surfaces. It never ranks stocks itself: the live universe
is the existing `leaders.service` bull/bear list (top 20 each, de-duplicated),
and the historical universe is either a persisted snapshot or a reconstruction
of the same `sm.feed` formula from bars available at the selection time.

| Module | Responsibility |
|---|---|
| `vishal/config.py` | `ORHConfig` defaults (explicitly *initial assumptions*), exit modes, volume multipliers, experiment definitions E1–E8 |
| `vishal/session.py` | Pure mirrored state machine: opening extreme, impulse, first-hour pullback, volume/body breakout, next-open execution, exits, MFE/MAE, reason codes |
| `vishal/rankings.py` | Point-in-time snapshot save/list/as-of, reconstruction without future bars, de-duplicated top-N selection |
| `vishal/backtest.py` | Intraday adapter over `lab.bars`, cost/slippage conventions, metrics/breakdowns, coverage/limitations, experiments, CLI |
| `vishal/live.py` | Live service over `sm.feed.candles` + `leaders.service`, boundary-aligned cache, session reset, events/trades persistence, chart bridge |
| `vishal/events.py` | Idempotent JSON event log plus `NullNotifier`/`MemoryNotifier` dispatcher seam for future push notifications |

Rules implemented (defaults marked as assumptions in the config):

- Opening reference is the first completed 5 m candle (09:15–09:20 IST): its low
  for a bullish setup, its high for bearish. **NO RETEST**: any later wick at or
  through that extreme invalidates the session. The reference is never reset.
- A directional impulse must be established in the first hour; a controlled
  pullback must also form in the first hour, but the breakout may happen later.
  Impulse size, pullback candle count, retracement and ATR depth are configurable.
- The breakout level is the pullback structure extreme (pullback high for longs,
  pullback low for shorts). A failed breakout candle becomes part of that
  structure and can extend it.
- Breakout requires a completed close beyond the level, the correct body
  direction, and volume **strictly greater** than the 20-bar SMA (default
  1.0×; 1.2×/1.5×/2.0× are configurable). Pivots are context only unless E8.
- Entry is the **next candle's actual open** plus modelled slippage/costs. A
  missing next candle yields `ENTRY_PENDING`/`NO_NEXT_CANDLE`, never a fill.
- Default exit is the existing Supertrend ×2.0 from `lab.features`; ×2.5, fixed
  3/5 candles, ATR trailing, opposite structure and session close are options.
  Stops are checked before exits, gaps fill at the worse open, and the session
  is force-closed at 15:25 IST. No overnight positions or pyramiding.
- Every trade stores return after 3/5 candles, MFE/MAE, exit return, holding
  time, cost breakdown and config version.

Historical selection:

1. Persisted snapshots are stored per timestamp under `data/vishal_rankings/`
   and the latest one **before** the session's selection time (default 09:20) is
   used.
2. If none exists, the ranking is reconstructed with the same formula the live
   feed uses (`from_open`, `disp = from_open / previous-day range`) from 5 m bars
   whose start is strictly before the selection time. The result is labelled
   `reconstructed`, and the backtest says so in its limitations. No bar at or
   after the selection boundary, and never a later session, can enter.
3. `universe=reconstruct_signal` re-checks the ranking at each breakout candle's
   close; `universe=all` deliberately scans every cached F&O symbol for E4.

Live processing consumes the shared `sm.feed` cache only. Completed candles are
filtered with a 5-second grace; a boundary-aligned per-symbol cache and
`FETCH_PER_TICK=12` spread the 40 chart pulls over a candle boundary instead of
refetching everything on each UI poll. Duplicate candles keep the last copy,
event/trade keys are idempotent, and a session change clears all opening-range,
pullback, precompute and pending-entry state. Open simulated trades stay on
screen if a symbol drops out of the current leader list.

`vishal/events.py` persists `OPENING_RANGE_CAPTURED`, `IMPULSE_DETECTED`,
`PULLBACK_DETECTED/CONFIRMED`, `BREAKOUT_CONFIRMED`, `ENTRY_PENDING`,
`ENTRY_EXECUTED`, `EXIT_TRIGGERED`, `TRADE_COMPLETED` and `SETUP_INVALIDATED`.
The dispatcher interface is a no-op in this build; no notification or order is
ever sent.

The chart bridge (`vishal/live.py:trades_for`) reuses the real backtest engine
for the symbol and adds `orh`, `markers` and `lines` to the existing trade
payload, so `web/smart.html` can draw the breakout, entry, exit, opening
extreme, pullback level and initial stop without a second chart or indicator
stack. The same strategy is exposed in the Lab strategy dropdown as `orh_pb`.

Backtesting is honest about its data: Yahoo 5 m history is short (~60 days),
5 m bars are only downloaded when `allow_download`/`download=1`, and missing
symbols, sessions and rankings are reported rather than fabricated. Results are
per-share, after costs, and are a measurement of fixed rules, not a
profitability claim.

---

## 6. Data flows

### 6.1 Smart Money snapshot

```text
Yahoo spark (1 m) ─┐
NSE F&O metadata ──┼─► sm/feed.cycle ─► 5 m bars ─► smc.read ─► STATE.stocks/indices
Daily bars ────────┘                                               │
                                                                   ▼
                            /api/sm/live?paths=0|1  ◄── snapshot(paths)
                                                                   │
                                          smart.html canvas/SVG ◄───┘
```

The tape shows each stock's move from the open, displacement versus a normal
day's range, previous-day levels, liquidity hits and structure. The full path
arrays power the bead trails and the ladder canvas; they are omitted from the
4-second lightweight poll.

### 6.2 Sector Map

```text
NSE index quotes ──┐
Yahoo index spark ─┼─► sx/live.index_value ─► horizon rows ─► bubble scatter
Constituent daily ─┤                              │
NSE classification ┘                              ▼
                                        /api/horizon, /api/sector
                                                  │
NSE/Yahoo stock quotes ─► stock_row ──────────────┼─► heatmap (size = mcap,
                                                  │      colour = today's move)
Free RSS ─► news/ engine ─────────────────────────┴─► news / policy cards
```

Sector detail keeps the existing news/results and government/policy cards; the
constituent heatmap is an additional panel. Stock detail adds a research note,
peer comparison, 52-week range, technical read and chart.

### 6.3 Swing Lab

```text
data/bars/*.pkl ─► features ─► strategies ─► engine ─► trades
                                              │
                                              ├─► swing.py / report.py ─► data/lab_summary.json
                                              ├─► swing_live.py ─► data/swing_summary.json, swing_trades.pkl
                                              └─► live.py ─► paper_journal.json + chart overlays
```

`lab.live` also extends the 5-minute/1-hour/daily history after the close so the
lab keeps working beyond Yahoo's 60-day intraday window. `lab.swing_live` scans
after 16:00 IST and serves the radar and open positions.

### 6.4 Universe and classification

- Nifty 500 membership: NSE archive CSV.
- Four-level classification (macro/sector/industry/basic), PE, market value,
  delivery, 52-week range: NSE public quote endpoint.
- One year of daily bars: Yahoo, stored once per day in
  `data/history/<date>.pkl`.
- The classifier is resumable: it writes every 25 stocks, skips fresh entries for
  a week, and **stops on 403/429/cooldown instead of retrying 497 times**.

---

## 7. API surface

All endpoints are `GET` and return JSON. No authentication.

### Smart Money

| Endpoint | Params | Returns |
|---|---|---|
| `/api/sm/live` | `paths=0\|1` | time, market status, error count, indices, stocks, derived sectors, bull/bear lists |
| `/api/sm/chart` | `sym`, `tf` (`1m`,`5m`,`15m`,`60m`,`1d`) | candles, last/prev, SMC read, `pivots: {daily, weekly}` |
| `/api/sm/quote` | `sym` | last price, timestamp, previous close |

### Sector Map

| Endpoint | Params | Returns |
|---|---|---|
| `/api/status` | — | readiness, progress, classified/history counts, live timestamp |
| `/api/market` | — | `{open, time}` |
| `/api/horizon` | `range=today\|w1\|m1\|m3` | Nifty move, 20 sector rows, groups, climb, themes, news, chart, replay snaps, delayed flag |
| `/api/sector` | `name`, `range` | sector index stats, constituent groups/rows, middle stock, ranks, news |
| `/api/stock` | `sym` | price/quote, stats, peers, sector comparison, news, chart |
| `/api/search` | `q` | sectors and matching stocks |
| `/api/chart` | `sym`, `tf` | candles + SMC read + `pivots: {daily, weekly}` for sector/stock modals |
| `/api/tick` | `syms` (≤150, comma-separated) | live price/% for on-screen symbols, sector moves, Nifty |

### Swing Lab and research

| Endpoint | Params | Returns |
|---|---|---|
| `/api/lab/trades` | `sym`, `tf`, `strat`, `trend`, `exit` | stocks: swing trades, or ORH_PB trades when `strat=orh_pb`; indices: intraday trades (or a note for `tf=1d`) |
| `/api/lab/swing` | — | swing summary, live signals, radar, exits |
| `/api/lab/summary` | — | `data/lab_summary.json` + strategy names |
| `/api/lab/journal` | — | paper-trade journal |
| `/api/research` | `sym`, `fresh=1` | company research note |

### Market Leaders

All six are `GET` (mutations included) to match the server's GET-only handler.

| Endpoint | Params | Returns |
|---|---|---|
| `/api/leaders/state` | — | session, config, 8 slots (dir/idx/sym/pinned/ltp/pct/rank/status/quote_age), counts, ranked totals, market/freshness metadata |
| `/api/leaders/config` | `bull`, `bear`, `stability`, `persist` | applies a new allocation/threshold, reconciles and returns the full state |
| `/api/leaders/pin` | `sym`, `pinned=0\|1` | toggles a pin for a stock already in the watchlist, reconciles, returns state |
| `/api/leaders/reset` | — | clears temporary pins, re-picks, returns state |
| `/api/leaders/candles` | `sym` | plain 5 m OHLCV (≤460 bars) + `session_start`/`session_end`, last/prev, market status |
| `/api/leaders/bars` | `syms` (comma-separated), `since` | current-session 5 m bars rebuilt from the shared spark feed, per symbol |

### Vishal's Strategy Live (`vishal/`)

All are `GET`, read-only, and never place an order.

| Endpoint | Params | Returns |
|---|---|---|
| `/api/vishal/state` | — | market/session, universe counts, section counts, per-symbol setup rows, trades, today's events, config, limitations |
| `/api/vishal/events` | `limit` | persisted idempotent event log for the current session |
| `/api/vishal/config` | — | active `ORHConfig`, exit labels, volume multipliers, experiment definitions |
| `/api/vishal/backtest` | `symbols`, `start`, `end`, `exit`, `universe`, `top`, `max`, `download=0\|1`, `save=0\|1`, `name` | trades, metrics, coverage, IS/OOS split, breakdowns, limitations (stores the report) |
| `/api/vishal/experiments` | `start`, `end`, `max`, `download=0\|1` | baseline + E1–E8 summaries and stored per-experiment reports |
| `/api/vishal/trades` | `sym`, `exit`, `tf`, `start`, `end` | chart-ready ORH trades, markers and opening/pullback/stop lines |

Static: `/`, `/smart.html`, `/sector.html`, `/lab.html`, `/vishal.html`,
`/leaders.html`, `/tw.css`, plus fonts from Google and `lightweight-charts`
from unpkg.

---

## 8. Background loops and cadence

| Engine | Loop | Active (09:00–15:45) | Inactive |
|---|---|---|---|
| `sm.feed` | tape cycle | 4 s loop; stocks 12 s; structure 60 s; NSE metadata 300 s | no price calls; cold-start fill only; F&O list once a day; 60 s idle sleep |
| `sx.live` | sector state | 5 s loop; indices/watch 30 s; members hourly | no price calls; cold-start fill only; members once a day; 60 s idle sleep |
| `sx.universe` slow loop | classification + history | hourly check; stocks refresh weekly; history builds once/day | same |
| `lab.live` | paper tick / history | 60 s; paper tick 09:15–15:35; history extension after 16:00 | 300 s |
| `lab.swing_live` | swing scan | 300 s loop; scan after 16:00 | 900 s |
| news warmer | sector headlines | every 600 s | every 1800 s |
| shell | market clock/pill | `/api/market` every 30 s | every 60 s |
| leaders (client) | state + forming bars | 4 s while the session is active | 30 s |
| `vishal.live` | ORH_PB state machine | 20 s tick; up to 12 symbol chart pulls per 5 m boundary | 120 s |

Market Leaders has no background thread of its own: the browser polls the
read-only endpoints, and each request reconciles at most once per new
`sm.feed` cycle, so it never blocks or duplicates the ranking loop.

"Active" is `sx.market.is_active()`: the 09:15–15:30 session plus a 15-minute
buffer on each side (09:00–15:45 IST, trading days only). `is_open()` remains
the strict 09:15–15:30 session used for labels. Market status comes from
`sx/market.py` (IST, weekdays, holiday file). While inactive, engines keep the
last close in memory and only fill empty state on a cold start (retried every
5 minutes).

---

## 9. State and storage

### 9.1 In-memory state

| Owner | State | Protection |
|---|---|---|
| `sm.feed` | `STATE` (stocks, indices, meta, daily levels, industry map, paths, errors) | `LOCK` around snapshot/update |
| `sx.live` | `S` (indices, Nifty 500 watch, members, sparks, focus list, day replay, errors) | single-writer thread; readers copy values |
| `sx.universe` | `U` (`list`, `cls`, `hist`, `progress`) | written by the slow loop, read by views |
| `app` | `_C` TTL cache | request threads |
| `lab.*` | summary/trade caches | rebuilt periodically |
| `leaders.service` | watchlist (config/slots/pins/streaks/session) | `Watchlist.lock`; one reconcile per feed cycle |
| `vishal.live` | session state, rows, simulated trades, precompute/row/candle caches | module `LOCK`; idempotent trade/event keys |

Live state is intentionally memory-first. A restart loses the last few minutes
until the engines refill, but all durable data is on disk.

### 9.2 Files under `data/`

| Path | Contents |
|---|---|
| `classification.json` | Nifty 500 four-level classification, PE, market value, delivery, 52-week range, fetch time |
| `fno_meta.json` | F&O universe + NSE metadata cache (~218 stocks) |
| `holidays.json` | NSE trading holidays (weekly refresh) |
| `history/<date>.pkl` | One year of daily bars for the universe, one file per build day |
| `days/<date>.json` | 5-minute replay snapshots for the Sector Map |
| `bars/1d/*.pkl`, `bars/5m/*.pkl`, `bars/60m/*.pkl` | Lab bar cache (created on demand / by setup) |
| `swing_trades.pkl` | Swing backtest trade log |
| `swing_summary.json` | Swing radar / live summary |
| `lab_summary.json` | Strategy Lab report (built by `python -m lab.report`) |
| `paper_journal.json` | Paper-trade journal |
| `research/*.json` | Per-stock research notes (12 h cache) |
| `leaders.json` | Market Leaders config, eight-slot watchlist, pins, streaks, session date (gitignored) |
| `vishal/state.json`, `vishal/trades.json` | Last ORH_PB live snapshot and simulated trade ledger (gitignored) |
| `vishal/history/<session>.json` | Archived ORH_PB rows and trades when the session rolls |
| `vishal/events.json` | Idempotent ORH_PB event log (the notification seam) |
| `vishal/backtests/*.json` | Stored baseline/experiment reports and `latest.json` |
| `vishal_rankings/*.json` | Timestamped leader snapshots for point-in-time historical selection |

The working tree also has `docs/` screenshots and the Tailwind source/build
files (`web/src/tw.css`, `web/tw.css`, `package.json`, `tailwind.config.js`).

### 9.3 Browser storage

Only one preference is stored: `localStorage["smc.nav"]` = `"1"` when the
desktop sidebar is collapsed. Everything else is ephemeral page state held in
the live DOM.

---

## 10. Resilience and failure handling

| Failure | Behavior |
|---|---|
| NSE IP block (403/429/redirect) | `market.py` sets a 15-minute cooldown and stops asking. Classification stops cleanly. UI uses cached files/Yahoo and marks data delayed. |
| Yahoo 429 | `spark()` sets `slow_until` (2 minutes for `sx`, similar for `sm`) and skips fast refreshes; polling slows. |
| Yahoo missing an index | Sector move falls back to the median of its members' daily moves; last level falls back to the cached daily close. |
| NSE metadata missing at boot | `fno_list()` falls back to `data/fno_meta.json` → archive CSV → classification keys. The app still shows ~218 stocks. |
| Market closed (or weekend/holiday) | `is_active()` is false: engines make no price calls, keep the last close, and only do daily maintenance; browser polls fall back to 60 s; the UI shows "Market closed". |
| Cold start with no network | Cached JSON/pickles still serve Smart Money names, classification, news and lab summaries; live prices appear when requests succeed. |
| One part misbehaves | Parts are isolated in shadow roots and their own script scope; the shell shows a boot error only if the part cannot be mounted. |
| Hidden page | `ACTIVE=false` gates all intervals and animation loops; no API traffic from that page. |

Known operational caveat: Windows allows duplicate binds in some configurations.
Run exactly one `app.py`; two instances would double NSE/Yahoo polling.

---

## 11. Security and deployment

- The server binds to **127.0.0.1 only**. There is no authentication, CSRF
  protection, TLS or rate limiting, by design for a single local user.
- To use it from a phone or another network, put it behind a VPN or an
  authenticated reverse proxy/tunnel. Do not expose port 8810 directly to the
  internet.
- Install once with `install.bat` (Windows) or `bash install.sh` (Mac/Linux):
  creates `.venv`, installs `numpy`, `pandas`, `tzdata`, downloads history and
  runs the swing setup.
- Run with `run.bat` / `run.sh`, then open `http://localhost:8810`.
- Tailwind is only needed when editing classes:
  `npm install && npm run build:css` (rebuilds `web/tw.css`).
- `app.py` serves files directly from `web/`; frontend changes need a hard
  refresh, not a server restart. Python changes need a restart.

---

## 12. Extension guide

### Add a page
1. Add the route to `NAV`, `URLS`, `HOSTS` and `pageOf()` in `web/index.html`.
2. Add a host `<div class="host" id="...">`.
3. Create `web/<page>.html` as a standalone page with one inline script.
4. Register `window.__parts.<name> = { show, hide }` inside it and gate timers
   with an `ACTIVE` flag.
5. Add an API route in `app.py` and a view function.

### Add an API
Add an `if u.path == "/api/..."` branch in `Handler.do_GET`, parse parameters,
call a view/engine function, and return `send_json(...)`. Use `cached()` for
expensive aggregates and keep the response payload small.

### Add or change a sector
Edit `sx/universe.py`:
- `SECTORS` entry: name, NSE index, display group, and membership rule
  (`sector`, `industry`, `basic`, `symbols`, or `not_basic`).
- `GROUPS` if a new display group is needed.
- `YAHOO` mapping for the index spark, if Yahoo carries it.

Then restart; the horizon, ranks and heatmap pick it up automatically.

### Add a strategy
Add the function to `lab/strategies.py` (signals at bar *i*, acted on at the
next open), then re-run `python -m lab.report` (and the swing scan if it belongs
to the swing system).

ORH_PB is deliberately not a `lab/strategies.py` function: it needs a session
state machine, completed-candle confirmation and next-open fills. Extend it in
`vishal/session.py` and keep its config in `vishal/config.py`; the Lab chart
selector picks it up through the `orh_pb` branch in `/api/lab/trades`.

### Change data sources
All HTTP goes through `sx/market.py` / `sm/market.py` (`get`, `get_json`) so the
cooldown and user-agent behavior stay consistent. Add caching and polite delays
for any new provider.

---

## 13. Known limitations and technical debt

- **Not tick data.** Yahoo spark is 2–3 seconds behind and sometimes delayed
  further; NSE's official feed is used only when reachable.
- **Survivorship bias.** Historical tests apply today's Nifty 500 membership to
  the past. This flatters every backtest; the UI says so.
- **Two near-duplicate helper trees.** `sm/market.py` and `sx/market.py`, and
  `sm/smc.py`/`sx/smc.py`, contain parallel implementations. They must be kept
  in sync manually.
- **Two dispatch branches for `/api/lab/trades`.** Stocks are served by the swing
  engine, indices by the intraday engine; the dispatch is split across two `if`
  blocks and could be consolidated.
- **In-memory live state** is lost on restart; engines rehydrate from disk/network.
- **Single process / GIL.** Heavy pandas work in one engine can briefly delay
  request threads; it is fine for one user but not for many.
- **No automated test suite in the repo.** Validation is manual/browser-based.
- **No pagination.** The UI is sized for ~218 F&O stocks and 20 sectors.
- **No multi-user or auth model.** See the deployment warning above.

---

## 14. File map

```text
.
├─ app.py                  HTTP server, routes, view models, fallbacks, boot
├─ run.bat / run.sh        start the server
├─ install.bat / install.sh first-time setup (venv + data + swing backtest)
├─ requirements.txt        numpy, pandas, tzdata
├─ package.json            Tailwind build scripts
│
├─ sm/                     Smart Money engine
│  ├─ feed.py              F&O universe, live tape, snapshot, charts
│  ├─ market.py            IST clock, holidays, HTTP + NSE cooldown
│  ├─ smc.py               BOS/CHoCH, order blocks, FVG, liquidity
│  └─ structure.py         swings, zones, ATR, regime
│
├─ sx/                     Sector Map engine
│  ├─ live.py              live sector state, replay snapshots
│  ├─ universe.py          20 sectors, Nifty 500, classification, history
│  ├─ news.py              compatibility facade over news/
│  ├─ market.py            same clock/HTTP helper
│  ├─ pivots.py            floor pivots from the last completed session/week
│  ├─ smc.py / structure.py chart reads for modals
│
├─ news/                   free multi-source news engine
│  ├─ engine.py            orchestration, cache, concurrency, health
│  ├─ sources/             Google News, RBI, SEBI, publishers, optional Upstox
│  ├─ normalizer.py        RSS/Atom parsing, dates, URL canonicalisation
│  ├─ classifier.py        multi-label rules + stock/sector relevance
│  ├─ deduplicator.py      URL/title/similarity/event dedup
│  ├─ cache.py             TTL cache, keyed locks, rate limiter
│  └─ config.py            source registry, queries, tunables
│
├─ lab/                    backtests, live trades, research
│  ├─ setup.py             first-run data + swing backtest
│  ├─ bars.py              bar download/cache
│  ├─ features.py          indicators
│  ├─ strategies.py        strategy library
│  ├─ engine.py            backtest engine
│  ├─ swing.py             swing backtest
│  ├─ swing_live.py        radar / live swing summary
│  ├─ live.py              intraday trades, paper journal
│  ├─ report.py            lab_summary.json
│  ├─ research.py          company notes
│  └─ ...                  analyze, adaptive, panel, regime, gaps, industries
│
├─ vishal/                 ORH_PB intraday strategy (independent module)
│  ├─ config.py            defaults, exits, volume multipliers, E1–E8
│  ├─ session.py           pure state machine, execution, exits, metrics
│  ├─ rankings.py          point-in-time snapshot/reconstruction/selection
│  ├─ backtest.py          intraday Lab adapter, reports, experiments, CLI
│  ├─ live.py              shared-feed service, persistence, chart bridge
│  └─ events.py            idempotent event log + notifier seam
│
├─ web/
│  ├─ index.html           shell: nav, router, lifecycle, market chrome
│  ├─ smart.html           Smart Money part (+ ORH_PB chart overlay)
│  ├─ sector.html          Sector Map part
│  ├─ lab.html             Swing Lab part (+ ORH_PB link/card)
│  ├─ vishal.html          Vishal's Strategy Live part
│  ├─ tw.css               compiled Tailwind bundle (injected into shadow roots)
│  └─ src/tw.css           Tailwind source
│
├─ tests/                  mocked news-engine unit tests + test_vishal.py
├─ data/                   runtime cache and durable research/trade files
└─ docs/                   screenshots + news-sources.md
```

---

## 15. One request, end to end

1. Browser opens `/` → `index.html` loads, reads `smc.nav`, paints the shell.
2. The hash is empty → router rewrites to `#/smart` → shell fetches
   `/smart.html`, mounts it in `#smart-host`, runs its script.
3. Smart Money calls `/api/sm/live?paths=0`, renders the three index cards and
   the 218-stock tape from the latest `sm.feed.STATE` snapshot.
4. User opens a stock chart → `/api/sm/chart?sym=...&tf=5m`, then a 3-second
   quote poll updates the last candle (60 s when the session is inactive).
5. User clicks **Sector Map** → shell saves Smart Money's scroll, calls
   `smart.hide()` (timers stop), mounts/reveals `sector.html` on first visit,
   sets the hash to `#/sectors`, and Sector Map starts its 1-second `/api/tick`
   poll (60 s when inactive) plus its 30-second full reload (300 s when inactive).
6. User drills into `#/sectors/Bank` → same part re-renders the sector panel and
   heatmap; news cards are unchanged.
7. User switches to **Swing Lab** → Sector Map pauses; Lab reads
   `/api/lab/swing` and shows the radar/summary.
8. Switching back restores the exact scroll/search state and issues one refresh
   before resuming polling.
