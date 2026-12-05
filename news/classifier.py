"""Rule-based multi-label classification plus stock/sector relevance.

The classifier is intentionally simple and deterministic: regex rules for tags,
then symbol/company aliases and sector vocabulary for relevance.  It can be
replaced or extended without touching the fetch/dedup layers.
"""
from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from pathlib import Path

from . import config
from .normalizer import clone, title_key

TAG_ORDER = [
    "RESULTS", "POLICY", "REGULATORY", "CORPORATE", "ORDER_WIN",
    "MERGER_ACQUISITION", "MANAGEMENT", "BROKERAGE", "COMMODITY",
    "GLOBAL_MARKETS", "MACROECONOMICS", "DIVIDEND", "FUNDRAISING",
    "LITIGATION", "NEWS",
]

_CORPORATE_EVENTS = {
    "RESULTS", "ORDER_WIN", "MERGER_ACQUISITION", "MANAGEMENT",
    "DIVIDEND", "FUNDRAISING", "LITIGATION", "BROKERAGE",
}

TAG_PATTERNS = {
    "RESULTS": re.compile(
        r"\b(q[1-4]|quarter|quarterly|results?|earnings?|net profit|"
        r"profit (?:rises?|falls?|jumps?|drops?|up|down|growth)|pat|revenue|"
        r"ebitda|net income|topline|bottomline|margin|fy2\d)\b", re.I),
    "POLICY": re.compile(
        r"\b(policy|government|govt|ministry|minister|budget|cabinet|"
        r"parliament|centre|subsid(?:y|ies)|tariff|gst|duty|customs|fdi|"
        r"pli|privatisation|privatization|disinvestment|reform|regulation|"
        r"regulatory)\b|\brbi\b|\bsebi\b", re.I),
    "REGULATORY": re.compile(
        r"\b(sebi|rbi|irdai|pfrda|amfi|regulator|regulatory|penalt(?:y|ies)|"
        r"fine|notice|ban|compliance|circular|directive|guidelines?|probe|"
        r"investigation|insider|fraud)\b", re.I),
    "ORDER_WIN": re.compile(
        r"\b(bags?|wins?|secures?|awarded|award|order|contract|tender|loi|"
        r"letter of award|mou)\b", re.I),
    "MERGER_ACQUISITION": re.compile(
        r"\b(merger|merges?|acquisition|acquires?|acquired|buyout|takeover|"
        r"stake|demerger|amalgamation|joint venture|jv)\b", re.I),
    "MANAGEMENT": re.compile(
        r"\b(ceo|cfo|coo|cto|managing director|md|chairman|appoints?|"
        r"appointed|resigns?|resignation|steps down|quits|leadership|"
        r"management change|whole-time director)\b", re.I),
    "BROKERAGE": re.compile(
        r"\b(broker|broking|target price|price target|rating|upgrade|"
        r"downgrade|buy|sell|hold|accumulate|outperform|underperform|"
        r"initiates? coverage|neutral)\b", re.I),
    "COMMODITY": re.compile(
        r"\b(crude|brent|wti|gold|silver|copper|aluminium|aluminum|steel|"
        r"iron ore|coal|natural gas|zinc|nickel|commodity|commodities|"
        r"opec)\b", re.I),
    "GLOBAL_MARKETS": re.compile(
        r"\b(wall street|dow|s&p|nasdaq|ftse|nikkei|hang seng|us markets?|"
        r"global markets?|federal reserve|fed|ecb|boj|yuan|dollar index)\b",
        re.I),
    "MACROECONOMICS": re.compile(
        r"\b(inflation|cpi|wpi|gdp|iip|pmi|fiscal deficit|current account|"
        r"trade deficit|rupee|monetary policy|repo rate|reverse repo|"
        r"interest rate|unemployment|industrial production|trade data|"
        r"exports?|imports?)\b", re.I),
    "DIVIDEND": re.compile(
        r"\b(dividend|payout|record date|ex-dividend|bonus issue|stock split|"
        r"buyback)\b", re.I),
    "FUNDRAISING": re.compile(
        r"\b(ipo|qip|rights issue|fund ?rais(?:e|ing)|preferential allotment|"
        r"private placement|ncd|debenture|bond issue|borrowing|capital raise|"
        r"equity raise|fpo|ofs|offer for sale)\b", re.I),
    "LITIGATION": re.compile(
        r"\b(court|lawsuit|legal|litigation|tribunal|nclt|nclat|arbitration|"
        r"case|probe|investigation|raid|ed|cbi|sfio|fraud|scam|insolvency|"
        r"bankruptcy)\b", re.I),
}

