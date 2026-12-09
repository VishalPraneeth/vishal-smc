"""Vishal's ORH_PB: opening range, pullback state machine, execution, exits,
point-in-time ranking and idempotent live processing.

The strategy evaluator is pure, so most tests build a small deterministic 5m
session.  Earlier sessions are included only for the 20-bar volume SMA, ATR and
Supertrend context.  Nothing here touches the network.
"""
import contextlib
import json
import tempfile
import unittest
import unittest.mock as mock
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from lab.features import rma, shift, supertrend
from vishal import session as S
from vishal import rankings as R
from vishal import live as V
from vishal.config import ORHConfig
from vishal.events import EventLog

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 8)
PREV = date(2026, 12, 7)
COLS = ["open", "high", "low", "close", "volume"]


# --------------------------------------------------------------------------- builders
def frame(day, bars):
    """Rows are bar-start based: index 0 is 09:15, index 74 is 15:25."""
    idx = [datetime.combine(day, time(9, 15), tzinfo=IST) + timedelta(minutes=5 * i)
           for i in range(len(bars))]
    return pd.DataFrame(bars, columns=COLS, index=pd.DatetimeIndex(idx))


def session(day, head=(), fill=(101.0, 101.2, 100.8, 101.0, 1000), n=75):
    bars = (list(head) + [fill] * n)[:n]
    return frame(day, bars)


def prior():
    return session(PREV, fill=(100.0, 100.2, 99.8, 100.0, 1000))


BULL_HEAD = [
    (100.0, 100.3, 100.0, 100.2, 1000),     # 09:15 opening low = 100
    (100.2, 100.8, 100.15, 100.7, 1000),    # new high
    (100.7, 101.2, 100.6, 101.1, 1000),     # impulse peak 101.2
    (101.1, 101.15, 100.7, 100.8, 1000),    # first lower high -> pullback
    (100.8, 101.1, 100.75, 101.0, 1000),    # turn up -> confirmed
]

BEAR_HEAD = [
    (100.0, 100.0, 99.7, 99.8, 1000),       # 09:15 opening high = 100
    (99.8, 99.85, 99.4, 99.5, 1000),
    (99.5, 99.55, 99.0, 99.1, 1000),        # impulse low 99.0
    (99.1, 99.4, 99.05, 99.3, 1000),        # first higher low -> pullback
    (99.3, 99.35, 99.1, 99.15, 1000),       # turn down -> confirmed
]


def bull_day(breakout_idx=15, breakout=(101.0, 101.6, 101.0, 101.5, 5000),
             next_bar=(101.55, 101.7, 101.4, 101.6, 1000), head=BULL_HEAD):
    df = session(DAY, head)
    vals = df.values.tolist()
    if breakout_idx is not None:
        vals[breakout_idx] = list(breakout)
        if breakout_idx + 1 < len(vals):
            vals[breakout_idx + 1] = list(next_bar)
    return frame(DAY, vals)


def bear_day(breakout_idx=15, breakout=(98.8, 98.9, 98.2, 98.4, 5000),
             next_bar=(98.3, 98.5, 98.1, 98.2, 1000), head=BEAR_HEAD):
    df = session(DAY, head, fill=(98.8, 99.2, 98.6, 98.8, 1000))
    vals = df.values.tolist()
    if breakout_idx is not None:
        vals[breakout_idx] = list(breakout)
        if breakout_idx + 1 < len(vals):
            vals[breakout_idx + 1] = list(next_bar)
    return frame(DAY, vals)


def eval_session(day_bars, direction="bull", cfg=None, symbol="TEST", session_complete=True, pivot=None):
    df = pd.concat([prior(), day_bars])
    return S.evaluate(df, cfg or ORHConfig(apply_costs=False, slippage=0.0, exit_mode="c5"),
                      direction, DAY, symbol=symbol, leader_rank=1, pivot=pivot,
                      session_complete=session_complete)


