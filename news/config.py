"""Configuration for the free, multi-source news engine.

Everything here is deliberately dependency-free (stdlib only).  Source flags can
be overridden with environment variables so the dashboard can be started with
extra publishers enabled without editing code.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace

# ---------------------------------------------------------------------------
# Timing / limits
# ---------------------------------------------------------------------------
CACHE_TTL = 900                 # 15 minutes, matching the old sx/news.py cache
SOURCE_CACHE_TTL = 900
STALE_TTL = 7 * 86400           # keep a stale copy for a week for offline fallback
REQUEST_TIMEOUT = 8             # seconds per HTTP request
MAX_RETRIES = 2                 # extra attempts after the first one
RETRY_BACKOFF = 0.6             # seconds; doubles on every retry
RATE_LIMIT_SECONDS = 1.5        # minimum gap between requests to one publisher
MAX_WORKERS = 8
FETCH_LIMIT = 120               # hard cap per source before relevance filtering
DEDUP_WINDOW_HOURS = 48
DEDUP_SIMILARITY = 87           # token-set ratio, 0..100
DEDUP_EVENT_SIMILARITY = 74     # same symbol + same event type may be looser
DEDUP_EVENT_WINDOW_HOURS = 48
FUTURE_TOLERANCE_HOURS = 24     # larger future dates are clamped to now
MAX_BYTES = 5 * 1024 * 1024     # refuse absurd feed bodies

USER_AGENT = "MarketLabNews/1.0 (+local single-user dashboard; RSS headlines only)"
ACCEPT = "application/rss+xml, application/xml, text/xml, application/atom+xml, */*"


def env_flag(name: str, default: bool) -> bool:
    """Read a boolean environment flag (1/true/yes/on)."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, ""))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, ""))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Source registry.  ``enabled`` is the default used when no env/settings
# override is supplied.  Publishers whose terms have not been reviewed are
# deliberately off; official feeds and Google News are on.
# ---------------------------------------------------------------------------
SOURCE_DEFS = {
    "google_news": {
        "label": "Google News",
        "kind": "discovery",
        "official": False,
        "priority": 50,
        "enabled": True,
        "env": "NEWS_ENABLE_GOOGLE_NEWS",
        "notes": "Public Google News RSS search (India edition). Publisher name comes from the item's <source> element; only headlines, summaries and links are stored.",
    },
    "rbi_press": {
        "label": "RBI",
        "kind": "official",
        "official": True,
        "priority": 5,
        "enabled": True,
        "env": "NEWS_ENABLE_RBI",
        "notes": "Official RBI press-release RSS feed.",
    },
    "rbi_notifications": {
        "label": "RBI",
        "kind": "official",
        "official": True,
        "priority": 5,
        "enabled": True,
        "env": "NEWS_ENABLE_RBI",
        "notes": "Official RBI notifications RSS feed.",
    },
    "sebi": {
        "label": "SEBI",
        "kind": "official",
        "official": True,
        "priority": 5,
        "enabled": True,
        "env": "NEWS_ENABLE_SEBI",
        "notes": "Official SEBI RSS feed.",
    },
    "economic_times": {
        "label": "Economic Times",
        "kind": "publisher",
        "official": False,
        "priority": 20,
        "enabled": False,
        "env": "NEWS_ENABLE_ECONOMIC_TIMES",
        "notes": "Public ET markets RSS. Feed validated (HTTP 200); default off pending review of publisher RSS/redistribution terms.",
    },
    "mint": {
        "label": "Mint",
        "kind": "publisher",
        "official": False,
        "priority": 20,
        "enabled": False,
        "env": "NEWS_ENABLE_MINT",
        "notes": "Public Mint markets/companies RSS. Feeds validated (HTTP 200); default off because Mint's personal-use RSS terms must not be assumed to permit dashboard redistribution.",
    },
    "business_standard": {
        "label": "Business Standard",
        "kind": "publisher",
        "official": False,
        "priority": 20,
        "enabled": False,
        "env": "NEWS_ENABLE_BUSINESS_STANDARD",
        "notes": "Public markets RSS. Returned HTTP 403 from this network during validation and terms review is pending; default off.",
    },
    "moneycontrol": {
        "label": "Moneycontrol",
        "kind": "publisher",
        "official": False,
        "priority": 25,
        "enabled": False,
        "env": "NEWS_ENABLE_MONEYCONTROL",
        "notes": "Legacy latest-news RSS. Valid XML, but treat as experimental: the feed can be stale and its terms are not confirmed; default off.",
    },
    "pib": {
        "label": "PIB",
        "kind": "official",
        "official": True,
        "priority": 10,
        "enabled": False,
        "env": "NEWS_ENABLE_PIB",
        "notes": "PIB RSS. The English endpoint was not found during validation; the working feed is Hindi-only and has no pubDate, so it is default off.",
    },
    "upstox_news": {
        "label": "Upstox",
        "kind": "publisher",
        "official": False,
        "priority": 30,
        "enabled": False,
        "env": "NEWS_ENABLE_UPSTOX",
        "notes": "Upstox market-news API. Access/free-use terms could not be confirmed; optional adapter only, no request is made unless explicitly enabled and configured.",
    },
    "nse_announcements": {
        "label": "NSE",
        "kind": "official",
        "official": True,
        "priority": 5,
        "enabled": False,
        "env": "NEWS_ENABLE_NSE",
        "notes": "NSE corporate announcements have no supported free RSS/API. Documented future integration; adapter intentionally returns no items.",
    },
    "bse_announcements": {
        "label": "BSE",
        "kind": "official",
        "official": True,
        "priority": 5,
        "enabled": False,
        "env": "NEWS_ENABLE_BSE",
        "notes": "BSE corporate announcements have no supported free RSS/API. Documented future integration; adapter intentionally returns no items.",
    },
}

