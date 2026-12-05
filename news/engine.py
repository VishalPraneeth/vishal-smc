"""Multi-source news engine with caching, concurrency, retries and health."""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from . import classifier, config, deduplicator, normalizer
from .cache import KeyedLocks, TTLCache
from .sources import build_adapters
from .sources.base import HTTPClient

_UTC = timezone.utc


class NewsEngine:
    """Fetch, normalise, classify, deduplicate and cache Indian market news."""

    def __init__(self, settings: config.Settings | None = None, adapters=None,
                 now=None, http: HTTPClient | None = None):
        self.settings = settings or config.Settings.from_env()
        self.cache = TTLCache(default_ttl=self.settings.cache_ttl)
        self._locks = KeyedLocks()
        self._now = now or (lambda: datetime.now(_UTC))
        self.http = http or HTTPClient(
            timeout=self.settings.request_timeout,
            retries=self.settings.max_retries,
            backoff=self.settings.retry_backoff,
        )
        self.adapters = (
            list(adapters) if adapters is not None
            else build_adapters(settings=self.settings, http=self.http)
        )

    # ------------------------------------------------------------------
    # Public API (backward compatible with sx/news.py)
    # ------------------------------------------------------------------
    def search(self, q, days=30, limit=20):
        return self._search(q, days, limit, classifier.query_context(q), wait=True)

    def sector(self, name, wait=True):
        q = config.QUERY.get(name, f"{name} stocks india")
        context = classifier.sector_context(name)
        if not wait:
            return self._cached(q, 30, context, 20)
        return self._search(q, 30, 20, context, wait=True)

    def stock(self, sym, company):
        sym = (sym or "").upper()
        company = company or ""
        short = re.sub(
            r"\b(limited|ltd\.?|corporation|corp\.?|india|industries)\b",
            "", company, flags=re.I,
        ).strip(" .,")
        q = f'"{short}" OR {sym}' if short else sym
        context = classifier.stock_context(sym, company)
        return self._search(q, 60, 12, context, wait=True)

    def market(self):
        return self._search(
            config.MARKET_QUERY, 30, 30, classifier.market_context(), wait=True
        )

    def warm(self, names):
        """Refresh every sector and the market in the background."""
        for name in names or []:
            try:
                self.sector(name, wait=True)
            except Exception:
                pass
            time.sleep(0.5)
        try:
            self.market()
        except Exception:
            pass

    def source_status(self) -> dict:
        sources = {adapter.name: adapter.health.snapshot() for adapter in self.adapters}
        enabled = sorted(name for name, meta in sources.items() if meta.get("enabled"))
        disabled = sorted(name for name, meta in sources.items() if not meta.get("enabled"))
        return {
            "sources": sources,
            "enabled": enabled,
            "disabled": disabled,
            "cache": self.cache.stats(),
            "settings": self.settings.public(),
        }

    def reset(self) -> None:
        self.cache.clear()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    @staticmethod
    def _query_key(q: str, days: int, context: dict):
        return (
            "query", context.get("type"), context.get("name"),
            str(q), int(days),
        )

    def _cached(self, q: str, days: int, context: dict, limit: int) -> list[dict]:
        entry = self.cache.get_entry(self._query_key(q, days, context))
        return self._slice(entry.value, limit) if entry else []

    @staticmethod
    def _slice(articles, limit: int) -> list[dict]:
        return [normalizer.clone(article) for article in (articles or [])[:max(0, int(limit))]]

    def _search(self, q: str, days: int, limit: int, context: dict,
                wait: bool = True) -> list[dict]:
        key = self._query_key(q, days, context)
        if self.cache.is_fresh(key, self.settings.cache_ttl):
            return self._slice(self.cache.get(key), limit)
        if not wait:
            entry = self.cache.get_entry(key)
            return self._slice(entry.value, limit) if entry else []

        articles = self._fetch(q, days, context)
        if articles is None:
            entry = self.cache.get_entry(key)
            return self._slice(entry.value, limit) if entry else []

        articles = deduplicator.dedupe(articles, self.settings)
        articles.sort(
            key=lambda item: (
                item.get("_ts") or 0,
                item.get("coverage_count") or 1,
                item.get("relevance_score") or 0,
            ),
            reverse=True,
        )
        final = [self._finalize(article) for article in articles]
        self.cache.set(key, final, ttl=self.settings.cache_ttl)
        return self._slice(final, limit)

    def _fetch(self, q: str, days: int, context: dict) -> list[dict] | None:
        adapters = [adapter for adapter in self.adapters if adapter.enabled]
        if not adapters:
            return []

        results: list[tuple[object, list[dict], bool]] = []
        if len(adapters) == 1:
            adapter = adapters[0]
            results.append((adapter, *self._source_articles(adapter, q, days)))
        else:
            workers = min(max(1, self.settings.max_workers), len(adapters))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="news") as pool:
                futures = {
                    pool.submit(self._source_articles, adapter, q, days): adapter
                    for adapter in adapters
                }
                for future in as_completed(futures):
                    adapter = futures[future]
                    try:
                        articles, ok = future.result()
                    except Exception:
                        articles, ok = [], False
                    results.append((adapter, articles, ok))

        out: list[dict] = []
        failed = 0
        cutoff = time.time() - max(1, int(days)) * 86400.0
        for adapter, articles, ok in results:
            if not ok:
                failed += 1
            retained = 0
            for article in articles:
                if float(article.get("_ts") or 0) < cutoff:
                    continue
                item = normalizer.clone(article)
                classifier.apply_context(item, context)
                if classifier.keep_for_context(item, context, adapter.kind):
                    out.append(item)
                    retained += 1
            adapter.health.record_retained(retained)

        # Do not replace a useful cache with an empty result caused only by
        # source outages.  Partial results are still returned and cached.
        if not out and failed:
            return None
        return out

    def _source_articles(self, adapter, q: str, days: int) -> tuple[list[dict], bool]:
        key = adapter.cache_key(q, days)
        if self.cache.is_fresh(key, self.settings.source_cache_ttl):
            return list(self.cache.get(key) or []), True

        lock = self._locks.get(key)
        with lock:
            if self.cache.is_fresh(key, self.settings.source_cache_ttl):
                return list(self.cache.get(key) or []), True
            if not adapter.enabled:
                return [], True

            started = time.monotonic()
            try:
                articles = adapter.fetch(q, days, limit=self.settings.fetch_limit)
                elapsed = time.monotonic() - started
                adapter.health.record_success(len(articles), elapsed)
                self.cache.set(key, articles, ttl=self.settings.source_cache_ttl)
                return articles, True
            except Exception as exc:
                elapsed = time.monotonic() - started
                adapter.health.record_failure(exc, elapsed)
                stale = self.cache.get_stale(key, max_age=self.settings.stale_ttl)
                if stale is not None:
                    adapter.health.note_stale()
                    return list(stale), True
                return [], False

    @staticmethod
    def _finalize(article: dict) -> dict:
        item = normalizer.clone(article)
        for key in [key for key in item if str(key).startswith("_")]:
            item.pop(key, None)
        item["title"] = item.get("title") or ""
        item["summary"] = item.get("summary") or ""
        item["source"] = item.get("source") or "Unknown"
        item["tags"] = item.get("tags") or ["NEWS"]
        item["tag"] = classifier.primary_tag(item["tags"])
        item["time"] = item.get("published_at")
        item["link"] = item.get("url") or ""
        item["symbols"] = item.get("symbols") or []
        item["sectors"] = item.get("sectors") or []
        item["related_sources"] = item.get("related_sources") or []
        item["coverage_count"] = int(item.get("coverage_count") or 1)
        item["sentiment"] = None
        score = item.get("relevance_score")
        item["relevance_score"] = int(score) if score is not None else None
        return item


# ---------------------------------------------------------------------------
# Module-level singleton used by sx/news.py and the dashboard
# ---------------------------------------------------------------------------
_ENGINE: NewsEngine | None = None


def get_engine() -> NewsEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = NewsEngine()
    return _ENGINE


def set_engine(engine: NewsEngine | None) -> None:
    """Replace the singleton (tests and scripted integrations)."""
    global _ENGINE
    _ENGINE = engine


def search(q, days=30, limit=20):
    return get_engine().search(q, days=days, limit=limit)


def sector(name, wait=True):
    return get_engine().sector(name, wait=wait)


def stock(sym, company):
    return get_engine().stock(sym, company)


def market():
    return get_engine().market()


def warm(names):
    return get_engine().warm(names)


def source_status():
    return get_engine().source_status()