SECTOR_REGULATORS = {
    "Bank": ["rbi", "repo", "interest rate", "npa", "credit", "deposit"],
    "PSU Bank": ["rbi", "repo", "interest rate", "npa", "credit"],
    "Fin Services": ["rbi", "sebi", "nbfc", "interest rate", "lending"],
    "Cap Markets": ["sebi", "f&o", "derivative", "ipo", "broker", "demat"],
    "Realty": ["rbi", "home loan", "interest rate", "stamp duty"],
    "Auto": ["rbi", "interest rate", "gst", "subsidy"],
    "Metal": ["gst", "import duty", "export duty", "safeguard duty"],
    "Pharma": ["usfda", "us fda", "import alert", "drug price", "nppa"],
    "Energy": ["oil ministry", "gas price", "opec", "crude"],
    "Defence": ["defence ministry", "defense ministry", "drdo", "procurement", "make in india"],
    "Railways": ["railway ministry", "railway board", "capex"],
    "Cement": ["gst", "construction", "infrastructure"],
    "IT": ["visa", "h-1b", "rupee", "sez"],
    "FMCG": ["gst", "rural demand", "inflation"],
    "Tourism": ["aviation ministry", "visa", "airport"],
    "Healthcare": ["health ministry", "drug price", "nppa"],
    "Media": ["trai", "media regulation", "ott"],
    "Chemicals": ["import duty", "anti-dumping", "gst"],
    "Cons Durables": ["gst", "pli", "import duty"],
    "Infra": ["capex", "infrastructure ministry", "gst"],
}

_ROOT = Path(__file__).resolve().parent.parent
_CLASSIFICATION_PATH = _ROOT / "data" / "classification.json"

_CLASSIFICATION = None
_UNIVERSE = None
_SECTOR_INDEX = None
_SECTOR_SYMBOLS = {}