# The original sx/news.py query dictionary is preserved verbatim.  It is the
# source of truth for sector searches and is re-exported by sx/news.py.
QUERY = {
    "Railways": "railway stocks OR IRCTC OR RVNL OR IRFC",
    "Energy": "power stocks OR oil gas stocks india OR coal india OR ntpc",
    "Infra": "infrastructure stocks india OR L&T order",
    "Cons Durables": "consumer durables stocks india OR dixon OR voltas OR havells",
    "Metal": "metal stocks india OR tata steel OR hindalco OR jsw steel",
    "Tourism": "hotel stocks india OR indigo OR tourism stocks",
    "Defence": "defence stocks india OR HAL OR BEL OR mazagon dock",
    "Auto": "auto stocks india OR maruti OR tata motors sales",
    "Chemicals": "chemical stocks india",
    "PSU Bank": "psu bank stocks OR SBI OR bank of baroda",
    "Cap Markets": "BSE share OR CDSL OR MCX OR capital market stocks",
    "Realty": "realty stocks india OR DLF OR godrej properties",
    "FMCG": "fmcg stocks india OR HUL OR ITC OR nestle india",
    "Fin Services": "nbfc stocks india OR bajaj finance",
    "Healthcare": "hospital stocks india OR apollo hospitals OR max healthcare",
    "IT": "IT stocks india OR infosys OR tcs OR wipro",
    "Bank": "bank stocks india OR HDFC bank OR ICICI bank",
    "Pharma": "pharma stocks india OR sun pharma OR usfda",
    "Media": "media stocks india OR zee OR sun tv OR PVR",
    "Cement": "cement stocks india OR ultratech OR ambuja",
}

MARKET_QUERY = 'sensex OR nifty OR "stock market" india'

