"""Business Standard markets RSS (default off pending terms/availability review)."""
from __future__ import annotations

from .base import SourceAdapter


class BusinessStandardAdapter(SourceAdapter):
    name = "business_standard"
    label = "Business Standard"
    kind = "publisher"
    official = False
    priority = 20
    default_enabled = False
    general_feed = True
    feed_urls = ("https://www.business-standard.com/rss/markets-106.rss",)
    notes = (
        "Public markets RSS. Returned HTTP 403 from this network during "
        "validation and redistribution/terms review is pending; default off."
    )
