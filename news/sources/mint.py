"""Mint markets and companies RSS (validated, default off pending terms review)."""
from __future__ import annotations

from .base import SourceAdapter


class MintAdapter(SourceAdapter):
    name = "mint"
    label = "Mint"
    kind = "publisher"
    official = False
    priority = 20
    default_enabled = False
    general_feed = True
    feed_urls = (
        "https://www.livemint.com/rss/markets",
        "https://www.livemint.com/rss/companies",
    )
    notes = (
        "Public Mint markets/companies RSS, validated HTTP 200. Default off "
        "because Mint's personal-use RSS terms must not be assumed to permit "
        "redistribution or commercial dashboard use."
    )
