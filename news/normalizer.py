"""Feed parsing, date handling, URL canonicalisation and the standard article
schema shared by every source adapter.

Only the Python standard library is used so the package works with the
project's existing virtualenv (numpy/pandas/tzdata only).
"""
from __future__ import annotations

import hashlib
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from . import config

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

_TRACKING_KEYS = {
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "igshid",
    "mc_cid", "mc_eid", "ocid", "cmpid", "smid", "utm_source", "utm_medium",
    "utm_campaign", "utm_term", "utm_content", "utm_id", "utm_name",
    "utm_reader", "utm_social", "utm_social-type", "utm_brand", "spm",
    "xtor", "at_medium", "at_campaign", "yclid", "_hsenc", "_hsmi",
    "vero_id", "oly_anon_id", "oly_enc_id",
}

_DATE_FORMATS = (
    "%d %b, %Y %z",          # SEBI: 04 Dec, 2026 +0530
    "%d %b, %Y",
    "%d %B, %Y",
    "%d %b %Y %H:%M:%S %z",
    "%d %b %Y %H:%M %z",
    "%d-%b-%Y",
    "%d-%b-%Y %H:%M:%S",
    "%d/%m/%Y",
    "%d/%m/%Y %H:%M:%S",
    "%Y-%m-%d",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d.%m.%Y",
)

_LEADING_LABEL = re.compile(
    r"^(?:video|watch|live|explained|opinion|analysis|breaking|exclusive|"
    r"interview|in pics|photos)\s*[:\-|]\s*",
    re.I,
)
_HTML_SCRIPT = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.I | re.S)
_HTML_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_NUM_COMMA = re.compile(r"(?<=\d),(?=\d{3}\b)")
_DATE_SLASH = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b")


def _local(tag: str) -> str:
    """Lower-case local name, ignoring XML namespaces."""
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _text(elem) -> str:
    return _WS.sub(" ", "".join(elem.itertext())).strip()


def strip_html(value) -> str:
    """Turn a feed description into plain text (no markup, entities decoded)."""
    if value is None:
        return ""
    text = str(value)
    # Feeds often double-encode: &lt;p&gt;...&lt;/p&gt;.
    for _ in range(2):
        text = html.unescape(text)
        text = _HTML_SCRIPT.sub(" ", text)
        text = _HTML_TAG.sub(" ", text)
    return _WS.sub(" ", text).strip()


def _parse_one(value: str) -> datetime | None:
    value = value.strip()
    if not value:
        return None

    # RFC 2822 (RSS pubDate) and a few ISO variants it accepts.
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        pass

    iso = value
    if iso.endswith(("Z", "z")):
        iso = iso[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        pass

    # Remove a trailing timezone name such as "IST" before trying fixed formats.
    cleaned = re.sub(r"\s+(IST|GMT|UTC|EST|EDT)$", "", value, flags=re.I)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt)
        except (TypeError, ValueError):
            continue

    # Last resort: a date with an "at" separator: 04 Dec 2026 at 10:30.
    cleaned = re.sub(r"\s+at\s+", " ", cleaned, flags=re.I)
    for fmt in ("%d %b %Y %H:%M", "%d %B %Y %H:%M", "%b %d %Y %H:%M"):
        try:
            return datetime.strptime(cleaned, fmt)
        except (TypeError, ValueError):
            continue
    return None


def parse_date(value, now: datetime | None = None) -> datetime | None:
    """Parse a feed timestamp into an IST-aware datetime.

    * naive timestamps are assumed to be IST (all sources are Indian);
    * junk/unparseable values return ``None``;
    * timestamps more than ``FUTURE_TOLERANCE_HOURS`` in the future are
      clamped to ``now`` instead of being silently trusted.
    """
    if value is None:
        return None
    raw = str(value)
    if not raw.strip():
        return None
    dt = _parse_one(raw)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    try:
        dt = dt.astimezone(IST)
    except (OverflowError, ValueError):
        return None
    if dt.year < 1990:
        return None
    now = _aware(now or datetime.now(UTC))
    tolerance = timedelta(hours=config.FUTURE_TOLERANCE_HOURS)
    if dt > now + tolerance:
        return now.astimezone(IST)
    return dt


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt


def normalize_url(url: str) -> str:
    """Canonical URL used for exact duplicate detection.

    Lower-cases scheme/host, drops ``www.``, fragments and tracking query
    parameters, sorts the remaining parameters and removes a trailing slash.
    The returned URL is still a working article URL.
    """
    if not url:
        return ""
    value = html.unescape(str(url)).strip()
    if value.startswith("//"):
        value = "https:" + value
    parts = urllib.parse.urlsplit(value)
    if not parts.scheme or not parts.netloc:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return ""
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parts.path or "/"
    path = re.sub(r"/{2,}", "/", path)
    if path != "/":
        path = path.rstrip("/")
    query = []
    for key, val in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if key.lower() in _TRACKING_KEYS or key.lower().startswith("utm_"):
            continue
        query.append((key, val))
    query.sort()
    return urllib.parse.urlunsplit((scheme, host, path, urllib.parse.urlencode(query, doseq=True), ""))


