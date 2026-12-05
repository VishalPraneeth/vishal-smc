"""Common source adapter interface, HTTP client and health tracking."""
from __future__ import annotations

import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from .. import classifier, config
from ..cache import RateLimiter
from ..normalizer import IST, normalize_article, parse_feed

_UTC = timezone.utc


class SourceUnavailable(RuntimeError):
    """Raised when every URL for a source failed; the engine may use stale data."""

    def __init__(self, source: str, errors: list[Exception]):
        self.source = source
        self.errors = errors
        first = errors[0] if errors else None
        self.status = getattr(first, "code", None)
        super().__init__(f"{source}: {first}" if first else f"{source}: unavailable")


class HTTPClient:
    """Small urllib wrapper with timeout, size limit and exponential backoff."""

    RETRY_STATUS = {429, 500, 502, 503, 504}

    def __init__(
        self,
        timeout: int = config.REQUEST_TIMEOUT,
        retries: int = config.MAX_RETRIES,
        backoff: float = config.RETRY_BACKOFF,
        max_bytes: int = config.MAX_BYTES,
        opener=None,
        sleep=time.sleep,
    ):
        self.timeout = timeout
        self.retries = max(0, int(retries))
        self.backoff = max(0.0, float(backoff))
        self.max_bytes = max_bytes
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep

    def get(self, url: str, timeout: int | None = None) -> bytes:
        timeout = self.timeout if timeout is None else timeout
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": config.USER_AGENT,
                    "Accept": config.ACCEPT,
                    "Accept-Language": "en-IN,en;q=0.9",
                },
            )
            try:
                with self._opener(request, timeout=timeout) as response:
                    status = getattr(response, "status", 200) or 200
                    if status >= 400:
                        raise urllib.error.HTTPError(
                            url, status, f"HTTP {status}", response.headers, None)
                    return response.read(self.max_bytes)
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code not in self.RETRY_STATUS or attempt >= self.retries:
                    raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = exc
                if attempt >= self.retries:
                    raise
            if self.backoff:
                self._sleep(self.backoff * (2 ** attempt))
        if last is not None:
            raise last
        raise RuntimeError(f"unable to fetch {url}")


class SourceHealth:
    """Thread-safe per-source availability counters for source_status()."""

    def __init__(self, name, label, enabled, kind, priority, official, notes=""):
        self.name = name
        self.label = label
        self.enabled = bool(enabled)
        self.kind = kind
        self.priority = int(priority)
        self.official = bool(official)
        self.notes = notes
        self.last_success = None
        self.last_failure = None
        self.last_status = None
        self.last_error = None
        self.articles_fetched = 0
        self.articles_retained = 0
        self.fetches = 0
        self.failures = 0
        self.stale_used = 0
        self.consecutive_failures = 0
        self.total_duration = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def _now() -> str:
        return datetime.now(_UTC).isoformat()

    def record_success(self, fetched: int, duration: float, status: int = 200) -> None:
        with self._lock:
            self.last_success = self._now()
            self.last_status = status
            self.last_error = None
            self.articles_fetched += max(0, int(fetched))
            self.fetches += 1
            self.consecutive_failures = 0
            self.total_duration += max(0.0, float(duration))

    def record_failure(self, error: Exception, duration: float = 0.0) -> None:
        with self._lock:
            self.last_failure = self._now()
            self.last_status = getattr(error, "code", None)
            self.last_error = f"{type(error).__name__}: {error}"[:300]
            self.failures += 1
            self.consecutive_failures += 1
            self.fetches += 1
            self.total_duration += max(0.0, float(duration))

    def record_retained(self, count: int) -> None:
        with self._lock:
            self.articles_retained += max(0, int(count))

    def note_stale(self) -> None:
        with self._lock:
            self.stale_used += 1

    def snapshot(self) -> dict:
        with self._lock:
            avg = self.total_duration / self.fetches if self.fetches else 0.0
            return {
                "name": self.name,
                "label": self.label,
                "enabled": self.enabled,
                "kind": self.kind,
                "priority": self.priority,
                "official": self.official,
                "notes": self.notes,
                "last_success": self.last_success,
                "last_failure": self.last_failure,
                "last_status": self.last_status,
                "last_error": self.last_error,
                "articles_fetched": self.articles_fetched,
                "articles_retained": self.articles_retained,
                "fetches": self.fetches,
                "failures": self.failures,
                "stale_used": self.stale_used,
                "consecutive_failures": self.consecutive_failures,
                "avg_duration": round(avg, 3),
            }


