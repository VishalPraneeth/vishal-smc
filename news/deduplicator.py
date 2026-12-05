"""Multi-stage duplicate detection.

1. canonical URL
2. normalised headline
3. headline similarity inside a rolling time window
4. event-level matching (same company + same event type + close in time)
5. canonical selection and source-preservation metadata

The similarity fallback is implemented with ``difflib`` so no new dependency is
needed.  If RapidFuzz is already installed it is used automatically.
"""
from __future__ import annotations

import difflib
import re

from . import classifier
from .normalizer import clone, title_key, title_tokens

try:  # optional; the project deliberately does not add it to requirements.txt
    from rapidfuzz import fuzz as _fuzz
except Exception:  # pragma: no cover - depends on the local environment
    _fuzz = None

# Broad thematic tags (COMMODITY, MACROECONOMICS, POLICY, GLOBAL_MARKETS) are
# intentionally excluded: two different Tata Steel stories both mention steel
# and would otherwise look like the same event.
_EVENT_TAGS = {
    "RESULTS", "ORDER_WIN", "MERGER_ACQUISITION", "MANAGEMENT", "DIVIDEND",
    "FUNDRAISING", "LITIGATION", "REGULATORY", "BROKERAGE",
}

_EVENT_CACHE: dict[str, set[str]] = {}


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio() * 100.0


def _token_set_ratio(a: str, b: str) -> float:
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return 0.0
    inter = ta & tb
    a_only = ta - tb
    b_only = tb - ta
    base = " ".join(sorted(inter))
    left = (base + " " + " ".join(sorted(a_only))).strip()
    right = (base + " " + " ".join(sorted(b_only))).strip()
    return max(_ratio(left, right), _ratio(left, base), _ratio(right, base))


def _token_sort_ratio(a: str, b: str) -> float:
    ta = " ".join(sorted(title_tokens(a)))
    tb = " ".join(sorted(title_tokens(b)))
    if not ta or not tb:
        return 0.0
    return _ratio(ta, tb)


def headline_similarity(a: str, b: str) -> float:
    """0..100 headline similarity, using RapidFuzz when available."""
    if not a or not b:
        return 0.0
    if _fuzz is not None:
        try:
            return max(
                float(_fuzz.token_set_ratio(a, b)),
                float(_fuzz.token_sort_ratio(a, b)),
            )
        except Exception:
            pass
    return max(_token_set_ratio(a, b), _token_sort_ratio(a, b))


def event_keys(text: str) -> set[str]:
    """Specific event labels in a headline (CORPORATE alone is ignored)."""
    value = text or ""
    cached = _EVENT_CACHE.get(value)
    if cached is not None:
        return cached
    tags = {
        tag for tag, pattern in classifier.TAG_PATTERNS.items()
        if pattern.search(value)
    }
    keys = tags & _EVENT_TAGS
    _EVENT_CACHE[value] = keys
    return keys


def _entities(article: dict) -> set[str]:
    return set(article.get("symbols") or ())


def _canonical_rank(article: dict):
    """Lower is better: official, direct publisher URL, lower priority, newer."""
    official = 0 if article.get("_is_official") else 1
    google = 1 if article.get("_is_google") else 0
    priority = int(article.get("source_priority") or 50)
    ts = float(article.get("_ts") or 0.0)
    return (official, google, priority, -ts)


def _source_entry(article: dict) -> dict:
    entry = {
        "source": article.get("source") or "Unknown",
        "url": article.get("url") or "",
        "publisher": article.get("_publisher_key") or "",
    }
    if article.get("via"):
        entry["via"] = article["via"]
    return entry


