"""Thread-safe TTL cache, per-publisher rate limiter and keyed locks.

The dashboard warms news in a background thread while API requests read the
same cache, so every public method here is safe to call from multiple threads.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class CacheEntry:
    value: Any
    stored: float
    ttl: float

    def age(self, now: float) -> float:
        return max(0.0, now - self.stored)

    def fresh(self, now: float) -> bool:
        return self.age(now) < self.ttl


class TTLCache:
    """Small in-memory cache with stale-value fallback."""

    def __init__(self, default_ttl: float = 900, clock: Callable[[], float] = time.monotonic):
        self.default_ttl = float(default_ttl)
        self.clock = clock
        self._data: dict[Any, CacheEntry] = {}
        self._lock = threading.RLock()

    def get(self, key, ttl: float | None = None):
        now = self.clock()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            effective = self.default_ttl if ttl is None else ttl
            return entry.value if entry.age(now) < effective else None

    def get_entry(self, key) -> CacheEntry | None:
        with self._lock:
            return self._data.get(key)

    def is_fresh(self, key, ttl: float | None = None) -> bool:
        now = self.clock()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return False
            effective = self.default_ttl if ttl is None else ttl
            return entry.age(now) < effective

    def peek(self, key):
        with self._lock:
            entry = self._data.get(key)
            return entry.value if entry is not None else None

    def get_stale(self, key, max_age: float | None = None):
        now = self.clock()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            if max_age is not None and entry.age(now) > max_age:
                return None
            return entry.value

    def set(self, key, value, ttl: float | None = None) -> None:
        entry = CacheEntry(
            value=value,
            stored=self.clock(),
            ttl=float(self.default_ttl if ttl is None else ttl),
        )
        with self._lock:
            self._data[key] = entry

    def delete(self, key) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        now = self.clock()
        with self._lock:
            fresh = sum(1 for entry in self._data.values() if entry.fresh(now))
            total = len(self._data)
        return {"entries": total, "fresh": fresh, "stale": total - fresh}


class KeyedLocks:
    """One mutex per cache key so concurrent queries fetch a source once."""

    def __init__(self):
        self._locks: dict[Any, threading.Lock] = {}
        self._guard = threading.Lock()

    def get(self, key) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock


class RateLimiter:
    """Minimum interval between requests to the same publisher key."""

    def __init__(
        self,
        min_interval: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.min_interval = max(0.0, float(min_interval))
        self.clock = clock
        self.sleep = sleep
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._key_guard = threading.Lock()

    def _key_lock(self, key: str) -> threading.Lock:
        with self._key_guard:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._key_locks[key] = lock
            return lock

    def wait(self, key: str = "default") -> float:
        """Block until this key may be called again; returns slept seconds.

        The sleep happens outside the shared lock and is serialized per key, so
        a slow Google request never blocks a concurrent RBI/SEBI request.
        """
        if self.min_interval <= 0:
            with self._lock:
                self._last[key] = self.clock()
            return 0.0

        with self._key_lock(key):
            with self._lock:
                now = self.clock()
                last = self._last.get(key)
                target = now if last is None else max(now, last + self.min_interval)
                delay = max(0.0, target - now)
            if delay:
                self.sleep(delay)
            with self._lock:
                self._last[key] = max(target, self.clock())
            return delay
