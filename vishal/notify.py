"""Notification channels for the event log.

The generic :class:`vishal.events.Notifier` seam stays in ``events.py``; this
module adds concrete HTTP transports and configuration.  Channels are
configured independently from environment variables (never checked in):

    NTFY_TOPIC=my-private-topic          # enables ntfy when channels unset
    NTFY_SERVER=https://ntfy.sh          # optional
    NTFY_TOKEN=...                       # optional bearer token
    TELEGRAM_BOT_TOKEN=...               # optional secondary channel
    TELEGRAM_CHAT_ID=...
    OB_ALERT_CHANNELS=ntfy,telegram      # explicit enable list

Nothing here is imported by the live strategy; the OB monitor wires a notifier
into its own :class:`~vishal.events.EventLog`.
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

from .events import MemoryNotifier, Notifier, NullNotifier

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env_file(path=None):
    """Load KEY=VALUE pairs from a local .env file without overriding real env vars.

    The file is gitignored; it is only a convenience for local notification
    settings.  Returns the parsed mapping."""
    p = Path(path) if path else ENV_FILE
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    loaded = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        loaded[key] = value
        if key not in os.environ:
            os.environ[key] = value
    return loaded


def _urllib_post(url, data, headers, timeout=10):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        r.read()
    return True


def _num(x, digits=2):
    try:
        return f"{float(x):.{digits}f}"
    except (TypeError, ValueError):
        return "—"


def format_message(event):
    """Human-readable notification body shared by all channels."""
    etype = str(event.get("event_type") or "EVENT")
    sym = str(event.get("symbol") or "?")
    side = str(event.get("direction") or "?").lower()
    rank = event.get("rank")
    rank_txt = f"#{rank} {side}" if rank is not None else side
    if event.get("rank_total") is not None:
        rank_txt += f" of {event.get('rank_total')}"
    lines = [f"{etype}: {sym} {side.upper()} #{rank if rank is not None else '?'}",
             f"Event: {etype}", f"Ranking: {side.upper()} {rank_txt}"]
    if event.get("ob_lo") is not None or event.get("ob_hi") is not None:
        lines.append(f"OB ({event.get('ob_dir', '?')}): {_num(event.get('ob_lo'))} - {_num(event.get('ob_hi'))}")
        if event.get("ob_origin_time") or event.get("ob_formed_time"):
            lines.append(f"OB origin/formed: {event.get('ob_origin_time', '—')} / {event.get('ob_formed_time', '—')}")
    if event.get("candle_time"):
        lines.append(
            f"Candle {event.get('candle_time')}: "
            f"O {_num(event.get('candle_open'))} H {_num(event.get('candle_high'))} "
            f"L {_num(event.get('candle_low'))} C {_num(event.get('candle_close'))}"
        )
    quote = []
    if event.get("ltp") is not None:
        quote.append(f"LTP {_num(event.get('ltp'))}")
    if event.get("from_open") is not None:
        quote.append(f"from open {_num(event.get('from_open'))}%")
    if event.get("disp") is not None:
        quote.append(f"disp {_num(event.get('disp'))}")
    if quote:
        lines.append(" | ".join(quote))
    return "\n".join(lines)


class NtfyNotifier(Notifier):
    """Push a notification to an ntfy topic (https://ntfy.sh/docs/publish/)."""

    name = "ntfy"

    def __init__(self, topic, server="https://ntfy.sh", token=None, timeout=10,
                 priority="default", transport=None):
        if not topic:
            raise ValueError("ntfy topic is required")
        self.topic = str(topic)
        self.server = str(server or "https://ntfy.sh").rstrip("/")
        self.token = token or None
        self.timeout = timeout
        self.priority = priority
        self.transport = transport or _urllib_post

    def send(self, event):
        if event.get("notify", True) is False:
            return None
        if event.get("event_type") == "OB_TOUCHED":
            title = "Order block touched: {sym} {side} #{rank}".format(
                sym=event.get("symbol", "?"), side=str(event.get("direction", "")).upper(),
                rank=event.get("rank", "?"))
        else:
            title = "{typ} {sym}".format(typ=event.get("event_type", "Event"),
                                         sym=event.get("symbol", "?"))
        # HTTP headers are latin-1; keep the title ASCII-safe.
        title = title.encode("ascii", "replace").decode("ascii")
        headers = {
            "Title": title,
            "Priority": self.priority,
            "Content-Type": "text/plain; charset=utf-8",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        url = f"{self.server}/{urllib.parse.quote(self.topic)}"
        data = format_message(event).encode("utf-8")
        return self.transport(url, data, headers, self.timeout)


class TelegramNotifier(Notifier):
    """Optional secondary channel using the Telegram Bot API."""

    name = "telegram"

    def __init__(self, bot_token, chat_id, timeout=10, transport=None):
        if not bot_token or not chat_id:
            raise ValueError("Telegram bot token and chat id are required")
        self.bot_token = str(bot_token)
        self.chat_id = str(chat_id)
        self.timeout = timeout
        self.transport = transport or _urllib_post

    def send(self, event):
        if event.get("notify", True) is False:
            return None
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        data = json.dumps({"chat_id": self.chat_id, "text": format_message(event)}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        return self.transport(url, data, headers, self.timeout)


class MultiNotifier(Notifier):
    """Fan out to independently configured channels; one failure never blocks another."""

    name = "multi"

    def __init__(self, notifiers):
        self.notifiers = [n for n in notifiers if n is not None]
        self.errors = []

    def send(self, event):
        if event.get("notify", True) is False:
            return None
        for n in self.notifiers:
            try:
                n.send(event)
            except Exception as e:  # pragma: no cover - defensive isolation
                self.errors.append((getattr(n, "name", type(n).__name__), str(e)))
        return None


def build_notifier(env=None):
    """Build the configured notifier from an environment mapping.

    When ``OB_ALERT_CHANNELS`` is unset, ntfy is enabled if ``NTFY_TOPIC`` is
    present and Telegram if both Telegram variables are present.  An explicit
    channel list restricts the set, so one channel can be configured without
    touching the other's settings.
    """
    if env is None:
        load_env_file()
        env = os.environ
    raw = str(env.get("OB_ALERT_CHANNELS") or "").strip()
    if raw:
        channels = [c.strip().lower() for c in raw.split(",") if c.strip()]
    else:
        channels = []
        if str(env.get("NTFY_TOPIC") or "").strip():
            channels.append("ntfy")
        if str(env.get("TELEGRAM_BOT_TOKEN") or "").strip() and str(env.get("TELEGRAM_CHAT_ID") or "").strip():
            channels.append("telegram")

    out = []
    for c in channels:
        if c in ("null", "none", "off"):
            continue
        if c == "ntfy":
            topic = str(env.get("NTFY_TOPIC") or "").strip()
            if topic:
                out.append(NtfyNotifier(
                    topic=topic,
                    server=str(env.get("NTFY_SERVER") or "https://ntfy.sh").strip(),
                    token=str(env.get("NTFY_TOKEN") or "").strip() or None,
                    timeout=float(env.get("NTFY_TIMEOUT") or 10),
                ))
        elif c == "telegram":
            token = str(env.get("TELEGRAM_BOT_TOKEN") or "").strip()
            chat = str(env.get("TELEGRAM_CHAT_ID") or "").strip()
            if token and chat:
                out.append(TelegramNotifier(token, chat, timeout=float(env.get("TELEGRAM_TIMEOUT") or 10)))
    if not out:
        return NullNotifier()
    if len(out) == 1:
        return out[0]
    return MultiNotifier(out)


__all__ = [
    "NtfyNotifier", "TelegramNotifier", "MultiNotifier", "build_notifier",
    "format_message", "MemoryNotifier", "NullNotifier",
]