# Sector relevance vocabulary.  Terms are matched case-insensitively against
# the headline + summary.  Deliberately fairly specific so a general market
# feed can be filtered down to a sector.
SECTOR_TERMS = {
    "Railways": ["railway", "railways", "rail", "irctc", "rvnl", "irfc", "railtel", "ircon", "rites", "concor", "beml", "titagarh", "wagon", "locomotive", "coach", "kavach", "track", "indian railways"],
    "Energy": ["energy", "power", "electricity", "oil", "gas", "crude", "coal", "ntpc", "ongc", "bpcl", "hpcl", "iocl", "adani green", "tata power", "renewable", "solar", "wind", "refinery", "lng", "cng", "petrol", "diesel"],
    "Infra": ["infrastructure", "construction", "l&t", "larsen", "order", "highway", "road", "bridge", "port", "airport", "metro", "engineering", "epc", "project", "tender", "irb", "gvk", "nbcc", "rvnl"],
    "Cons Durables": ["consumer durable", "consumer durables", "durables", "dixon", "voltas", "havells", "blue star", "air conditioner", "refrigerator", "washing machine", "appliance", "electronics", "fan", "kitchen", "tv", "ac", "crompton", "whirlpool"],
    "Metal": ["metal", "steel", "aluminium", "aluminum", "copper", "zinc", "iron ore", "tata steel", "hindalco", "jsw", "vedanta", "sail", "nmdc", "jindal", "mining", "smelting", "hot rolled", "cold rolled"],
    "Tourism": ["tourism", "hotel", "hospitality", "airline", "indigo", "spicejet", "travel", "restaurant", "airport", "resort", "oyo", "easemytrip", "lemon tree", "chalet", "safari", "irctc", "makemytrip"],
    "Defence": ["defence", "defense", "hal", "bel", "bharat electronics", "mazagon", "garden reach", "shipbuilding", "missile", "fighter jet", "drone", "armour", "artillery", "bdl", "solar industries", "border", "naval", "aerospace"],
    "Auto": ["auto", "automobile", "car", "suv", "two-wheeler", "scooter", "motorcycle", "maruti", "tata motors", "mahindra", "hyundai", "bajaj auto", "hero motocorp", "tvs motor", "eicher", "ashok leyland", "ev", "electric vehicle", "tractor", "passenger vehicle", "commercial vehicle"],
    "Chemicals": ["chemical", "chemicals", "specialty chemical", "agrochemical", "fertilizer", "fertiliser", "pesticide", "dye", "pigment", "paint", "srf", "pidilite", "deepak nitrite", "atul", "navin fluorine", "tatva chintan", "aarti industries"],
    "PSU Bank": ["psu bank", "public sector bank", "sbi", "state bank", "bank of baroda", "punjab national bank", "pnb", "canara bank", "union bank", "indian bank", "bank of india", "central bank", "iob", "uco bank"],
    "Cap Markets": ["capital market", "capital markets", "stock exchange", "broker", "broking", "demat", "depository", "cdsl", "bse", "mcx", "nse", "angel one", "zerodha", "motilal oswal", "iifl", "amc", "mutual fund", "asset management", "sebi", "derivative", "f&o", "ipo"],
    "Realty": ["realty", "real estate", "property", "housing", "dlf", "godrej properties", "oberoi realty", "lodha", "macrotech", "prestige", "brigade", "sobha", "phoenix mills", "residential", "commercial", "rent", "lease", "home sales"],
    "FMCG": ["fmcg", "consumer goods", "hul", "hindustan unilever", "itc", "nestle", "britannia", "dabur", "marico", "godrej consumer", "colgate", "tata consumer", "emami", "food", "beverage", "soap", "shampoo", "cigarette", "rural demand"],
    "Fin Services": ["financial services", "nbfc", "bajaj finance", "bajaj finserv", "chola", "cholamandalam", "muthoot", "shriram", "insurance", "hdfc amc", "lic", "policy", "loan", "credit", "lending", "microfinance", "gold loan", "housing finance"],
    "Healthcare": ["healthcare", "hospital", "apollo hospitals", "max healthcare", "fortis", "narayana", "medanta", "diagnostics", "pathology", "clinic", "health insurance", "pharmacy", "medical"],
    "IT": ["information technology", "it services", "software", "infosys", "tcs", "wipro", "hcl tech", "tech mahindra", "ltimindtree", "l&t infotech", "persistent", "coforge", "mphasis", "digital", "cloud", "ai", "deal", "contract", "rupee", "visa"],
    "Bank": ["bank", "banking", "hdfc bank", "icici bank", "axis bank", "kotak", "yes bank", "idfc first", "federal bank", "indusind", "rbi", "repo", "npa", "credit growth", "deposit", "lending", "interest rate", "casa", "net interest margin"],
    "Pharma": ["pharma", "pharmaceutical", "drug", "usfda", "us fda", "sun pharma", "dr reddy", "cipla", "divi", "lupin", "aurobindo", "torrent pharma", "zydus", "glenmark", "api", "formulation", "import alert", "generic", "clinical trial"],
    "Media": ["media", "entertainment", "zee", "sun tv", "pvr", "inox", "network18", "tv18", "ndtv", "times network", "disney", "hotstar", "ott", "advertising", "subscription", "film", "cinema", "broadcast", "box office"],
    "Cement": ["cement", "ultratech", "ambuja", "acc", "shree cement", "dalmia", "jk cement", "ramco", "birla", "construction material", "clinker", "limestone", "ready mix", "cement price"],
}