def _load_classification() -> dict:
    global _CLASSIFICATION
    if _CLASSIFICATION is None:
        try:
            _CLASSIFICATION = json.loads(_CLASSIFICATION_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _CLASSIFICATION = {}
    return _CLASSIFICATION


def _dashboard_names() -> dict:
    """Company names from the dashboard's NSE list, when it has loaded one."""
    try:
        from sx import universe as U
        return {
            str(sym).upper(): info.get("name")
            for sym, info in U.U.get("list", {}).items()
            if info.get("name")
        }
    except Exception:
        return {}


def _name_aliases(name: str) -> set[str]:
    value = (name or "").lower()
    value = re.sub(
        r"\b(limited|ltd|corporation|corp|industries|industry|india|the|"
        r"co|company|services|enterprises|holdings|group)\b", " ", value)
    value = re.sub(r"[^a-z0-9& ]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    aliases = set()
    if len(value) >= 4:
        aliases.add(value)
    words = [w for w in value.split() if w not in config.STOPWORDS]
    if len(words) >= 2:
        aliases.add(" ".join(words[:2]))
    return aliases


@lru_cache(maxsize=4096)
def _phrase_regex(phrase: str):
    return re.compile(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", re.I)


def _universe():
    """(symbols, single aliases, phrase aliases, names, classification)."""
    global _UNIVERSE
    if _UNIVERSE is not None:
        return _UNIVERSE

    cls = _load_classification()
    names = _dashboard_names()
    aliases: dict[str, str] = {}
    for sym, values in config.STOCK_ALIASES.items():
        sym = sym.upper()
        aliases[sym.lower()] = sym
        for alias in values:
            alias = alias.strip().lower()
            if len(alias) >= 3 and alias not in config.STOPWORDS:
                aliases[alias] = sym
    for sym, name in names.items():
        for alias in _name_aliases(name):
            aliases.setdefault(alias, sym)

    symbols = {str(sym).upper() for sym in cls}
    symbols.update(str(sym).upper() for sym in config.STOCK_ALIASES)
    symbols.update(names)
    symbols = {
        sym for sym in symbols
        if sym not in config.AMBIGUOUS_SYMBOLS and len(sym) >= 3
    }

    single = {}
    phrases = []
    for alias, sym in aliases.items():
        if sym in config.AMBIGUOUS_SYMBOLS and alias == sym.lower():
            continue
        if len(alias) < 3 or alias in config.STOPWORDS:
            continue
        if re.fullmatch(r"[a-z0-9&]+", alias):
            single[alias] = sym
        else:
            phrases.append((_phrase_regex(alias), sym))

    _UNIVERSE = (symbols, single, phrases, names, cls)
    return _UNIVERSE


def _sector_index():
    global _SECTOR_INDEX
    if _SECTOR_INDEX is not None:
        return _SECTOR_INDEX
    single = {}
    phrases = []
    for sector, terms in config.SECTOR_TERMS.items():
        for term in terms:
            term = term.lower().strip()
            if not term:
                continue
            if re.fullmatch(r"[a-z0-9&]+", term):
                single.setdefault(term, set()).add(sector)
            else:
                phrases.append((_phrase_regex(term), sector))
    _SECTOR_INDEX = (single, phrases)
    return _SECTOR_INDEX


def _sector_defs():
    try:
        from sx import universe as U
        return U.SECTORS
    except Exception:
        return []


def sector_symbols(name: str) -> list[str]:
    """Stocks mapped to a sector using the dashboard's classification rules."""
    name = (name or "").strip()
    if name in _SECTOR_SYMBOLS:
        return _SECTOR_SYMBOLS[name]
    cls = _load_classification()
    defn = next((s for s in _sector_defs() if s.get("name") == name), None)
    out: list[str] = []
    if defn is None:
        _SECTOR_SYMBOLS[name] = out
        return out
    explicit = [s for s in defn.get("symbols", []) if s in cls or s]
    if explicit:
        out.extend(explicit)
    for sym, meta in cls.items():
        ok = False
        if "sector" in defn and meta.get("sector") in defn["sector"]:
            ok = True
        if "industry" in defn and meta.get("industry") in defn["industry"]:
            ok = True
        if "basic" in defn and meta.get("basic") in defn["basic"]:
            ok = True
        if meta.get("basic") in defn.get("not_basic", []):
            ok = False
        if ok and sym not in out:
            out.append(sym)
    _SECTOR_SYMBOLS[name] = out
    return out


def _text_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9&]+", (text or "").lower()))


def _has_phrase(text_lower: str, regex) -> bool:
    return regex.search(text_lower) is not None


def symbols_in(text: str) -> list[str]:
    """Recognise NSE symbols and common company names/aliases in free text."""
    if not text:
        return []
    symbols, single, phrases, _names, _cls = _universe()
    lower = text.lower()
    tokens = _text_tokens(text)
    found = {token.upper() for token in tokens if token.upper() in symbols}
    for alias, sym in single.items():
        if alias in tokens:
            found.add(sym)
    for regex, sym in phrases:
        if _has_phrase(lower, regex):
            found.add(sym)
    return sorted(found)[:8]


def sectors_in(text: str) -> list[str]:
    """Multi-label sector matching from the sector vocabulary."""
    if not text:
        return []
    single, phrases = _sector_index()
    lower = text.lower()
    tokens = _text_tokens(text)
    scores: dict[str, int] = {}
    for term, sectors in single.items():
        if term in tokens:
            for sector in sectors:
                scores[sector] = scores.get(sector, 0) + 1
    for regex, sector in phrases:
        if _has_phrase(lower, regex):
            scores[sector] = scores.get(sector, 0) + 1
    return [s for s, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))][:5]


