"""Official regulatory sources.

RBI and SEBI publish working RSS feeds and are enabled by default.  PIB's
English feed could not be validated (the working endpoint was Hindi-only and
undated), so it is default off.  NSE/BSE corporate announcements have no
supported free RSS/API; their adapters are documented placeholders that return
no items rather than scraping or bypassing anti-bot protection.
"""
from __future__ import annotations

from .base import SourceAdapter


class RBIPressAdapter(SourceAdapter):
    name = "rbi_press"
    label = "RBI"
    kind = "official"
    official = True
    priority = 5
    default_enabled = True
    general_feed = True
    feed_urls = ("https://www.rbi.org.in/pressreleases_rss.xml",)
    notes = "Official RBI press-release RSS."


class RBINotificationsAdapter(SourceAdapter):
    name = "rbi_notifications"
    label = "RBI"
    kind = "official"
    official = True
    priority = 5
    default_enabled = True
    general_feed = True
    feed_urls = ("https://www.rbi.org.in/notifications_rss.xml",)
    notes = "Official RBI notifications RSS."


class SEBIAdapter(SourceAdapter):
    name = "sebi"
    label = "SEBI"
    kind = "official"
    official = True
    priority = 5
    default_enabled = True
    general_feed = True
    feed_urls = ("https://www.sebi.gov.in/sebirss.xml",)
    notes = "Official SEBI RSS feed (date format: 04 Dec, 2026 +0530)."


class PIBAdapter(SourceAdapter):
    name = "pib"
    label = "PIB"
    kind = "official"
    official = True
    priority = 10
    default_enabled = False
    general_feed = True
    feed_urls = ("https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3",)
    notes = (
        "PIB RSS. The working endpoint validated as Hindi-only and has no "
        "pubDate; no confirmed English dated feed, so default off."
    )


class NSEAnnouncementsAdapter(SourceAdapter):
    name = "nse_announcements"
    label = "NSE"
    kind = "official"
    official = True
    priority = 5
    default_enabled = False
    general_feed = True
    feed_urls = ()
    notes = (
        "NSE corporate announcements have no supported free RSS/API. "
        "Documented future integration; this adapter intentionally returns "
        "no items instead of scraping or bypassing NSE anti-bot protection."
    )


class BSEAnnouncementsAdapter(SourceAdapter):
    name = "bse_announcements"
    label = "BSE"
    kind = "official"
    official = True
    priority = 5
    default_enabled = False
    general_feed = True
    feed_urls = ()
    notes = (
        "BSE corporate announcements have no supported free RSS/API. "
        "Documented future integration; this adapter intentionally returns "
        "no items instead of scraping the website."
    )


OFFICIAL_ADAPTERS = (
    RBIPressAdapter,
    RBINotificationsAdapter,
    SEBIAdapter,
    PIBAdapter,
    NSEAnnouncementsAdapter,
    BSEAnnouncementsAdapter,
)