# --------------------------------------------------------------------------- core rules
class OpeningRangeTest(unittest.TestCase):
    def test_bullish_opening_low_retest_invalidates(self):
        bars = bull_day(breakout_idx=None, head=[
            (100.0, 100.3, 100.0, 100.2, 1000),
            (100.2, 100.8, 100.15, 100.7, 1000),
            (100.7, 101.2, 100.6, 101.1, 1000),
            (101.1, 101.15, 100.0, 100.8, 1000),      # wick back to the opening low
        ])
        r = eval_session(bars)
        self.assertEqual(r["state"], "INVALIDATED")
        self.assertEqual(r["reason_code"], "OPENING_LOW_RETESTED")
        self.assertEqual(r["opening_condition"], "RETESTED")

    def test_bearish_opening_high_retest_invalidates(self):
        bars = bear_day(breakout_idx=None, head=[
            (100.0, 100.0, 99.7, 99.8, 1000),
            (99.8, 99.85, 99.4, 99.5, 1000),
            (99.5, 99.55, 99.0, 99.1, 1000),
            (99.1, 100.0, 99.05, 99.3, 1000),        # wick back to the opening high
        ])
        r = eval_session(bars, "bear")
        self.assertEqual(r["state"], "INVALIDATED")
        self.assertEqual(r["reason_code"], "OPENING_HIGH_RETESTED")
        self.assertEqual(r["opening_condition"], "RETESTED")

    def test_untouched_extreme_stays_valid(self):
        r = eval_session(bull_day())
        self.assertEqual(r["state"], "COMPLETED")
        self.assertEqual(r["opening_condition"], "HELD")
        self.assertEqual(r["opening_low"], 100.0)
        self.assertTrue(all(low > 100.0 for low in [v[2] for v in bull_day().values.tolist()[1:]]))

    def test_bearish_setup_mirrors_the_rules(self):
        r = eval_session(bear_day(), "bear")
        self.assertEqual(r["state"], "COMPLETED")
        t = r["trade"]
        self.assertEqual(t["direction"], "bear")
        self.assertEqual(t["entry_open"], 98.3)          # the next candle's actual open
        self.assertEqual(t["initial_stop"], 99.4)        # the pullback high
        self.assertLessEqual(t["net_r"], 0)


class PullbackTest(unittest.TestCase):
    def test_pullback_must_form_in_the_first_hour(self):
        # A steady impulse with new highs through 10:10 leaves no first-hour pullback.
        rows = [(100.0, 100.3, 100.0, 100.2, 1000)]
        last = 100.2
        for _ in range(11):
            rows.append((last, last + 0.3, last - 0.05, last + 0.2, 1000))
            last += 0.2
        r = eval_session(session(DAY, rows))
        self.assertEqual(r["state"], "INVALIDATED")
        self.assertIn(r["reason_code"], {"NO_PULLBACK", "PULLBACK_NOT_IN_FIRST_HOUR"})

    def test_breakout_may_happen_after_the_first_hour(self):
        r = eval_session(bull_day(breakout_idx=15))     # 10:30, after the 10:15 boundary
        self.assertEqual(r["state"], "COMPLETED")
        self.assertTrue(r["breakout"]["confirmed"])
        self.assertGreaterEqual(r["breakout"]["time"] - r["opening_candle_time"], 75 * 60)

    def test_no_signal_while_the_breakout_candle_is_still_forming(self):
        bars = bull_day()
        # Only completed candles are ever handed to the evaluator: the 10:30
        # candle is therefore absent until it completes.
        partial = frame(DAY, bars.values.tolist()[:15])
        r = eval_session(partial, session_complete=False)
        self.assertNotEqual(r["state"], "COMPLETED")
        self.assertIsNone(r["trade"])
        self.assertEqual(r["checks"]["entry"], "—")
        self.assertEqual(r["state"], "PULLBACK_CONFIRMED")