def classify(title: str, summary: str = "") -> list[str]:
    """Return every matching tag, with NEWS only as the fallback label."""
    text = title or ""
    tags = {tag for tag, pattern in TAG_PATTERNS.items() if pattern.search(text)}

    # "Court order" is litigation, not an order win.  Keep ORDER_WIN when the
    # headline also has a genuine win verb.
    if "ORDER_WIN" in tags and "LITIGATION" in tags:
        if re.search(r"\bcourt order\b|\border of\b", text, re.I) and not re.search(
            r"\b(bags?|wins?|secures?|awarded|contract|tender)\b", text, re.I
        ):
            tags.discard("ORDER_WIN")

    if tags & _CORPORATE_EVENTS or symbols_in(f"{title} {summary}"):
        tags.add("CORPORATE")
    if not tags:
        tags.add("NEWS")
    return [tag for tag in TAG_ORDER if tag in tags]


def primary_tag(tags: list[str] | tuple[str, ...] | str) -> str:
    """Backward-compatible single tag: RESULTS, POLICY or NEWS."""
    if isinstance(tags, str):
        tags = [tags]
    values = set(tags or ())
    if "RESULTS" in values:
        return "RESULTS"
    if values & {"POLICY", "REGULATORY", "MACROECONOMICS"}:
        return "POLICY"
    return "NEWS"


def tag(title: str) -> str:
    """Old sx/news.py helper kept for callers that import it directly."""
    return primary_tag(classify(title))


def enrich(article: dict) -> dict:
    """Add tags, symbols and sectors to a normalized article."""
    text = f"{article.get('title', '')} {article.get('summary', '')}"
    article["tags"] = classify(article.get("title", ""), article.get("summary", ""))
    article["symbols"] = symbols_in(text)
    article["sectors"] = sectors_in(text)
    return article


def _query_terms(query: str) -> list[str]:
    terms = []
    for part in re.split(r"\s+OR\s+", query or "", flags=re.I):
        part = part.strip().strip('"').strip("'").strip()
        if not part:
            continue
        part = re.sub(r"\s+", " ", part).lower()
        words = [w for w in re.findall(r"[a-z0-9&]+", part) if w not in config.STOPWORDS]
        if not words:
            continue
        terms.append(" ".join(words))
    return list(dict.fromkeys(terms))


def sector_context(name: str) -> dict:
    name = (name or "").strip()
    terms = [name.lower()]
    terms.extend(config.SECTOR_TERMS.get(name, []))
    terms.extend(_query_terms(config.QUERY.get(name, f"{name} stocks india")))
    terms.extend(SECTOR_REGULATORS.get(name, []))
    symbols = sector_symbols(name)
    aliases = []
    for sym in symbols:
        aliases.extend(config.STOCK_ALIASES.get(sym, []))
    _symbols, _single, _phrases, names, _cls = _universe()
    for sym in symbols:
        for alias in _name_aliases(names.get(sym, "")):
            aliases.append(alias)
    return {
        "type": "sector",
        "name": name,
        "terms": list(dict.fromkeys(t for t in terms if t)),
        "symbols": symbols,
        "aliases": list(dict.fromkeys(a for a in aliases if a)),
        "regulators": SECTOR_REGULATORS.get(name, []),
    }