class SourceAdapter:
    """Base class every source implements.

    Subclasses normally only set class metadata and ``feed_urls`` (or override
    ``urls`` for query-based feeds such as Google News).
    """

    name = "base"
    label = "Base"
    kind = "publisher"
    official = False
    priority = 50
    default_enabled = False
    general_feed = True
    notes = ""
    feed_urls: tuple[str, ...] = ()

    def __init__(self, http: HTTPClient | None = None, cache=None,
                 settings: config.Settings | None = None, enabled: bool | None = None,
                 limiter: RateLimiter | None = None):
        self.settings = settings or config.Settings()
        self.http = http or HTTPClient(
            timeout=self.settings.request_timeout,
            retries=self.settings.max_retries,
            backoff=self.settings.retry_backoff,
        )
        self.cache = cache
        self.enabled = self.default_enabled if enabled is None else bool(enabled)
        self.rate = limiter or RateLimiter(self.settings.rate_limit_seconds)
        self.health = SourceHealth(
            self.name, self.label, self.enabled, self.kind, self.priority,
            self.official, self.notes,
        )

    def meta(self) -> dict:
        return {
            "source": self.label,
            "priority": self.priority,
            "official": self.official,
            "kind": self.kind,
            "via": "Google News" if self.kind == "discovery" else None,
        }

    def urls(self, query: str, days: int) -> list[str]:
        return list(self.feed_urls)

    def normalize(self, article: dict) -> dict | None:
        """Convert one raw feed item into the shared article schema.

        Adapters that do not use RSS can override this method.  The default
        accepts either a raw feed item or an already-normalized article.
        """
        if not isinstance(article, dict):
            return None
        if article.get("id") and article.get("published_at"):
            return article
        return normalize_article(article, self.meta())

    def cache_key(self, query: str, days: int):
        # General publisher/official feeds do not depend on the search query.
        # Cache the feed once and let the engine apply the exact day window.
        if self.general_feed:
            return (self.name, "feed")
        return (self.name, query, int(days))

    def fetch(self, query: str, days: int, limit: int | None = None) -> list[dict]:
        if not self.enabled:
            return []
        urls = [url for url in self.urls(query, days) if url]
        if not urls:
            return []
        # A general feed is reused across sector/stock/market queries, so keep
        # a wider window here; the engine applies the caller's exact days.
        window_days = 90 if self.general_feed else max(1, int(days))
        cutoff = datetime.now(_UTC) - timedelta(days=window_days)
        out: list[dict] = []
        errors: list[Exception] = []
        fetched = 0

        for url in urls:
            host = urllib.parse.urlsplit(url).netloc.lower()
            self.rate.wait(host or self.name)
            try:
                body = self.http.get(url)
            except Exception as exc:  # one bad feed must not kill the source
                errors.append(exc)
                continue
            raws = parse_feed(body)
            fetched += len(raws)
            for raw in raws:
                article = self.normalize(raw)
                if article is None:
                    continue
                published = datetime.fromtimestamp(article["_ts"], tz=_UTC)
                if published < cutoff:
                    continue
                out.append(classifier.enrich(article))

        if not out and errors and len(errors) >= len(urls):
            raise SourceUnavailable(self.name, errors)
        cap = self.settings.fetch_limit if limit is None else max(1, int(limit))
        return out[:cap]