def _known_publishers() -> set[str]:
    names = {meta["label"].lower() for meta in config.SOURCE_DEFS.values()}
    names.update({
        "the economic times", "economic times", "business standard", "mint",
        "livemint", "moneycontrol", "reuters", "bloomberg", "pti", "ani",
        "the hindu", "business line", "financial express", "ndtv profit",
        "cnbc-awaz", "cnbc awaz", "zeebiz", "times of india", "the times of india",
        "hindustan times", "news18", "india today", "the indian express",
        "indian express", "the print", "firstpost", "scroll.in", "deccan herald",
    })
    return names


_KNOWN_PUBLISHERS = _known_publishers()

# Google sometimes puts a subdomain in <source> instead of the publication
# name (e.g. "bfsi.economictimes.indiatimes.com").  Map those back so
# attribution and publisher-based deduplication stay stable.
_SOURCE_HOST_MAP = (
    ("economictimes", "Economic Times"),
    ("livemint", "Mint"),
    ("business-standard", "Business Standard"),
    ("moneycontrol", "Moneycontrol"),
    ("rbi.org.in", "RBI"),
    ("sebi.gov.in", "SEBI"),
    ("pib.gov.in", "PIB"),
    ("nseindia", "NSE"),
    ("bseindia", "BSE"),
    ("reuters", "Reuters"),
    ("bloomberg", "Bloomberg"),
    ("financialexpress", "Financial Express"),
    ("thehindubusinessline", "Business Line"),
    ("businessline", "Business Line"),
    ("ndtvprofit", "NDTV Profit"),
    ("cnbctv18", "CNBC-TV18"),
    ("zeebiz", "Zee Business"),
)


def clean_title(title: str, source: str = "") -> str:
    """Strip markup, leading labels and a publisher suffix from a headline."""
    value = strip_html(title)
    if not value:
        return ""
    value = _LEADING_LABEL.sub("", value).strip()

    src = (source or "").strip()
    suffixes = []
    if src:
        suffixes.append(src)
    suffixes.extend(_KNOWN_PUBLISHERS)
    low = value.lower()
    for name in suffixes:
        if not name:
            continue
        for sep in (" - ", " | ", " – ", " — "):
            tail = (sep + name).lower()
            if low.endswith(tail):
                value = value[: -len(tail)].strip()
                low = value.lower()
                break
        if not value:
            break
    return value.strip(" .,-|–—")


def title_key(title: str, source: str = "") -> str:
    """Normalised headline hash input (stage-2 exact duplicate matching)."""
    value = clean_title(title, source).lower()
    if not value:
        return ""
    value = value.replace("&", " and ")
    value = _NUM_COMMA.sub("", value)
    value = _DATE_SLASH.sub(r"\1 \2 \3", value)
    value = value.replace("%", " percent ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return _WS.sub(" ", value).strip()


def title_tokens(title: str, source: str = "") -> set[str]:
    return {
        token for token in title_key(title, source).split()
        if token not in config.STOPWORDS and len(token) > 1
    }


def publisher_key(source: str, url: str = "") -> str:
    label = (source or "").strip().lower()
    if not label and url:
        host = urllib.parse.urlsplit(url).netloc.lower()
        label = host[4:] if host.startswith("www.") else host
    label = re.sub(r"^the\s+", "", label)
    label = re.sub(r"\b(google news|news|rss|india)\b", " ", label)
    return re.sub(r"[^a-z0-9]+", "", label) or "unknown"


def article_id(url: str, title: str, published_at: str) -> str:
    raw = "|".join((normalize_url(url), title_key(title), published_at or ""))
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:20]


def _meta(meta, key: str, default=None):
    if meta is None:
        return default
    if isinstance(meta, dict):
        return meta.get(key, default)
    return getattr(meta, key, default)


def _clean_source(raw, meta) -> str:
    source = strip_html(raw.get("source") or "")
    if not source:
        source = str(_meta(meta, "source", "") or _meta(meta, "label", "") or "")
    source = source.strip()
    if source.startswith(("http://", "https://")):
        host = urllib.parse.urlsplit(source).netloc.lower()
        source = host[4:] if host.startswith("www.") else host
    if "." in source and " " not in source:
        host = source.lower()
        for needle, label in _SOURCE_HOST_MAP:
            if needle in host:
                source = label
                break
    return source or "Unknown"


