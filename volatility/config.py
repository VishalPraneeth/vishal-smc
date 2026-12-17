"""Configuration and defaults for the standalone volatility analytics layer.

The approved methodology document lives at ``docs/volatility-methodology.md``.
Any change to a default here changes the ``config_hash`` stored with every
cached result, so a snapshot always records the exact definitions it used.
"""
from dataclasses import asdict, dataclass, replace
import hashlib
import json

from . import SCHEMA_VERSION

CONFIDENCE_ORDER = ("none", "very_low", "low", "medium", "high")


@dataclass(frozen=True)
class VolConfig:
    schema_version: int = SCHEMA_VERSION
    annualization_days: int = 252
    intraday_bars_per_day: int = 75

    # Horizons (sessions)
    rv_windows: tuple = (20, 60, 252)
    atr_window: int = 20
    adr_window: int = 20
    intraday_window: int = 20
    intraday_long_window: int = 60

    # Historical percentile methodology
    percentile_window: str = "expanding"          # "expanding" | "rolling_252"
    rolling_percentile_n: int = 252
    percentile_min_display_m: int = 60
    percentile_min_rank_m: int = 120
    percentile_high_confidence_m: int = 250

    # Confidence thresholds for prior valid observation count m
    confidence_thresholds: tuple = (20, 60, 120, 250)

    # Quality policies
    special_session_min_bar_ratio: float = 0.80
    zero_volume_policy: str = "exclude_flat"
    partial_session_policy: str = "exclude"
    max_suspect_gap: float = 0.20

    universe: str = "fno_218"
    # Approved historical analysis cutoff.  Advanced only after a new session
    # has been validated as complete; intraday as-of analytics may still use
    # explicitly labelled later bars outside completed-session metrics.
    as_of_cap: str = "2026-12-16"

    def to_dict(self):
        d = asdict(self)
        for k in ("rv_windows", "confidence_thresholds"):
            d[k] = list(d[k])
        return d

    def config_hash(self):
        raw = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def from_dict(cls, d):
        data = dict(d or {})
        for k in ("rv_windows", "confidence_thresholds"):
            if k in data and isinstance(data[k], list):
                data[k] = tuple(data[k])
        valid = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in valid})

    def with_overrides(self, **kw):
        return replace(self, **kw)


DEFAULT = VolConfig()


def confidence_label(m, thresholds=None):
    """Map a prior observation count ``m`` to a confidence label."""
    thresholds = thresholds or DEFAULT.confidence_thresholds
    t0, t1, t2, t3 = thresholds
    try:
        m = int(m)
    except (TypeError, ValueError):
        return "none"
    if m < t0:
        return "none"
    if m < t1:
        return "very_low"
    if m < t2:
        return "low"
    if m < t3:
        return "medium"
    return "high"
