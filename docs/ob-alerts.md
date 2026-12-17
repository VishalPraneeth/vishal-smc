# Smart Money OB touch alerts

Live monitor for direction-aligned order blocks in the existing Smart Money top-20
bullish and bearish leaders. It is additive: the ranking formula, Smart Money feed
and existing strategy signals are not changed.

## What it watches

- Rankings: `leaders.service.rankings()` + `vishal.rankings.select` (top 20 per
  side, existing live Smart Money ordering).
- Zones: existing `sm.structure.analyse` + `sm.smc.order_blocks` (no new OB
  detector). Only bullish OBs while the stock is a top-20 bull leader, and only
  bearish OBs while it is a top-20 bear leader.
- Candles: completed 5-minute bars only, after the OB formation candle. The
  monitor runs during NSE regular hours (plus a short grace window at 15:30 so
  the final 15:25-15:30 candle is evaluated).

## Lifecycle

Each OB gets a stable ID from symbol, direction, origin/formation timestamps and
zone boundaries. State is persisted in `data/vishal/ob_state.json`; events are
written idempotently to `data/vishal/ob_events.json` through `vishal.events.EventLog`.

| Event | Condition | Notification |
|---|---|---|
| `OB_TOUCHED` | First subsequent 5m candle whose high-low range intersects `[lo, hi]` (wick qualifies; gap through the zone also qualifies) | **Yes, once per OB** |
| `OB_FULLY_MITIGATED` | Price reaches the far boundary (bull: `low <= lo`; bear: `high >= hi`) | No (tracked internally) |
| `OB_INVALIDATED` | Completed 5m candle closes strictly beyond the far boundary (bull: `close < lo`; bear: `close > hi`) | No (tracked internally) |

The formation candle is excluded. Re-entry/while price remains in the zone never
re-notifies. The event row preserves the rank direction, rank number, total
ranked side, LTP/from-open/disp, OB boundaries, candle OHLC/time and timestamps
at the time of the touch.

## Channels and configuration

Secrets stay in environment variables or a local gitignored `.env` file
(`vishal.notify.load_env_file` loads it at startup without overriding real
environment variables). Channels are configured independently:

```bash
# Primary: ntfy (free mobile push)
NTFY_TOPIC=your-private-topic
NTFY_SERVER=https://ntfy.sh          # optional
NTFY_TOKEN=...                       # optional bearer token

# Optional secondary/fallback: Telegram
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...

# Explicit enable list; omit to auto-enable channels whose config is present
OB_ALERT_CHANNELS=ntfy,telegram

# Lifecycle event types allowed to page; default is OB_TOUCHED only
OB_ALERT_EVENTS=OB_TOUCHED
```

When no channel is configured, the monitor still tracks state with `NullNotifier`.
To enable internal events later, add them to `OB_ALERT_EVENTS`.

Implementation:

- `vishal/notify.py`: `NtfyNotifier`, optional `TelegramNotifier`, `MultiNotifier`,
  `build_notifier(env)`.
- `vishal/ob_alerts.py`: `OBMonitor`, state/event persistence, CLI (`--once`).
- `app.py` starts the monitor in the existing background boot section.
- `vishal/events.py`: `EventLog` skips notifier dispatch for rows marked
  `notify: false` while still recording them.

Standalone check (no network in tests):

```bash
python -m unittest tests.test_ob_alerts -v
python -m vishal.ob_alerts --once
```