class VolumeAndBodyTest(unittest.TestCase):
    def test_volume_equal_to_sma_does_not_pass(self):
        r = eval_session(bull_day(breakout=(101.0, 101.6, 101.0, 101.5, 1000)))
        self.assertIsNone(r["trade"])
        self.assertFalse(r["volume"]["passed"])
        self.assertEqual(r["volume"]["breakout"], r["volume"]["sma"])
        self.assertEqual(r["reason_code"], "VOLUME_BELOW_SMA")

    def test_volume_multiplier_is_configurable(self):
        cfg = ORHConfig(apply_costs=False, slippage=0.0, exit_mode="c5", volume_mult=2.0)
        # 5000 is far above 1200, so 2.0x still passes here.
        r = eval_session(bull_day(), cfg=cfg)
        self.assertEqual(r["state"], "COMPLETED")
        self.assertTrue(r["volume"]["passed"])

    def test_breakout_body_must_point_the_right_way(self):
        r = eval_session(bull_day(breakout=(101.3, 101.6, 101.1, 101.25, 5000)))
        self.assertIsNone(r["trade"])
        self.assertEqual(r["reason_code"], "BREAKOUT_BODY_INVALID")

    def test_bearish_body_must_be_negative(self):
        # close below the pullback low but close > open would be a bullish body
        r = eval_session(bear_day(breakout=(98.2, 98.5, 98.0, 98.3, 5000)), "bear")
        self.assertIsNone(r["trade"])
        self.assertEqual(r["reason_code"], "BREAKOUT_BODY_INVALID")


class ExecutionTest(unittest.TestCase):
    def test_entry_is_the_next_candle_open(self):
        r = eval_session(bull_day(next_bar=(101.55, 101.7, 101.4, 101.6, 1000)))
        t = r["trade"]
        self.assertEqual(t["entry_open"], 101.55)
        self.assertEqual(t["entry_time"], t["breakout_time"] + 300)
        self.assertNotEqual(t["entry_price"], t["breakout_price"])

    def test_missing_next_candle_does_not_fabricate_a_fill(self):
        bars = bull_day(breakout_idx=74, breakout=(101.0, 101.6, 101.0, 101.5, 5000))
        r = eval_session(bars)
        self.assertEqual(r["state"], "ENTRY_PENDING")
        self.assertEqual(r["reason_code"], "NO_NEXT_CANDLE")
        self.assertIsNone(r["trade"])
        self.assertIn("NO_NEXT_CANDLE", [x["code"] for x in r["reasons"]])

    def test_same_bar_stop_wins_over_the_fixed_exit(self):
        bars = bull_day()
        vals = bars.values.tolist()
        vals[18] = [101.0, 101.1, 100.6, 100.8, 1000]   # stop 100.7 and 3rd exit bar
        bars = frame(DAY, vals)
        cfg = ORHConfig(apply_costs=False, slippage=0.0, exit_mode="c3")
        r = eval_session(bars, cfg=cfg)
        self.assertEqual(r["trade"]["exit_reason"], "STOP_HIT")
        self.assertEqual(r["trade"]["entry_time"] + 2 * 300, r["trade"]["exit_time"])

    def test_costs_and_slippage_are_applied(self):
        cfg = ORHConfig(apply_costs=True, slippage=None, exit_mode="c5")
        r = eval_session(bull_day(), cfg=cfg)
        t = r["trade"]
        self.assertGreater(t["costs"], 0)
        self.assertGreater(t["entry_price"], t["entry_open"])       # long slippage
        self.assertLess(t["exit_price"], t["exit_open"] if "exit_open" in t else t["exit_price"] + 0.01)
        self.assertLess(t["net_pnl"], t["gross_pnl"])

    def test_session_close_forces_flat(self):
        cfg = ORHConfig(apply_costs=False, slippage=0.0, exit_mode="session")
        r = eval_session(bull_day(breakout_idx=70, breakout=(101.0, 101.6, 101.0, 101.5, 5000),
                                  next_bar=(101.6, 101.7, 101.4, 101.6, 1000)), cfg=cfg)
        self.assertEqual(r["trade"]["exit_reason"], "SESSION_CLOSE")
        # entry 15:10, forced flat on the 15:25 candle
        self.assertEqual(r["trade"]["exit_time"], r["trade"]["entry_time"] + 3 * 300)


