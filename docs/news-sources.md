# News sources

The dashboard news engine lives in the top-level `news/` package. `sx/news.py`
is now a thin backward-compatible facade, so existing callers keep the same
functions and article fields.

The engine uses **free, publicly accessible feeds only**. It stores headlines,
short summaries, publisher attribution, timestamps and links; it never fetches
or reproduces full articles. Publisher feeds whose terms have not been reviewed
are disabled by default.

## Source status

| Source | Kind | Feed / endpoint | Validation (this network) | Default | Notes |
|---|---|---|---|---|---|
| Google News (India) | discovery | `https://news.google.com/rss/search?q={QUERY} when:{days}d&hl=en-IN&gl=IN&ceid=IN:en` | HTTP 200, ~100 items | **on** | Primary discovery. Publisher name comes from the item's `<source>` element. |
| RBI press releases | official | `https://www.rbi.org.in/pressreleases_rss.xml` | HTTP 200, 10 items | **on** | Official releases, direct links. |
| RBI notifications | official | `https://www.rbi.org.in/notifications_rss.xml` | HTTP 200, 10 items | **on** | Official notifications, direct links. |
| SEBI | official | `https://www.sebi.gov.in/sebirss.xml` | HTTP 200, 30 items | **on** | Date format `04 Dec, 2026 +0530` is parsed. |
| Economic Times | publisher | `https://economictimes.indiatimes.com/rssfeeds/1977021501.cms` | HTTP 200, 50 items | off | Feed works; default off pending RSS/redistribution terms review. |
| Mint | publisher | `https://www.livemint.com/rss/markets`, `https://www.livemint.com/rss/companies` | HTTP 200, ~40 items each | off | Documented `marketsRSS`/`companiesRSS` URLs returned 404; working `/rss/...` variants validated. Default off: personal-use RSS terms must not be assumed to permit dashboard redistribution. |
| Business Standard | publisher | `https://www.business-standard.com/rss/markets-106.rss` | HTTP 403 from this network | off | Kept as an adapter; enable only if the feed is reachable and terms are confirmed. |
| Moneycontrol | publisher | `http://www.moneycontrol.com/rss/latestnews.xml` | HTTP 200, 15 items | off | Legacy/experimental feed can be stale; terms not confirmed. |
| PIB | official | `https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3` | HTTP 200, 20 items | off | Working endpoint was Hindi-only and had no `pubDate`; no confirmed English dated feed. |
| Upstox News API | optional | `https://upstox.com/developer/api-documentation/get-market-news/` | not confirmed | off | No request is made. Requires confirmed free access, instrument keys and API terms. |
| NSE announcements | official | `https://www.nseindia.com/companies-listing/corporate-filings-announcements` | no supported free feed/API | off | Documented future integration. No scraping or anti-bot bypass. |
| BSE announcements | official | `https://www.bseindia.com/corporates/ann.html` | no supported free feed/API | off | Documented future integration. No scraping. |

### Free vs restricted

- **Free and enabled:** Google News RSS, RBI press releases, RBI notifications,
  SEBI RSS.
- **Free but default-off pending terms review:** Economic Times, Mint,
  Business Standard, Moneycontrol, PIB.
- **Not integrated:** Upstox (access/terms unconfirmed), NSE/BSE corporate
  announcements (no supported free feed).

## Enabling a source

Every source has an environment flag. Boolean values are `1`, `true`, `yes` or
`on` (case-insensitive).

| Source | Environment variable |
|---|---|
| Google News | `NEWS_ENABLE_GOOGLE_NEWS` |
| RBI press + notifications | `NEWS_ENABLE_RBI` |
| SEBI | `NEWS_ENABLE_SEBI` |
| Economic Times | `NEWS_ENABLE_ECONOMIC_TIMES` |
| Mint | `NEWS_ENABLE_MINT` |
| Business Standard | `NEWS_ENABLE_BUSINESS_STANDARD` |
| Moneycontrol | `NEWS_ENABLE_MONEYCONTROL` |
| PIB | `NEWS_ENABLE_PIB` |
| Upstox | `NEWS_ENABLE_UPSTOX` |
| NSE | `NEWS_ENABLE_NSE` |
| BSE | `NEWS_ENABLE_BSE` |

Example (Windows `cmd`):

```cmd
set NEWS_ENABLE_ECONOMIC_TIMES=1
set NEWS_ENABLE_MINT=1
python -u app.py
```

Example (PowerShell):

```powershell
$env:NEWS_ENABLE_ECONOMIC_TIMES = "1"
$env:NEWS_ENABLE_MINT = "1"
python -u app.py
```

Only enable a publisher after checking that its RSS terms permit your use.

## Tuning

