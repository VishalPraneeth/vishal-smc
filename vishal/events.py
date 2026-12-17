"""Idempotent strategy event log and a notification seam.

The dispatcher is the only place a future phone/browser notification would plug
in.  Today the notifier is a no-op (or an in-memory collector in tests); no
external service is called and no order is ever placed.

Events are de-duplicated by ``event_key``.  Replaying the same candle therefore
cannot produce a second alert or a second event row.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from sm import market as M


class Notifier:
    """Notification seam.  Implementations must be idempotent by event_key."""
    name = "null"

    def send(self, event: dict) -> None:       # pragma: no cover - interface
        raise NotImplementedError


class NullNotifier(Notifier):
    name = "null"

    def send(self, event):
        return None


class MemoryNotifier(Notifier):
    name = "memory"

    def __init__(self):
        self.sent = []

    def send(self, event):
        self.sent.append(event)


class EventLog:
    """JSON-backed event log with an idempotent append."""

    def __init__(self, path=None, notifier=None, cap=10000):
        self.path = Path(path) if path else (M.DATA / "vishal" / "events.json")
        self.notifier = notifier or NullNotifier()
        self.cap = cap
        self.lock = threading.RLock()
        self._seen = set()
        self._rows = []
        self._load()

    def _load(self):
        try:
            rows = json.loads(self.path.read_text())
            if isinstance(rows, list):
                self._rows = rows[-self.cap:]
                self._seen = {r.get("event_key") for r in self._rows if r.get("event_key")}
        except Exception:
            self._rows, self._seen = [], set()

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._rows[-self.cap:], default=float))
        tmp.replace(self.path)

    def append(self, events):
        added = []
        with self.lock:
            for e in events or []:
                key = e.get("event_key")
                if not key or key in self._seen:
                    continue
                self._seen.add(key)
                row = {**e, "logged": int(time.time())}
                self._rows.append(row)
                added.append(row)
            if added:
                self._rows = self._rows[-self.cap:]
                self._save()
        for e in added:
            # Lifecycle events can be recorded for history without paging the
            # user (``notify=False``).  Older rows without the flag notify.
            if e.get("notify", True) is False:
                continue
            try:
                self.notifier.send(e)
            except Exception:
                pass
        return added

    def rows(self, limit=500, since=None, session_date=None):
        rows = [r for r in self._rows if (since is None or r.get("time", 0) >= since)]
        if session_date:
            rows = [r for r in rows if r.get("session_date") == str(session_date)]
        return rows[-limit:]

    def clear(self):
        with self.lock:
            self._rows, self._seen = [], set()
            self._save()
