"""Economic Times markets RSS (validated, default off pending terms review)."""
from __future__ import annotations

from .base import SourceAdapter


class EconomicTimesAdapter(SourceAdapter):
    name = "economic_times"
    label = "Economic Times"
    kind = "publisher"
    official = False
    priority = 20
    default_enabled = False
    general_feed = True
    feed_urls = ("https://economictimes.indiatimes.com/rssfeeds/1977021501.cms",)
    notes = (
        "Public ET markets RSS. Feed validated (HTTP 200); default off pending "
        "review of publisher RSS/redistribution terms."
    )