| Environment variable | Default | Meaning |
|---|---|---|
| `NEWS_CACHE_TTL` | `900` | Final per-query cache, seconds. |
| `NEWS_SOURCE_CACHE_TTL` | `900` | Per-source feed cache, seconds. |
| `NEWS_STALE_TTL` | `604800` | How long a stale feed may be used when a source fails. |
| `NEWS_REQUEST_TIMEOUT` | `8` | HTTP timeout per attempt, seconds. |
| `NEWS_MAX_RETRIES` | `2` | Extra attempts after the first (exponential backoff). |
| `NEWS_RETRY_BACKOFF` | `0.6` | Initial retry delay, seconds. |
| `NEWS_RATE_LIMIT` | `1.5` | Minimum gap between requests to the same host. |
| `NEWS_MAX_WORKERS` | `8` | Concurrent source fetches. |
| `NEWS_FETCH_LIMIT` | `120` | Hard cap per source before relevance filtering. |
| `NEWS_DEDUP_WINDOW_HOURS` | `48` | Similarity comparison window. |
| `NEWS_DEDUP_THRESHOLD` | `87` | Token-set/token-sort similarity threshold. |
| `NEWS_DEDUP_EVENT_THRESHOLD` | `74` | Looser threshold for same company + same event type. |
| `NEWS_DEDUP_EVENT_WINDOW_HOURS` | `48` | Event-level comparison window. |
| `NEWS_FUTURE_TOLERANCE_HOURS` | `24` | Future dates beyond this are clamped to now. |

## Article schema

Every source returns the same structure:

```json
{
  "id": "3f0c...",
  "title": "Tata Steel reports quarterly results",
  "summary": "Short feed summary, plain text",
  "source": "Business Standard",
  "published_at": "2026-12-05T10:00:00+05:30",
  "fetched_at": "2026-12-05T10:01:12+05:30",
  "url": "https://example.com/article",
  "symbols": ["TATASTEEL"],
  "sectors": ["Metal"],
  "tags": ["RESULTS", "CORPORATE", "COMMODITY"],
  "sentiment": null,
  "relevance_score": 85,
  "source_priority": 20,
  "related_sources": [
    {"source": "Mint", "url": "https://...", "publisher": "mint"}
  ],
  "coverage_count": 2
}
```

Backward-compatible aliases are added before the article leaves the engine:

| Legacy field | New source |
|---|---|
| `time` | `published_at` |
| `link` | `url` |
| `tag` | `RESULTS`, `POLICY` or `NEWS` from `tags` |

`tag` remains a single string for the existing cards and CSS. `tags` carries the
full multi-label classification.

## Classification

Supported tags: `RESULTS`, `POLICY`, `REGULATORY`, `CORPORATE`, `ORDER_WIN`,
`MERGER_ACQUISITION`, `MANAGEMENT`, `BROKERAGE`, `COMMODITY`,
`GLOBAL_MARKETS`, `MACROECONOMICS`, `DIVIDEND`, `FUNDRAISING`, `LITIGATION`,
`NEWS`.

Examples:

- `RBI raises repo rate` → `POLICY`, `REGULATORY`, `MACROECONOMICS`
- `Tata Steel reports Q2 earnings` → `RESULTS`, `CORPORATE`, `COMMODITY`
- `L&T bags major infrastructure order` → `ORDER_WIN`, `CORPORATE`
- `SEBI announces new F&O regulations` → `POLICY`, `REGULATORY`

`NEWS` is only a fallback when no other tag matches.

## Deduplication

Five stages:

1. **Canonical URL** — lower-case scheme/host, drop `www.`, tracking parameters,
   fragments and trailing slash.
2. **Normalised headline** — lower-case, remove punctuation/extra whitespace,
   publisher suffixes, date/number formatting, then hash.
3. **Similarity** — token-set and token-sort ratio, threshold `87`, only inside
   a `48` hour window. RapidFuzz is used automatically if already installed;
   otherwise a stdlib `difflib` implementation is used.
4. **Event level** — same company/symbol + same specific event type (results,
   order win, M&A, dividend, fundraising, management, litigation, regulatory,
   brokerage) + similarity `>= 74` within `48` hours. Broad tags such as
   `COMMODITY` are excluded so two different stories about the same company are
   not merged.
5. **Source preservation** — one canonical article keeps `related_sources` and
   `coverage_count`. Official announcements win canonical selection; direct
   publisher URLs beat Google redirects. Google and the publisher's original
   article count as one publisher, not two.

## API examples

```python
from sx import news as N

N.sector("Bank")
N.sector("Bank", wait=False)       # cached data only, no network
N.stock("RELIANCE", "Reliance Industries Ltd")
N.market()
N.search("nifty OR sensex", days=7, limit=10)
N.warm(["Bank", "IT", "Metal"])
N.source_status()
```

`source_status()` reports per-source availability, last success/failure, HTTP
status, articles fetched/retained, average duration, stale-cache usage and cache
size. A failing source never prevents the others from returning news.

## Tests

```cmd
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The suite uses mocked RSS bodies, fake HTTP clients and fake adapters; it never
calls a live feed.
