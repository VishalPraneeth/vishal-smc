"""Google News RSS discovery source (India edition)."""
from __future__ import annotations

import urllib.parse

from .base import SourceAdapter


class GoogleNewsAdapter(SourceAdapter):
    name = "google_news"
    label = "Google News"
    kind = "discovery"
    official = False
    priority = 50
    default_enabled = True
    general_feed = False
    notes = (
        "Public Google News RSS search (India edition). The item's <source> "
        "element supplies the real publisher. Only headlines, summaries and "
        "links are stored."
    )

    def urls(self, query: str, days: int) -> list[str]:
        days = max(1, min(90, int(days)))
        encoded = urllib.parse.quote(f"{query} when:{days}d")
        return [
            "https://news.google.com/rss/search?q="
            f"{encoded}&hl=en-IN&gl=IN&ceid=IN:en"
        ]
