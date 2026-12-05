"""Source adapter registry."""
from __future__ import annotations

from .. import config
from ..cache import RateLimiter
from .base import HTTPClient, SourceAdapter, SourceHealth, SourceUnavailable
from .business_standard import BusinessStandardAdapter
from .economic_times import EconomicTimesAdapter
from .google_news import GoogleNewsAdapter
from .mint import MintAdapter
from .moneycontrol import MoneycontrolAdapter
from .official_sources import (
    BSEAnnouncementsAdapter,
    NSEAnnouncementsAdapter,
    PIBAdapter,
    RBINotificationsAdapter,
    RBIPressAdapter,
    SEBIAdapter,
)
from .upstox import UpstoxNewsAdapter

ADAPTERS = (
    GoogleNewsAdapter,
    RBIPressAdapter,
    RBINotificationsAdapter,
    SEBIAdapter,
    EconomicTimesAdapter,
    MintAdapter,
    BusinessStandardAdapter,
    MoneycontrolAdapter,
    PIBAdapter,
    UpstoxNewsAdapter,
    NSEAnnouncementsAdapter,
    BSEAnnouncementsAdapter,
)

__all__ = [
    "ADAPTERS",
    "BusinessStandardAdapter",
    "EconomicTimesAdapter",
    "GoogleNewsAdapter",
    "MintAdapter",
    "MoneycontrolAdapter",
    "PIBAdapter",
    "RBINotificationsAdapter",
    "RBIPressAdapter",
    "SEBIAdapter",
    "UpstoxNewsAdapter",
    "HTTPClient",
    "SourceAdapter",
    "SourceHealth",
    "SourceUnavailable",
    "build_adapters",
]


def build_adapters(
    settings: config.Settings | None = None,
    http: HTTPClient | None = None,
    cache=None,
    limiter: RateLimiter | None = None,
) -> list[SourceAdapter]:
    """Instantiate one adapter per registered source.

    ``settings.enabled`` overrides the per-class default.  A shared limiter is
    used so two feeds from the same host (e.g. RBI press + notifications) do
    not fire simultaneously.
    """
    settings = settings or config.Settings.from_env()
    limiter = limiter or RateLimiter(settings.rate_limit_seconds)
    out = []
    for cls in ADAPTERS:
        enabled = settings.enabled.get(cls.name, cls.default_enabled)
        out.append(cls(http=http, cache=cache, settings=settings,
                       enabled=enabled, limiter=limiter))
    return out