class ExitReuseTest(unittest.TestCase):
    def test_supertrend_is_the_existing_calculation(self):
        df = pd.concat([prior(), bull_day()])
        cfg = ORHConfig(apply_costs=False, slippage=0.0, exit_mode="st2")
        p = S.prepare(df, cfg, "bull")
        o, h, l, c = (df[k].values.astype(float) for k in ("open", "high", "low", "close"))
        tr = np.maximum(h - l, np.maximum(np.abs(h - shift(c, 1, c[0])), np.abs(l - shift(c, 1, c[0]))))
        atr10 = rma(tr, 10)
        d, line = supertrend(h, l, c, atr10, 2.0)
        self.assertTrue(np.allclose(p["st_dir"], d))
        self.assertTrue(np.allclose(p["st_line"], line))
        self.assertEqual(ORHConfig().exit_mode, "st2")
        self.assertEqual(ORHConfig().st_mult, 2.0)


class ExperimentTest(unittest.TestCase):
    def test_e3_breaks_out_above_the_impulse_without_a_pullback(self):
        cfg = ORHConfig(apply_costs=False, slippage=0.0, exit_mode="c5", require_pullback=False)
        r = eval_session(bull_day(), cfg=cfg)
        self.assertEqual(r["state"], "COMPLETED")
        self.assertEqual(r["pullback"]["state"], "NONE")
        self.assertEqual(r["levels"]["breakout_level"], r["levels"]["impulse_peak"])
        self.assertEqual(r["trade"]["initial_stop"], r["opening_low"])

    def test_e8_pivot_proximity_is_measured_at_the_breakout(self):
        cfg = ORHConfig(apply_costs=False, slippage=0.0, exit_mode="c5", require_pivot=True)
        near = eval_session(bull_day(), cfg=cfg, pivot={"levels": {"P": 101.4, "R1": 102.5, "S1": 100.3}})
        self.assertEqual(near["state"], "COMPLETED")
        far = eval_session(bull_day(), cfg=cfg, pivot={"levels": {"P": 105.0, "R1": 106.0, "S1": 104.0}})
        self.assertIsNone(far["trade"])
        self.assertIn("PIVOT_FILTER_FAILED", [x["code"] for x in far["reasons"]])


class SessionResetTest(unittest.TestCase):
    def test_opening_range_never_carries_into_the_next_day(self):
        day1 = bull_day()
        day2 = session(DAY + timedelta(days=1), fill=(200.0, 200.3, 200.0, 200.1, 1000))
        cfg = ORHConfig(apply_costs=False, slippage=0.0, exit_mode="c5")
        df = pd.concat([prior(), day1, day2])
        r1 = S.evaluate(df, cfg, "bull", DAY, symbol="TEST", session_complete=True)
        r2 = S.evaluate(df, cfg, "bull", DAY + timedelta(days=1), symbol="TEST", session_complete=True)
        self.assertEqual(r1["opening_low"], 100.0)
        self.assertEqual(r2["opening_low"], 200.0)
        self.assertNotEqual(r1["session_date"], r2["session_date"])