def _merge(canon: dict, dup: dict) -> None:
    """Merge ``dup`` into ``canon`` while preserving publisher references."""
    # A direct publisher URL is better than a Google News redirect, even when
    # the canonical article arrived first (e.g. from Google discovery).
    canon_host = canon.get("_link_host") or ""
    dup_host = dup.get("_link_host") or ""
    canon_google = canon.get("_is_google") or "news.google." in canon_host
    dup_google = dup.get("_is_google") or "news.google." in dup_host
    if canon_google and not dup_google:
        canon["url"] = dup.get("url") or canon["url"]
        canon["_url_key"] = dup.get("_url_key") or canon.get("_url_key")
        canon["_link_host"] = dup_host
        canon["_is_google"] = False
        canon["via"] = dup.get("via")

    publishers = canon.setdefault("_publishers", set())
    publishers.add(canon.get("_publisher_key") or "")
    publishers.add(dup.get("_publisher_key") or "")

    related = canon.setdefault("related_sources", [])
    seen = {(item.get("publisher"), item.get("url")) for item in related}
    canon_pub = canon.get("_publisher_key")
    canon_url = canon.get("url")
    entry = _source_entry(dup)
    key = (entry.get("publisher"), entry.get("url"))
    # Keep the reference when the publisher differs even if two outlets point
    # at the same canonical URL; skip only an exact publisher+URL repeat.
    if key not in seen and not (
        entry.get("publisher") == canon_pub and entry.get("url") == canon_url
    ):
        related.append(entry)
        seen.add(key)
    for item in dup.get("related_sources") or []:
        key = (item.get("publisher"), item.get("url"))
        if key not in seen and not (
            item.get("publisher") == canon_pub and item.get("url") == canon_url
        ):
            related.append(clone(item))
            seen.add(key)

    # Keep the fuller summary/title if the canonical one is empty.
    if not canon.get("summary") and dup.get("summary"):
        canon["summary"] = dup["summary"]
    if len(dup.get("summary") or "") > len(canon.get("summary") or ""):
        canon["summary"] = dup["summary"]

    # Union the additive fields so the canonical article reflects every label
    # and entity discovered across publishers.
    canon["symbols"] = sorted(set(canon.get("symbols") or []) | set(dup.get("symbols") or []))
    canon["sectors"] = sorted(set(canon.get("sectors") or []) | set(dup.get("sectors") or []))
    tags = set(canon.get("tags") or []) | set(dup.get("tags") or [])
    tags.discard("NEWS")
    if not tags:
        tags = {"NEWS"}
    canon["tags"] = [tag for tag in classifier.TAG_ORDER if tag in tags]
    scores = [s for s in (canon.get("relevance_score"), dup.get("relevance_score")) if s is not None]
    canon["relevance_score"] = max(scores) if scores else None
    if dup.get("_context_hit"):
        canon["_context_hit"] = True

    canon["_publishers"] = publishers
    canon["coverage_count"] = max(1, len({p for p in publishers if p}))
    # Useful for the next stage: remember all titles/urls this event covers.
    canon.setdefault("_seen_urls", set()).add(dup.get("_url_key") or "")
    canon.setdefault("_seen_titles", set()).add(dup.get("_title_key") or "")


def _match(article: dict, candidate: dict, settings) -> tuple[bool, float, str]:
    """Return (is_match, similarity, reason) against one canonical article."""
    if not article.get("_ts") or not candidate.get("_ts"):
        return False, 0.0, ""
    age = abs(float(article["_ts"]) - float(candidate["_ts"]))
    window = float(settings.dedup_window_hours) * 3600.0
    if age > window:
        return False, 0.0, ""

    similarity = headline_similarity(article.get("title", ""), candidate.get("title", ""))
    if similarity >= settings.dedup_similarity:
        return True, similarity, "similarity"

    # Stage 4: same company + same event type + looser similarity.  Requiring
    # both the entity and the event type prevents "Tata Steel Q2 results" from
    # swallowing "Tata Steel bags an order".
    if similarity >= settings.dedup_event_similarity:
        if _entities(article) & _entities(candidate):
            events = event_keys(article.get("title", "")) & event_keys(candidate.get("title", ""))
            if events and age <= float(settings.dedup_event_window_hours) * 3600.0:
                return True, similarity, "event:" + ",".join(sorted(events))
    return False, similarity, ""


def dedupe(
    articles: list[dict],
    settings,
    now: float | None = None,
) -> list[dict]:
    """Collapse duplicate stories and return canonical articles."""
    items = []
    for article in articles or []:
        if not isinstance(article, dict):
            continue
        if not article.get("title") or not article.get("url"):
            continue
        item = clone(article)
        item.setdefault("_publishers", {item.get("_publisher_key") or ""})
        item.setdefault("coverage_count", 1)
        item.setdefault("related_sources", [])
        item.setdefault("_seen_urls", set())
        item.setdefault("_seen_titles", set())
        items.append(item)

    # Best canonical candidates first.  Similarity matching still works when a
    # later duplicate is the better source, because _merge upgrades the URL.
    items.sort(key=_canonical_rank)

    kept: list[dict] = []
    by_url: dict[str, dict] = {}
    by_title: dict[str, dict] = {}

    for article in items:
        url_key = article.get("_url_key") or ""
        title = article.get("_title_key") or title_key(article.get("title", ""))

        match = by_url.get(url_key) if url_key else None
        if match is None and title:
            match = by_title.get(title)
        if match is None:
            best = None
            best_similarity = -1.0
            best_reason = ""
            for candidate in kept:
                ok, similarity, reason = _match(article, candidate, settings)
                if ok and similarity > best_similarity:
                    best = candidate
                    best_similarity = similarity
                    best_reason = reason
            match = best

        if match is not None:
            _merge(match, article)
            if url_key:
                by_url[url_key] = match
            if title:
                by_title[title] = match
            for key in article.get("_seen_urls") or ():
                if key:
                    by_url[key] = match
            for key in article.get("_seen_titles") or ():
                if key:
                    by_title[key] = match
            continue

        kept.append(article)
        if url_key:
            by_url[url_key] = article
        if title:
            by_title[title] = article

    for article in kept:
        publishers = {p for p in (article.get("_publishers") or set()) if p}
        article["coverage_count"] = max(1, len(publishers))
        # De-duplicate related source entries and drop blanks.
        cleaned = []
        seen = set()
        for item in article.get("related_sources") or []:
            key = (item.get("publisher"), item.get("url"))
            if not item.get("url") or key in seen:
                continue
            seen.add(key)
            cleaned.append(item)
        article["related_sources"] = cleaned

    return kept