# Common abbreviations/aliases.  Symbols from data/classification.json and, when
# the dashboard has loaded it, sx.universe.U["list"] add more coverage at runtime.
STOCK_ALIASES = {
    "RELIANCE": ["reliance", "ril", "jio", "reliance industries", "jio platforms", "reliance retail"],
    "TCS": ["tcs", "tata consultancy"],
    "INFY": ["infosys", "infy"],
    "WIPRO": ["wipro"],
    "HCLTECH": ["hcl tech", "hcl technologies"],
    "TECHM": ["tech mahindra"],
    "HDFCBANK": ["hdfc bank"],
    "ICICIBANK": ["icici bank"],
    "SBIN": ["sbi", "state bank of india"],
    "AXISBANK": ["axis bank"],
    "KOTAKBANK": ["kotak bank", "kotak mahindra bank"],
    "INDUSINDBK": ["indusind bank"],
    "BANKBARODA": ["bank of baroda", "bob"],
    "PNB": ["punjab national bank"],
    "CANBK": ["canara bank"],
    "ITC": ["itc"],
    "HINDUNILVR": ["hul", "hindustan unilever"],
    "NESTLEIND": ["nestle india"],
    "BRITANNIA": ["britannia"],
    "DABUR": ["dabur"],
    "MARICO": ["marico"],
    "GODREJCP": ["godrej consumer"],
    "TATACONSUM": ["tata consumer"],
    "LT": ["l&t", "larsen & toubro", "larsen and toubro"],
    "TATASTEEL": ["tata steel"],
    "HINDALCO": ["hindalco"],
    "JSWSTEEL": ["jsw steel"],
    "VEDL": ["vedanta"],
    "SAIL": ["sail", "steel authority"],
    "NMDC": ["nmdc"],
    "MARUTI": ["maruti", "maruti suzuki"],
    "TATAMOTORS": ["tata motors"],
    "M&M": ["mahindra & mahindra", "mahindra and mahindra", "m&m"],
    "BAJAJ-AUTO": ["bajaj auto"],
    "HEROMOTOCO": ["hero motocorp"],
    "TVSMOTOR": ["tvs motor"],
    "EICHERMOT": ["eicher motors"],
    "ASHOKLEY": ["ashok leyland"],
    "SUNPHARMA": ["sun pharma"],
    "DRREDDY": ["dr reddy", "dr. reddy"],
    "CIPLA": ["cipla"],
    "DIVISLAB": ["divi", "divis laboratories"],
    "LUPIN": ["lupin"],
    "AUROPHARMA": ["aurobindo pharma"],
    "BIOCON": ["biocon"],
    "APOLLOHOSP": ["apollo hospitals"],
    "MAXHEALTH": ["max healthcare"],
    "FORTIS": ["fortis"],
    "BHARTIARTL": ["bharti airtel", "airtel"],
    "IDEA": ["vodafone idea"],
    "ZOMATO": ["zomato", "eternal"],
    "PAYTM": ["paytm", "one97"],
    "NYKAA": ["nykaa", "fsn e-commerce"],
    "DMART": ["dmart", "avenue supermarts"],
    "TRENT": ["trent", "westside"],
    "DLF": ["dlf"],
    "GODREJPROP": ["godrej properties"],
    "OBEROIRLTY": ["oberoi realty"],
    "LODHA": ["lodha", "macrotech"],
    "PRESTIGE": ["prestige estates"],
    "IRCTC": ["irctc"],
    "IRFC": ["irfc"],
    "RVNL": ["rvnl", "rail vikas"],
    "IRCON": ["ircon"],
    "CONCOR": ["concor"],
    "BEML": ["beml"],
    "HAL": ["hal", "hindustan aeronautics"],
    "BEL": ["bel", "bharat electronics"],
    "MAZDOCK": ["mazagon dock", "mazdock"],
    "GRSE": ["garden reach", "grse"],
    "BDL": ["bharat dynamics", "bdl"],
    "NTPC": ["ntpc"],
    "POWERGRID": ["power grid", "powergrid"],
    "ONGC": ["ongc"],
    "COALINDIA": ["coal india"],
    "BPCL": ["bpcl", "bharat petroleum"],
    "IOC": ["iocl", "indian oil"],
    "HPCL": ["hpcl", "hindustan petroleum"],
    "ADANIGREEN": ["adani green"],
    "ADANIPORTS": ["adani ports"],
    "ADANIENT": ["adani enterprises"],
    "TATAPOWER": ["tata power"],
    "SUZLON": ["suzlon"],
    "BSE": ["bse", "bombay stock exchange"],
    "CDSL": ["cdsl"],
    "MCX": ["mcx"],
    "ANGELONE": ["angel one"],
    "MUTHOOTFIN": ["muthoot"],
    "CHOLAFIN": ["chola", "cholamandalam"],
    "BAJFINANCE": ["bajaj finance"],
    "BAJAJFINSV": ["bajaj finserv"],
    "SBILIFE": ["sbi life"],
    "HDFCLIFE": ["hdfc life"],
    "ICICIGI": ["icici lombard"],
    "LICI": ["lic", "life insurance corporation"],
    "ULTRACEMCO": ["ultratech", "ultratech cement"],
    "AMBUJACEM": ["ambuja"],
    "ACC": ["acc"],
    "SHREECEM": ["shree cement"],
    "DALBHARAT": ["dalmia bharat", "dalmia cement"],
    "JKCEMENT": ["jk cement"],
    "SRF": ["srf"],
    "PIDILITIND": ["pidilite"],
    "DEEPAKNTR": ["deepak nitrite"],
    "ATUL": ["atul"],
    "NAVINFLUOR": ["navin fluorine"],
    "ZEE": ["zee", "zee entertainment"],
    "SUNTV": ["sun tv"],
    "PVRINOX": ["pvr", "inox", "pvr inox"],
    "DIXON": ["dixon"],
    "VOLTAS": ["voltas"],
    "HAVELLS": ["havells"],
    "BLUESTARCO": ["blue star"],
    "CROMPTON": ["crompton"],
    "WHIRLPOOL": ["whirlpool"],
    "INDIGO": ["indigo", "interglobe aviation"],
    "SPICEJET": ["spicejet"],
    "EIHOTEL": ["eih", "oberoi hotels"],
    "LEMONTREE": ["lemon tree"],
    "CHALET": ["chalet hotels"],
    "EASEMYTRIP": ["easemytrip"],
}

