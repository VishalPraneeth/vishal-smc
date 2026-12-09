"""Configuration for the ORH_PB strategy.

The defaults below are *initial assumptions*, chosen to make the rules
deterministic.  They are not presented as Vishal's original parameters; every
one of them is exposed to the backtester so it can be measured.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace


FIRST_HOUR_MINUTES = 60


@dataclass
class ORHConfig:
    # ---- opening reference -------------------------------------------------
    require_open_bar: bool = True       # require the 09:15 5-minute bar
    allow_retest: bool = False          # E1: allow a wick back to the opening extreme
    opening_tolerance: float = 0.0      # price tolerance for the retest test (0 = exact)

    # ---- impulse (initial assumptions) -------------------------------------
    impulse_min_atr: float = 0.80       # impulse height >= 0.80 x ATR(14)
    impulse_min_pct: float = 0.25       # ... or >= 0.25% of the opening extreme
    impulse_max_candles: int = 12       # must be established inside the first hour

    # ---- pullback (initial assumptions) ------------------------------------
    require_pullback: bool = True       # E3 turns this off
    pullback_min_candles: int = 1
    pullback_max_candles: int = 6
    pullback_min_retrace: float = 0.15  # fraction of the impulse
    pullback_max_retrace: float = 0.65
    pullback_max_depth_atr: float = 1.50

    # ---- volume ------------------------------------------------------------
    require_volume: bool = True         # E2 turns this off
    volume_sma: int = 20
    volume_mult: float = 1.0            # 1.0 / 1.2 / 1.5 / 2.0

    # ---- execution ---------------------------------------------------------
    entry_mode: str = "next_open"       # only next-open is supported
    stop_mode: str = "pullback"         # "pullback" or "opening"
    max_risk_pct: float = 4.0           # skip absurdly wide structure stops
    slippage: float | None = None       # None -> existing lab.engine convention
    apply_costs: bool = True
    cost_override: float | None = None

    # ---- exits -------------------------------------------------------------
    exit_mode: str = "st2"              # st2 | st25 | c3 | c5 | atr_trail | structure | session
    st_mult: float = 2.0
    trail_atr: float = 2.5
    force_exit_minute: int = 925        # 15:25 IST, the last 5m bar
    max_hold_candles: int = 0           # 0 = session close only

    # ---- pivots (context only unless E8) -----------------------------------
    require_pivot: bool = False         # E8: pivot proximity becomes mandatory
    pivot_atr_window: float = 1.0

    # ---- session -----------------------------------------------------------
    first_hour_minutes: int = FIRST_HOUR_MINUTES
    session_start_minute: int = 555     # 09:15
    session_end_minute: int = 930       # 15:30
    tf_min: int = 5

    # ---- labels ------------------------------------------------------------
    version: str = "orh_pb-v1"
    label: str = "Opening Range Hold + Pullback Breakout"

    def to_dict(self):
        return asdict(self)

    def with_(self, **kw):
        return replace(self, **kw)


EXITS = {
    "st2": "Supertrend ×2.0 (default)",
    "st25": "Supertrend ×2.5",
    "c3": "Fixed 3 candles",
    "c5": "Fixed 5 candles",
    "atr_trail": "ATR trailing stop",
    "structure": "Opposite structure break",
    "session": "Session close",
}

VOLUME_MULTS = (1.0, 1.2, 1.5, 2.0)


def exit_mult(mode: str) -> float:
    return 2.5 if mode == "st25" else 2.0


# --------------------------------------------------------------------------- experiments
EXPERIMENTS = {
    "baseline": {"label": "Baseline - all selected rules", "config": {}, "universe": "auto", "exit": "st2"},
    "E1": {"label": "E1 - allow opening-level retests", "config": {"allow_retest": True}, "universe": "auto", "exit": "st2"},
    "E2": {"label": "E2 - remove volume confirmation", "config": {"require_volume": False}, "universe": "auto", "exit": "st2"},
    "E3": {"label": "E3 - remove pullback condition", "config": {"require_pullback": False}, "universe": "auto", "exit": "st2"},
    "E4": {"label": "E4 - all eligible F&O stocks", "config": {}, "universe": "all", "exit": "st2"},
    "E5": {"label": "E5 - fixed 3-candle exit", "config": {}, "universe": "auto", "exit": "c3"},
    "E6": {"label": "E6 - fixed 5-candle exit", "config": {}, "universe": "auto", "exit": "c5"},
    "E7": {"label": "E7 - Supertrend x2.5 exit", "config": {"st_mult": 2.5}, "universe": "auto", "exit": "st25"},
    "E8": {"label": "E8 - pivot proximity mandatory", "config": {"require_pivot": True}, "universe": "auto", "exit": "st2"},
}


def experiment_config(name: str, base: ORHConfig | None = None) -> ORHConfig:
    base = base or ORHConfig()
    spec = EXPERIMENTS[name]
    cfg = base.with_(**spec.get("config", {}))
    cfg = cfg.with_(exit_mode=spec.get("exit", cfg.exit_mode))
    cfg = cfg.with_(st_mult=exit_mult(cfg.exit_mode))
    return cfg