def normalize_article(raw: dict, meta, now: datetime | None = None) -> dict | None:
    """Convert one raw feed item into the standard article schema.

    Returns ``None`` for items without a headline or a usable link.  Missing
    publication dates fall back to the fetch time so the article is still
    usable and the output always has an aware ISO-8601 timestamp.
    """
    if not isinstance(raw, dict):
        return None
    source = _clean_source(raw, meta)
    title = clean_title(raw.get("title", ""), source)
    if not title:
        return None

    fetched = _aware(now or datetime.now(UTC)).astimezone(IST)
    date_value = (
        raw.get("pubDate") or raw.get("published") or raw.get("updated")
        or raw.get("date") or raw.get("created")
    )
    published = parse_date(date_value, now=fetched)
    date_missing = published is None
    if published is None:
        published = fetched

    link = (raw.get("link") or raw.get("guid") or "").strip()
    url = normalize_url(link)
    if not url:
        return None

    summary = strip_html(
        raw.get("description") or raw.get("summary") or raw.get("content") or ""
    )
    via = _meta(meta, "via", None)
    official = bool(_meta(meta, "official", False))
    priority = int(_meta(meta, "priority", 50) or 50)
    if isinstance(meta, dict) and meta.get("kind") == "discovery":
        via = via or "Google News"

    published_iso = published.isoformat()
    return {
        "id": article_id(url, title, published_iso),
        "title": title,
        "summary": summary,
        "source": source,
        "published_at": published_iso,
        "fetched_at": fetched.isoformat(),
        "url": url,
        "symbols": [],
        "sectors": [],
        "tags": [],
        "sentiment": None,
        "relevance_score": None,
        "source_priority": priority,
        "related_sources": [],
        "coverage_count": 1,
        "via": via,
        # Internal fields; stripped before articles leave the engine.
        "_url_key": normalize_url(url),
        "_title_key": title_key(title, source),
        "_publisher_key": publisher_key(source, url),
        "_ts": published.timestamp(),
        "_is_official": official,
        "_is_google": bool(via == "Google News" or _meta(meta, "kind") == "discovery"),
        "_date_missing": date_missing,
        "_link_host": urllib.parse.urlsplit(url).netloc.lower(),
    }


# ---------------------------------------------------------------------------
# Feed parsing
# ---------------------------------------------------------------------------
_ITEM_FIELDS = {
    "title", "description", "summary", "content", "encoded", "pubdate",
    "published", "updated", "date", "created", "guid", "id", "source",
    "author", "category", "link",
}


_CANONICAL_KEYS = {
    "pubdate": "pubDate",
    "id": "guid",
    "encoded": "content",
}


def _element_to_raw(elem) -> dict:
    raw = {"categories": []}
    for child in elem:
        key = _local(child.tag)
        if key == "link":
            rel = (child.get("rel") or "alternate").lower()
            href = (child.get("href") or "").strip()
            text = (child.text or "").strip()
            candidate = href or text
            if candidate and (
                "link" not in raw or (rel == "alternate" and raw.get("_link_rel") != "alternate")
            ):
                raw["link"] = candidate
                raw["_link_rel"] = rel
            continue
        if key == "category":
            value = _text(child)
            if value:
                raw["categories"].append(value)
            continue
        if key not in _ITEM_FIELDS:
            continue
        key = _CANONICAL_KEYS.get(key, key)
        value = _text(child)
        if key == "content":
            raw.setdefault("content", value)
        elif key not in raw:
            raw[key] = value
    raw.pop("_link_rel", None)
    if not raw.get("link") and raw.get("guid"):
        raw["link"] = raw["guid"]
    return raw


def parse_feed(data: bytes | str) -> list[dict]:
    """Parse RSS 2.0, RSS 1.0/RDF or Atom bytes into raw item dictionaries.

    Invalid XML returns an empty list instead of raising; a broken publisher
    feed must never take the whole news engine down.
    """
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    if not data:
        return []
    data = data.lstrip(b"\xef\xbb\xbf \t\r\n")
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError):
        return []

    channel = ""
    for child in root:
        if _local(child.tag) in ("channel", "feed"):
            for sub in child:
                if _local(sub.tag) == "title":
                    channel = _text(sub)
                    break
            if channel:
                break

    items = []
    for elem in root.iter():
        if _local(elem.tag) not in ("item", "entry", "article"):
            continue
        raw = _element_to_raw(elem)
        raw["channel"] = channel
        if raw.get("title") or raw.get("link"):
            items.append(raw)
    return items


def clone(value):
    """Cheap recursive copy for JSON-like article structures."""
    if isinstance(value, dict):
        return {key: clone(val) for key, val in value.items()}
    if isinstance(value, list):
        return [clone(item) for item in value]
    if isinstance(value, tuple):
        return tuple(clone(item) for item in value)
    return value
