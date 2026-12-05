"""Moneycontrol legacy RSS (experimental, default off)."""
from __future__ import annotations

from .base import SourceAdapter


class MoneycontrolAdapter(SourceAdapter):
    name = "moneycontrol"
    label = "Moneycontrol"
    kind = "publisher"
    official = False
    priority = 25
    default_enabled = False
    general_feed = True
    feed_urls = ("http://www.moneycontrol.com/rss/latestnews.xml",)
    notes = (
        "Legacy latest-news RSS. Valid XML, but the feed can be stale and its "
        "terms are not confirmed; experimental and default off."
    )