# Symbols that are too ambiguous in free text to match case-insensitively.
AMBIGUOUS_SYMBOLS = {
    "IT", "M", "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L",
    "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z", "IDEA",
    "VI", "ACE", "ALL", "ARE", "BEST", "CARE", "CM", "DNA", "EMKAY", "GENUS",
    "GLOBAL", "GOOD", "GREEN", "HAPPY", "INDIA", "JUST", "KIMS", "LAND",
    "LIFE", "MAX", "MEDIA", "METRO", "MIND", "MOTION", "NATURAL", "NEW",
    "OM", "ONE", "OR", "PRIME", "RAIN", "RALLIS", "SAFE", "SMART", "STAR",
    "SUN", "SUPER", "TATA", "TEAM", "TIME", "UNION", "UNITED", "VIP", "WEL",
    "WEST", "YES",
}

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "have", "in", "is", "it", "its", "of", "on", "or", "said", "says", "that",
    "the", "this", "to", "was", "will", "with", "after", "before", "amid",
    "could", "may", "more", "than", "into", "over", "up", "out", "new",
    "stock", "stocks", "share", "shares", "market", "markets", "india",
    "indian", "news", "today", "latest", "company", "companies", "firm",
}


@dataclass(frozen=True)
class Settings:
    """Runtime knobs.  Frozen so it is safe to share between threads."""

    cache_ttl: int = CACHE_TTL
    source_cache_ttl: int = SOURCE_CACHE_TTL
    stale_ttl: int = STALE_TTL
    request_timeout: int = REQUEST_TIMEOUT
    max_retries: int = MAX_RETRIES
    retry_backoff: float = RETRY_BACKOFF
    rate_limit_seconds: float = RATE_LIMIT_SECONDS
    max_workers: int = MAX_WORKERS
    fetch_limit: int = FETCH_LIMIT
    dedup_window_hours: int = DEDUP_WINDOW_HOURS
    dedup_similarity: int = DEDUP_SIMILARITY
    dedup_event_similarity: int = DEDUP_EVENT_SIMILARITY
    dedup_event_window_hours: int = DEDUP_EVENT_WINDOW_HOURS
    future_tolerance_hours: int = FUTURE_TOLERANCE_HOURS
    enabled: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        enabled = {
            name: env_flag(meta["env"], meta["enabled"])
            for name, meta in SOURCE_DEFS.items()
        }
        return cls(
            cache_ttl=_env_int("NEWS_CACHE_TTL", CACHE_TTL),
            source_cache_ttl=_env_int("NEWS_SOURCE_CACHE_TTL", SOURCE_CACHE_TTL),
            stale_ttl=_env_int("NEWS_STALE_TTL", STALE_TTL),
            request_timeout=_env_int("NEWS_REQUEST_TIMEOUT", REQUEST_TIMEOUT),
            max_retries=_env_int("NEWS_MAX_RETRIES", MAX_RETRIES),
            retry_backoff=_env_float("NEWS_RETRY_BACKOFF", RETRY_BACKOFF),
            rate_limit_seconds=_env_float("NEWS_RATE_LIMIT", RATE_LIMIT_SECONDS),
            max_workers=_env_int("NEWS_MAX_WORKERS", MAX_WORKERS),
            fetch_limit=_env_int("NEWS_FETCH_LIMIT", FETCH_LIMIT),
            dedup_window_hours=_env_int("NEWS_DEDUP_WINDOW_HOURS", DEDUP_WINDOW_HOURS),
            dedup_similarity=_env_int("NEWS_DEDUP_THRESHOLD", DEDUP_SIMILARITY),
            dedup_event_similarity=_env_int("NEWS_DEDUP_EVENT_THRESHOLD", DEDUP_EVENT_SIMILARITY),
            dedup_event_window_hours=_env_int("NEWS_DEDUP_EVENT_WINDOW_HOURS", DEDUP_EVENT_WINDOW_HOURS),
            future_tolerance_hours=_env_int("NEWS_FUTURE_TOLERANCE_HOURS", FUTURE_TOLERANCE_HOURS),
            enabled=enabled,
        )

    def with_enabled(self, overrides: dict) -> "Settings":
        merged = dict(self.enabled)
        merged.update(overrides or {})
        return replace(self, enabled=merged)

    def public(self) -> dict:
        """JSON-safe settings summary for source_status()."""
        return {
            "cache_ttl": self.cache_ttl,
            "source_cache_ttl": self.source_cache_ttl,
            "stale_ttl": self.stale_ttl,
            "request_timeout": self.request_timeout,
            "max_retries": self.max_retries,
            "rate_limit_seconds": self.rate_limit_seconds,
            "dedup_window_hours": self.dedup_window_hours,
            "dedup_similarity": self.dedup_similarity,
            "dedup_event_similarity": self.dedup_event_similarity,
            "future_tolerance_hours": self.future_tolerance_hours,
        }
