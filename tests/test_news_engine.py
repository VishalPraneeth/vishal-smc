"""Mocked unit tests for the multi-source news engine.

No test touches a live feed: RSS bodies are strings, HTTP clients are fakes and
the engine is given fake source adapters.
"""
from __future__ import annotations

import inspect
import threading
import unittest
import urllib.error
from datetime import datetime, timezone

from news import classifier, deduplicator, normalizer
from news.cache import RateLimiter
from news.config import QUERY, Settings
from news.engine import NewsEngine
from news.sources.base import HTTPClient, SourceAdapter


RSS_OK = b'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test feed</title>
    <item>
      <title>Tata Steel Q2 results - Test Publisher</title>
      <link>https://example.com/story?utm_source=test&amp;utm_medium=rss</link>
      <pubDate>Sat, 05 Dec 2026 10:00:00 +0530</pubDate>
      <description><![CDATA[<p>Tata Steel <b>profit</b> rises.</p>]]></description>
      <source>Test Publisher</source>
      <category>Markets</category>
    </item>
  </channel>
</rss>'''

RSS_NO_DATE = b'''<rss><channel><item>
<title>RBI raises repo rate</title>
<link>https://example.com/rbi</link>
<description>Policy decision</description>
</item></channel></rss>'''

RSS_INVALID = b'<rss><channel><item><title>broken'


def make_article(title, url, source="Test Publisher", priority=20,
                 official=False, google=False, summary="",
                 published="Sat, 05 Dec 2026 10:00:00 +0530"):
    raw = {
        "title": title,
        "link": url,
        "pubDate": published,
        "source": source,
        "description": summary,
    }
    meta = {
        "source": source,
        "priority": priority,
        "official": official,
        "kind": "discovery" if google else "publisher",
        "via": "Google News" if google else None,
    }
    article = normalizer.normalize_article(raw, meta)
    assert article is not None
    return classifier.enrich(article)


class FakeHTTP:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, timeout=None):
        self.calls.append(url)
        return self.payload


class FakeAdapter(SourceAdapter):
    """Adapter that returns pre-built articles or raises on demand."""

    name = "fake"
    label = "Fake"
    kind = "publisher"
    priority = 20
    default_enabled = True
    general_feed = False

    def __init__(self, articles=None, fail=False, fail_after=None,
                 barrier=None, name="fake", label=None, **kwargs):
        self.name = name
        self.label = label or name.replace("_", " ").title()
        super().__init__(**kwargs)
        self.articles = list(articles or [])
        self.fail = fail
        self.fail_after = fail_after
        self.barrier = barrier
        self.calls = 0

    def fetch(self, query, days, limit=None):
        self.calls += 1
        if self.barrier is not None:
            self.barrier.wait(timeout=8)
        if self.fail or (self.fail_after is not None and self.calls > self.fail_after):
            raise RuntimeError("simulated source failure")
        return [normalizer.clone(article) for article in self.articles]

    def cache_key(self, query, days):
        return (self.name, query, int(days))


class RSSAdapter(SourceAdapter):
    name = "rss"
    label = "RSS"
    default_enabled = True
    general_feed = False
    feed_urls = ("https://example.com/feed.xml",)


class TestNormalizer(unittest.TestCase):
    def test_valid_rss_parsing(self):
        raw = normalizer.parse_feed(RSS_OK)
        self.assertEqual(len(raw), 1)
        article = normalizer.normalize_article(
            raw[0], {"source": "Test Publisher", "priority": 20})
        self.assertIsNotNone(article)
        self.assertEqual(article["title"], "Tata Steel Q2 results")
        self.assertEqual(article["url"], "https://example.com/story")
        self.assertEqual(article["summary"], "Tata Steel profit rises.")
        self.assertEqual(article["source"], "Test Publisher")
        self.assertIn("+05:30", article["published_at"])

    def test_invalid_xml(self):
        self.assertEqual(normalizer.parse_feed(RSS_INVALID), [])
        self.assertEqual(normalizer.parse_feed(b"not xml at all"), [])

    def test_missing_publication_date_falls_back_to_fetch_time(self):
        raw = normalizer.parse_feed(RSS_NO_DATE)[0]
        article = normalizer.normalize_article(
            raw, {"source": "RBI", "priority": 5, "official": True})
        self.assertIsNotNone(article)
        self.assertEqual(article["published_at"], article["fetched_at"])
        parsed = datetime.fromisoformat(article["published_at"])
        self.assertIsNotNone(parsed.tzinfo)

    def test_missing_article_link_is_dropped(self):
        article = normalizer.normalize_article(
            {"title": "No link", "pubDate": "Sat, 05 Dec 2026 10:00:00 +0530"},
            {"source": "Test", "priority": 20})
        self.assertIsNone(article)

    def test_sebi_and_invalid_and_future_timestamps(self):
        now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
        sebi = normalizer.parse_date("04 Dec, 2026 +0530", now=now)
        self.assertIsNotNone(sebi)
        self.assertEqual(sebi.year, 2026)
        self.assertIsNone(normalizer.parse_date("definitely not a date", now=now))
        future = normalizer.parse_date("2099-01-01T00:00:00Z", now=now)
        self.assertIsNotNone(future)
        self.assertEqual(future, now.astimezone(normalizer.IST))
        naive = normalizer.parse_date("2026-12-05T10:00:00", now=now)
        self.assertIsNotNone(naive.tzinfo)


class TestClassifier(unittest.TestCase):
    def test_multi_label_classification(self):
        policy = classifier.classify("RBI raises repo rate")
        self.assertIn("POLICY", policy)
        self.assertIn("REGULATORY", policy)
        self.assertIn("MACROECONOMICS", policy)
        self.assertNotIn("NEWS", policy)

        results = classifier.classify("Tata Steel reports Q2 earnings")
        self.assertIn("RESULTS", results)
        self.assertIn("CORPORATE", results)

        order = classifier.classify("L&T bags major infrastructure order")
        self.assertIn("ORDER_WIN", order)
        self.assertIn("CORPORATE", order)

        regulatory = classifier.classify("SEBI announces new F&O regulations")
        self.assertIn("POLICY", regulatory)
        self.assertIn("REGULATORY", regulatory)

        self.assertEqual(classifier.classify("Something completely unrelated"), ["NEWS"])
        self.assertEqual(classifier.tag("RBI raises repo rate"), "POLICY")
        self.assertEqual(classifier.tag("Tata Steel Q2 results"), "RESULTS")


class TestDeduplicator(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(rate_limit_seconds=0, dedup_window_hours=48)

    def test_exact_duplicate_url(self):
        a = make_article("Tata Steel Q2 results", "https://a.com/story?utm_source=x",
                         source="Economic Times")
        b = make_article("Tata Steel Q2 results", "https://a.com/story?utm_medium=y",
                         source="Mint")
        out = deduplicator.dedupe([a, b], self.settings)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["coverage_count"], 2)
        self.assertTrue(out[0]["related_sources"])

    def test_duplicate_headline(self):
        a = make_article("RBI raises repo rate", "https://a.com/1", source="RBI")
        b = make_article("RBI raises repo rate - RBI", "https://b.com/2", source="RBI")
        out = deduplicator.dedupe([a, b], self.settings)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["coverage_count"], 1)

    def test_similar_headlines_from_different_publishers(self):
        a = make_article("Tata Steel Q2 profit rises 15%", "https://a.com/1",
                         source="Economic Times")
        b = make_article("Tata Steel reports 15% rise in Q2 profit", "https://b.com/2",
                         source="Mint")
        self.assertGreaterEqual(
            deduplicator.headline_similarity(a["title"], b["title"]), 87)
        out = deduplicator.dedupe([a, b], self.settings)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["coverage_count"], 2)
        sources = {item["source"] for item in out[0]["related_sources"]}
        self.assertTrue(sources)

    def test_same_company_different_events_are_not_merged(self):
        a = make_article("Tata Steel Q2 results announced", "https://a.com/1",
                         source="Economic Times")
        b = make_article("Tata Steel order win announced", "https://b.com/2",
                         source="Mint")
        out = deduplicator.dedupe([a, b], self.settings)
        self.assertEqual(len(out), 2)

    def test_google_and_publisher_original_count_as_one_publisher(self):
        google = make_article("Tata Steel Q2 results", "https://news.google.com/rss/articles/1",
                              source="Economic Times", google=True)
        original = make_article("Tata Steel Q2 results", "https://economictimes.com/story",
                                source="Economic Times")
        out = deduplicator.dedupe([google, original], self.settings)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["coverage_count"], 1)
        self.assertEqual(out[0]["url"], "https://economictimes.com/story")


class TestCacheAndRateLimit(unittest.TestCase):
    def test_stale_cache_fallback_after_source_failure(self):
        article = make_article("Nifty ends higher", "https://a.com/1")
        adapter = FakeAdapter(
            [article],
            fail_after=1,
            settings=Settings(cache_ttl=0, source_cache_ttl=0,
                              stale_ttl=3600, rate_limit_seconds=0),
        )
        engine = NewsEngine(
            settings=Settings(cache_ttl=0, source_cache_ttl=0,
                              stale_ttl=3600, rate_limit_seconds=0),
            adapters=[adapter],
        )
        first = engine.search("nifty")
        second = engine.search("nifty")
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(adapter.calls, 2)
        self.assertGreaterEqual(adapter.health.failures, 1)
        self.assertGreaterEqual(adapter.health.stale_used, 1)

    def test_wait_false_never_fetches(self):
        article = make_article("Bank stocks rise", "https://a.com/1")
        adapter = FakeAdapter([article], settings=Settings(rate_limit_seconds=0))
        engine = NewsEngine(settings=Settings(rate_limit_seconds=0), adapters=[adapter])
        self.assertEqual(engine.sector("Bank", wait=False), [])
        engine.sector("Bank", wait=True)
        calls = adapter.calls
        engine.sector("Bank", wait=False)
        self.assertEqual(adapter.calls, calls)

    def test_rate_limiter_waits_between_same_key_calls(self):
        clock = [0.0]
        sleeps = []

        def now():
            return clock[0]

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        limiter = RateLimiter(2.0, clock=now, sleep=sleep)
        self.assertEqual(limiter.wait("a"), 0.0)
        self.assertAlmostEqual(limiter.wait("a"), 2.0)
        self.assertEqual(limiter.wait("b"), 0.0)
        self.assertEqual(sleeps, [2.0])

    def test_http_retry(self):
        calls = []

        class Response:
            status = 200
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit):
                return b"<rss/>"

        def opener(request, timeout):
            calls.append(request)
            if len(calls) == 1:
                raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, None)
            return Response()

        client = HTTPClient(retries=2, backoff=0, opener=opener, sleep=lambda _: None)
        self.assertEqual(client.get("https://example.com/feed"), b"<rss/>")
        self.assertEqual(len(calls), 2)


class TestEngine(unittest.TestCase):
    def test_multiple_simultaneous_source_fetches(self):
        barrier = threading.Barrier(2)
        a = FakeAdapter(
            [make_article("Alpha Corp wins order", "https://a.com/1", source="A")],
            name="fake_a", barrier=barrier, settings=Settings(rate_limit_seconds=0),
        )
        b = FakeAdapter(
            [make_article("Beta Corp wins order", "https://b.com/1", source="B")],
            name="fake_b", barrier=barrier, settings=Settings(rate_limit_seconds=0),
        )
        engine = NewsEngine(
            settings=Settings(rate_limit_seconds=0, max_workers=2),
            adapters=[a, b],
        )
        result = engine.search("order")
        self.assertEqual(len(result), 2)
        self.assertEqual(a.calls, 1)
        self.assertEqual(b.calls, 1)

    def test_existing_function_compatibility(self):
        article = make_article("HDFC Bank Q3 results", "https://a.com/1",
                               source="Economic Times", summary="Profit rises")
        adapter = FakeAdapter([article], settings=Settings(rate_limit_seconds=0))
        engine = NewsEngine(settings=Settings(rate_limit_seconds=0), adapters=[adapter])

        self.assertEqual(
            list(inspect.signature(engine.search).parameters),
            ["q", "days", "limit"])
        self.assertEqual(
            list(inspect.signature(engine.sector).parameters), ["name", "wait"])
        self.assertEqual(
            list(inspect.signature(engine.stock).parameters), ["sym", "company"])
        self.assertEqual(list(inspect.signature(engine.market).parameters), [])
        self.assertEqual(list(inspect.signature(engine.warm).parameters), ["names"])

        for result in (
            engine.search("bank"),
            engine.sector("Bank"),
            engine.stock("HDFCBANK", "HDFC Bank Ltd"),
            engine.market(),
        ):
            self.assertIsInstance(result, list)
            self.assertTrue(result)
            item = result[0]
            for field in ("time", "title", "source", "link", "tag", "tags"):
                self.assertIn(field, item)
            self.assertIn(item["tag"], {"RESULTS", "POLICY", "NEWS"})
            self.assertIsInstance(item["tags"], list)
            self.assertIsNotNone(datetime.fromisoformat(item["time"]).tzinfo)
        self.assertEqual(QUERY["Bank"], "bank stocks india OR HDFC bank OR ICICI bank")

    def test_source_adapter_with_mock_http(self):
        adapter = RSSAdapter(http=FakeHTTP(RSS_OK), settings=Settings(rate_limit_seconds=0))
        articles = adapter.fetch("tata steel", 30)
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["title"], "Tata Steel Q2 results")
        self.assertIn("RESULTS", articles[0]["tags"])

    def test_source_adapter_invalid_xml_returns_empty(self):
        adapter = RSSAdapter(http=FakeHTTP(RSS_INVALID), settings=Settings(rate_limit_seconds=0))
        self.assertEqual(adapter.fetch("x", 30), [])

    def test_source_status_reports_health(self):
        article = make_article("Nifty ends higher", "https://a.com/1")
        adapter = FakeAdapter([article], settings=Settings(rate_limit_seconds=0))
        engine = NewsEngine(settings=Settings(rate_limit_seconds=0), adapters=[adapter])
        engine.search("nifty")
        status = engine.source_status()
        self.assertIn("fake", status["sources"])
        self.assertEqual(status["sources"]["fake"]["articles_fetched"], 1)
        self.assertIn("cache", status)


if __name__ == "__main__":
    unittest.main()
