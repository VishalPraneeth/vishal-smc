"""Optional Upstox market-news adapter.

Upstox's news endpoint is not enabled: access, free-use terms, instrument keys
and request limits could not be confirmed for this single-user dashboard.  The
adapter is a documented no-op so enabling the flag never creates an
unauthenticated/reverse-engineered request.
"""
from __future__ import annotations

from .base import SourceAdapter


class UpstoxNewsAdapter(SourceAdapter):
    name = "upstox_news"
    label = "Upstox"
    kind = "publisher"
    official = False
    priority = 30
    default_enabled = False
    general_feed = True
    feed_urls = ()
    notes = (
        "Upstox market-news API. Access/free-use terms could not be confirmed; "
        "optional adapter only. No request is made unless access is explicitly "
        "confirmed and an implementation is added."
    )

    def fetch(self, query: str, days: int, limit: int | None = None) -> list[dict]:
        return []