# --------------------------------------------------------------------------- live helpers
class CompletedCandleTest(unittest.TestCase):
    def test_partial_candle_is_never_evaluated(self):
        now = datetime.combine(DAY, time(10, 30, 2), tzinfo=IST).timestamp()
        bars = [
            {"time": int(datetime.combine(DAY, time(9, 15), tzinfo=IST).timestamp()),
             "open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 1000},
            {"time": int(datetime.combine(DAY, time(10, 25), tzinfo=IST).timestamp()),
             "open": 100.5, "high": 102, "low": 100, "close": 101.8, "volume": 5000},
        ]
        V._CAND.pop("TEST", None)
        with mock.patch.object(V.F, "candles", return_value={"candles": bars}):
            df, payload = V._candles("TEST", fetch=True, now=now)
        self.assertIsNotNone(df)
        self.assertEqual(len(df), 1)                     # the 10:25 bar closes at 10:30:05
        self.assertEqual(df.index[0].minute, 15)
        V._CAND.pop("TEST", None)


class EventIdempotencyTest(unittest.TestCase):
    def test_duplicate_events_are_written_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = EventLog(Path(tmp) / "events.json")
            ev = [{"event_key": "2026-12-08:TEST:bull:IMPULSE_DETECTED:1", "event_type": "IMPULSE_DETECTED",
                   "time": 1, "symbol": "TEST", "session_date": "2026-12-08", "direction": "bull"}]
            self.assertEqual(len(log.append(ev)), 1)
            self.assertEqual(log.append(ev), [])
            self.assertEqual(len(log.rows()), 1)
            log2 = EventLog(Path(tmp) / "events.json")
            self.assertEqual(log2.append(ev), [])        # survives a restart too
            self.assertEqual(len(log2.rows()), 1)

    def test_replaying_a_completed_session_does_not_duplicate_events(self):
        r = eval_session(bull_day())
        keys = [e["event_key"] for e in r["events"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn("BREAKOUT_CONFIRMED", [e["event_type"] for e in r["events"]])


class LiveSessionResetTest(unittest.TestCase):
    """A tiny fake feed drives the real live tick; no network is touched."""

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.day1 = bull_day()
        self.day1 = frame(DAY, self.day1.values.tolist()[:10])          # through 10:00
        self.day2 = session(DAY + timedelta(days=1), n=75,
                            fill=(200.0, 200.3, 200.0, 200.1, 1000))
        self.day2 = frame(DAY + timedelta(days=1), self.day2.values.tolist()[:10])
        self.df = pd.concat([prior(), self.day1])
        self.clock = datetime.combine(DAY, time(10, 0), tzinfo=IST)
        self.universe = [{"sym": "TEST", "direction": "bull", "rank": 1}]
        self.stack.enter_context(mock.patch.object(V, "STATE_PATH", base / "state.json"))
        self.stack.enter_context(mock.patch.object(V, "TRADES_PATH", base / "trades.json"))
        self.stack.enter_context(mock.patch.object(V, "HISTORY", base / "history"))
        self.stack.enter_context(mock.patch.object(V, "EVENTS", EventLog(base / "events.json")))
        self.stack.enter_context(mock.patch.object(V, "_universe",
                                                   lambda: (list(self.universe), {"source": "test", "bull": 1, "bear": 0})))
        self.stack.enter_context(mock.patch.object(V, "_pivot", lambda *a, **k: None))
        self.stack.enter_context(mock.patch.object(V, "_live_quote", lambda sym, payload: (101.0, 0.5, {})))
        self.stack.enter_context(mock.patch.object(V.M, "is_active", lambda *a, **k: True))
        self.stack.enter_context(mock.patch.object(V.M, "is_open", lambda *a, **k: True))
        self.stack.enter_context(mock.patch.object(V.M, "market_status", lambda *a, **k: "open"))
        self.stack.enter_context(mock.patch.object(V.M, "now_ist", lambda: self.clock))
        self.stack.enter_context(mock.patch.object(V, "_candles",
                                                   lambda sym, fetch=True, now=None: (self.df, {"ltp": 101.0})))
        self.stack.enter_context(mock.patch.object(V, "CFG",
                                                   ORHConfig(apply_costs=False, slippage=0.0, exit_mode="c5")))
        V._CAND.clear(); V._PRECOMP.clear(); V._TRADES.clear(); V._ROW_CACHE.clear()
        V.STATE.update(date=None, session_date=None, rows=[], trades=[], updated=None, error=None)
        V.LAST["tick"] = 0.0

    def tearDown(self):
        self.stack.close()
        self.tmp.cleanup()
        V._CAND.clear(); V._PRECOMP.clear(); V._TRADES.clear(); V._ROW_CACHE.clear()
        V.STATE.update(date=None, session_date=None, rows=[], trades=[], updated=None, error=None)
        V.LAST["tick"] = 0.0

    def test_session_change_clears_previous_day_state(self):
        V.tick(force=True)
        self.assertIsNone(V.STATE["error"])
        self.assertEqual(V.STATE["session_date"], DAY)
        self.assertEqual(V.STATE["rows"][0]["opening_low"], 100.0)
        n_events = len(V.EVENTS.rows())
        self.assertGreater(n_events, 0)                 # impulse / pullback events

        V.tick(force=True)                              # replay the same candles
        self.assertEqual(len(V.EVENTS.rows()), n_events)  # idempotent keys

        # next session, with a completely different opening range
        self.clock = datetime.combine(DAY + timedelta(days=1), time(10, 0), tzinfo=IST)
        self.df = pd.concat([prior(), self.day1, self.day2])
        V.tick(force=True)
        self.assertIsNone(V.STATE["error"])
        self.assertEqual(V.STATE["session_date"], DAY + timedelta(days=1))
        self.assertEqual(V.STATE["rows"][0]["opening_low"], 200.0)
        self.assertTrue(all(k[0] == DAY + timedelta(days=1) for k in V._PRECOMP))
        self.assertEqual(V.STATE["trades"], [])


# --------------------------------------------------------------------------- point-in-time ranking
class RankingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "rankings"
        self.patch = mock.patch.object(R, "DIR", self.dir)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_no_future_snapshot_is_used(self):
        R.save_snapshot({"bull": [{"sym": "AAA", "rank": 1}], "bear": []},
                        when=datetime.combine(DAY, time(10, 0), tzinfo=IST))
        self.assertIsNone(R.snapshot_asof(datetime.combine(DAY, time(9, 20), tzinfo=IST)))
        hit = R.snapshot_asof(datetime.combine(DAY, time(10, 1), tzinfo=IST))
        self.assertIsNotNone(hit)
        self.assertEqual(hit["bull"][0]["sym"], "AAA")

    def test_reconstruction_ignores_bars_after_the_selection_time(self):
        d = DAY
        bars = [
            {"time": int(datetime.combine(d, time(9, 15), tzinfo=IST).timestamp()),
             "open": 100.0, "high": 100.6, "low": 99.9, "close": 100.5, "volume": 1000},
            {"time": int(datetime.combine(d, time(9, 20), tzinfo=IST).timestamp()),
             "open": 100.5, "high": 110.0, "low": 100.5, "close": 110.0, "volume": 1000},
            {"time": int(datetime.combine(d, time(10, 0), tzinfo=IST).timestamp()),
             "open": 110.0, "high": 120.0, "low": 109.0, "close": 120.0, "volume": 1000},
        ]
        df = frame(d, bars)
        other = frame(d, [
            {"time": int(datetime.combine(d, time(9, 15), tzinfo=IST).timestamp()),
             "open": 50.0, "high": 50.1, "low": 49.7, "close": 49.8, "volume": 1000},
        ])
        rec = R.reconstruct({"AAA": df, "BBB": other}, d,
                            datetime.combine(d, time(9, 20), tzinfo=IST),
                            prev_ranges={"AAA": 1.0, "BBB": 1.0})
        row = next(x for x in rec["bull"] + rec["bear"] if x["sym"] == "AAA")
        self.assertAlmostEqual(row["from_open"], 0.5, places=2)   # 09:15 close, not the 09:20 bar

    def test_select_dedupes_and_preserves_rank_and_direction(self):
        rows = R.select({
            "bull": [{"sym": "AAA", "rank": 1}, {"sym": "BBB", "rank": 2}],
            "bear": [{"sym": "AAA", "rank": 5}, {"sym": "CCC", "rank": 1}],
        }, top_n=20)
        by = {r["sym"]: r for r in rows}
        self.assertEqual(by["AAA"]["direction"], "bull")   # better rank wins
        self.assertEqual(by["AAA"]["rank"], 1)
        self.assertEqual(by["CCC"]["rank"], 1)
        self.assertEqual(len(rows), 3)


if __name__ == "__main__":
    unittest.main()