def stock_context(sym: str, company: str = "") -> dict:
    sym = (sym or "").upper()
    _symbols, _single, _phrases, names, _cls = _universe()
    aliases = {sym.lower()}
    aliases.update(config.STOCK_ALIASES.get(sym, []))
    aliases.update(_name_aliases(company or ""))
    aliases.update(_name_aliases(names.get(sym, "")))
    aliases = {a.strip().lower() for a in aliases if a and len(a.strip()) >= 2}
    return {
        "type": "stock",
        "name": sym,
        "terms": list(aliases),
        "symbols": [sym],
        "aliases": list(aliases),
        "regulators": [],
    }


def market_context() -> dict:
    return {
        "type": "market",
        "name": "market",
        "terms": ["sensex", "nifty", "stock market", "equity", "equities",
                  "bse", "nse", "market rally", "market fall", "fii", "dii"],
        "symbols": [],
        "aliases": [],
        "regulators": [],
    }


def query_context(query: str) -> dict:
    terms = _query_terms(query)
    return {
        "type": "generic",
        "name": query,
        "terms": terms,
        "symbols": symbols_in(query),
        "aliases": [],
        "regulators": [],
    }


def _term_hit(text_lower: str, tokens: set[str], term: str) -> bool:
    if not term:
        return False
    if re.fullmatch(r"[a-z0-9&]+", term):
        return term in tokens
    return _phrase_regex(term).search(text_lower) is not None


def apply_context(article: dict, context: dict) -> int:
    """Score an article against a sector/stock/market/query context.

    Mutates ``article`` (symbols, sectors, relevance_score) and returns the
    score.  A score of 0 means no context evidence was found.
    """
    text = f"{article.get('title', '')} {article.get('summary', '')}"
    lower = text.lower()
    tokens = _text_tokens(text)
    article_symbols = set(article.get("symbols") or [])
    article_sectors = set(article.get("sectors") or [])
    score = 0
    evidence = 0

    context_symbols = set(context.get("symbols") or [])
    if context_symbols & article_symbols:
        score += 40
        evidence += 1
        article_symbols |= context_symbols & article_symbols

    alias_hit = False
    for alias in context.get("aliases") or []:
        if _term_hit(lower, tokens, alias):
            alias_hit = True
            break
    if alias_hit:
        score += 30
        evidence += 1
        if context.get("type") == "stock" and context.get("name"):
            article_symbols.add(context["name"])

    term_hits = sum(1 for term in context.get("terms") or [] if _term_hit(lower, tokens, term))
    if term_hits:
        score += min(30, term_hits * 10)
        evidence += 1

    if context.get("type") == "sector":
        name = (context.get("name") or "").lower()
        if name and name in tokens:
            score += 20
            evidence += 1
        if context.get("name") in article_sectors:
            score += 15
            evidence += 1
            article_sectors.add(context["name"])
        if term_hits or alias_hit or (context_symbols & article_symbols):
            article_sectors.add(context["name"])

    if context.get("type") == "market":
        score += 15
        evidence += 1

    tags = set(article.get("tags") or [])
    if tags & {"POLICY", "REGULATORY", "MACROECONOMICS"}:
        score += 5
    if article.get("source_priority", 50) <= 10:
        score += 10

    # A small recency nudge; recency is never allowed to dominate relevance.
    published = article.get("_ts")
    if published is not None:
        age_days = max(0.0, (time.time() - published) / 86400)
        if age_days <= 7:
            score += 5
        elif age_days <= 30:
            score += 2

    article["symbols"] = sorted(article_symbols)[:8]
    article["sectors"] = sorted(article_sectors)[:5]
    article["relevance_score"] = min(100, int(score))
    # Quality bonuses (official source, policy tag, recency) must not by
    # themselves make an unrelated official release look relevant to a stock
    # or sector query.
    article["_context_hit"] = evidence > 0
    return article["relevance_score"]


def keep_for_context(article: dict, context: dict, source_kind: str) -> bool:
    """Whether a source item is relevant enough for this query."""
    if source_kind == "discovery":
        return True
    if context.get("type") == "market":
        return True
    if not context.get("terms") and not context.get("symbols") and not context.get("aliases"):
        return True
    return bool(article.get("_context_hit"))
