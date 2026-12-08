"""Market Leaders watchlist: allocation, stability, pins, sessions, empty rankings."""
import json
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from leaders.watchlist import MAX_SLOTS, Watchlist
from leaders import service as ML
from sm import market as M
from sm import feed as F


def rankings(bull=(), bear=()):
    return {"bull": [{"sym": s, "rank": i + 1} for i, s in enumerate(bull)],
            "bear": [{"sym": s, "rank": i + 1} for i, s in enumerate(bear)]}


class Day:
    def __init__(self, day="2026-12-08"):
        self.day = day

    def __call__(self):
        return self.day


class LeadersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "leaders.json"
        self.day = Day()
        self.w = Watchlist(self.path, today=self.day)

    def tearDown(self):
        self.tmp.cleanup()

    def syms(self, side):
        return [s["sym"] for s in self.w.state["slots"][side]]

    def test_default_allocation(self):
        self.assertEqual(self.w.state["config"]["bull"], 4)
        self.assertEqual(self.w.state["config"]["bear"], 4)
        self.w.reconcile(rankings("ABCD", "WXYZ"))
        self.assertEqual(self.syms("bull"), ["A", "B", "C", "D"])
        self.assertEqual(self.syms("bear"), ["W", "X", "Y", "Z"])
        self.assertEqual(self.w._total(), 8)

    def test_bullish_only(self):
        self.w.configure(bull=8, bear=0)
        self.w.reconcile(rankings(list("ABCDEFGH"), list("WXYZ")))
        self.assertEqual(self.syms("bull"), list("ABCDEFGH"))
        self.assertEqual(self.syms("bear"), [])

    def test_bearish_only(self):
        self.w.configure(bull=0, bear=8)
        self.w.reconcile(rankings(list("ABCD"), list("WXYZEFGH")))
        self.assertEqual(self.syms("bull"), [])
        self.assertEqual(self.syms("bear"), list("WXYZEFGH"))

    def test_custom_six_two(self):
        self.w.configure(bull=6, bear=2)
        self.w.reconcile(rankings(list("ABCDEFG"), list("WXYZ")))
        self.assertEqual(self.syms("bull"), list("ABCDEF"))
        self.assertEqual(self.syms("bear"), ["W", "X"])

    def test_duplicate_candidate_is_used_once(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], ["A", "E", "F", "G"]))
        flat = self.syms("bull") + self.syms("bear")
        self.assertEqual(len(flat), len(set(flat)))
        self.assertIn("A", self.syms("bull"))
        self.assertNotIn("A", self.syms("bear"))

    def test_new_stock_needs_two_evaluations(self):
        self.w.reconcile(rankings(["A", "B", "C", "D", "E"], []))
        self.w.reconcile(rankings(["A", "B", "C", "E", "D"], []))
        self.assertEqual(self.syms("bull"), ["A", "B", "C", "D"])   # E is stable once, no move
        self.w.reconcile(rankings(["A", "B", "C", "E", "D"], []))
        self.assertEqual(self.syms("bull"), ["A", "B", "C", "E"])

    def test_unpinned_stock_dropping_out(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], []))
        self.w.reconcile(rankings(["A", "B", "D", "E"], []))
        self.assertIn("C", self.syms("bull"))
        self.w.reconcile(rankings(["A", "B", "D", "E"], []))
        self.assertEqual(self.syms("bull"), ["A", "B", "E", "D"][:4])
        self.assertNotIn("C", self.syms("bull"))

    def test_pinned_stock_stays_when_it_drops_out(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], []))
        self.assertTrue(self.w.pin("C", True))
        for _ in range(3):
            self.w.reconcile(rankings(["A", "B", "D", "E"], []))
        slots = self.w.state["slots"]["bull"]
        self.assertIn("C", [s["sym"] for s in slots])
        self.assertTrue(next(s for s in slots if s["sym"] == "C")["pinned"])
        self.assertEqual(len(slots), 4)
        self.assertNotIn("E", [s["sym"] for s in slots])    # pin keeps E out of the allocation

    def test_pin_survives_reload(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], []))
        self.w.pin("B", True)
        again = Watchlist(self.path, today=self.day)
        slot = next(s for s in again.state["slots"]["bull"] if s["sym"] == "B")
        self.assertTrue(slot["pinned"])

    def test_repeated_rankings_do_not_churn(self):
        self.w.reconcile(rankings(["A", "B", "C", "D", "E"], []))
        before = json.dumps(self.w.state["slots"])
        for _ in range(4):
            self.w.reconcile(rankings(["A", "B", "C", "D", "E"], []))
        self.assertEqual(before, json.dumps(self.w.state["slots"]))

    def test_new_session_rebuilds_and_clears_temporary_pins(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], []))
        self.w.pin("A", True)
        self.day.day = "2026-12-09"
        self.w.reconcile(rankings(["E", "F", "G", "H"], []))
        self.assertEqual(self.w.state["session"], "2026-12-09")
        self.assertEqual(self.syms("bull"), ["E", "F", "G", "H"])
        self.assertFalse(any(s["pinned"] for s in self.w.state["slots"]["bull"]))

    def test_persistent_pins_survive_session(self):
        self.w.configure(bull=4, bear=4, persist_pins=True)
        self.w.reconcile(rankings(["A", "B", "C", "D"], []))
        self.w.pin("A", True)
        self.day.day = "2026-12-09"
        self.w.reconcile(rankings(["E", "F", "G", "H"], []))
        self.assertIn("A", self.syms("bull"))
        self.assertTrue(next(s for s in self.w.state["slots"]["bull"] if s["sym"] == "A")["pinned"])

    def test_browser_reload_restores_same_watchlist(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], ["W", "X", "Y", "Z"]))
        self.w.pin("C", True)
        before = json.dumps(self.w.state["slots"])
        again = Watchlist(self.path, today=self.day)
        self.assertEqual(before, json.dumps(again.state["slots"]))

    def test_empty_rankings_leave_empty_slots(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], []))
        self.w.reconcile(rankings([], []))
        self.assertEqual(self.syms("bull"), [None, None, None, None])
        self.assertEqual(self.w._total(), 0)

    def test_all_eight_slots_fill(self):
        self.w.reconcile(rankings(["A", "B", "C", "D", "E"], ["W", "X", "Y", "Z", "V"]))
        flat = self.syms("bull") + self.syms("bear")
        self.assertEqual(len(flat), MAX_SLOTS)
        self.assertEqual(len(set(flat)), MAX_SLOTS)

    def test_quota_conflict_never_exceeds_eight(self):
        self.w.reconcile(rankings(["A", "B", "C", "D"], ["W", "X", "Y", "Z"]))
        for s in ("A", "B", "C", "D", "W", "X"):
            self.w.pin(s, True)
        self.w.configure(bull=1, bear=1)          # pins overflow both allocations
        self.assertLessEqual(self.w._total(), MAX_SLOTS)
        self.assertTrue({"A", "B", "C", "D"}.issubset(set(self.syms("bull"))))

    def test_invalid_allocation_is_rejected(self):
        with self.assertRaises(ValueError):
            self.w.configure(bull=6, bear=4)
        with self.assertRaises(ValueError):
            self.w.configure(bull=9, bear=0)


class FreshnessTest(unittest.TestCase):
    def test_live_requires_an_active_fresh_feed(self):
        self.assertEqual(ML.freshness(True, 5), "live")
        self.assertEqual(ML.freshness(True, 5, live=False), "stale")
        self.assertEqual(ML.freshness(True, 500), "stale")      # reconnecting / no ticks
        self.assertEqual(ML.freshness(True, None), "stale")
        self.assertEqual(ML.freshness(False, 500), "closed")

    def test_feed_time_module_is_not_shadowed(self):
        # A `from datetime import time` once shadowed the stdlib module and
        # crashed the feed loop with "time has no attribute sleep".
        self.assertTrue(hasattr(F.time, "sleep"))
        self.assertTrue(hasattr(F.time, "time"))

    def test_post_close_buffer_is_closed_not_live(self):
        # 15:30–15:45 still polls, but the strict session is closed.
        self.assertEqual(ML.freshness(True, 5, session_open=False), "closed")
        self.assertEqual(ML.freshness(True, 5, session_open=True), "live")


class LiveBarTest(unittest.TestCase):
    def test_five_minute_boundaries_and_no_duplicates(self):
        now = M.now_ist()
        base = now.replace(hour=9, minute=15, second=0, microsecond=0)
        mins = pd.date_range(base, periods=12, freq="1min", tz=M.IST)
        closes = pd.Series([100, 101, 102, 101, 100, 99, 100, 101, 102, 103, 104, 105], index=mins)
        with unittest.mock.patch.object(F, "GOT", {"TEST.NS": {"closes": closes}}), \
             unittest.mock.patch.dict(F.STATE, {"meta": {"TEST": {"open": 100}}}, clear=False):
            bars = F.live_bars("TEST")
        self.assertEqual(len(bars), 3)                          # 09:15, 09:20, 09:25
        self.assertTrue(all(b["time"] % 300 == 0 for b in bars))
        self.assertEqual([b["time"] for b in bars], sorted({b["time"] for b in bars}))
        self.assertEqual(bars[0]["open"], 100)
        self.assertEqual(bars[0]["high"], 102)
        self.assertEqual(bars[0]["low"], 100)

    def test_duplicate_minutes_collapse_to_one_bar(self):
        now = M.now_ist()
        base = now.replace(hour=9, minute=15, second=0, microsecond=0)
        idx = pd.DatetimeIndex([base, base, base + pd.Timedelta(minutes=1)])
        closes = pd.Series([100, 101, 99], index=idx)
        with unittest.mock.patch.object(F, "GOT", {"TEST.NS": {"closes": closes}}), \
             unittest.mock.patch.dict(F.STATE, {"meta": {"TEST": {"open": 100}}}, clear=False):
            bars = F.live_bars("TEST")
        self.assertEqual(len([b for b in bars if b["time"] == int(base.timestamp())]), 1)


class CandleNormalizationTest(unittest.TestCase):
    def test_closing_auction_print_folds_into_last_candle(self):
        base = pd.Timestamp("2026-12-08 15:20", tz=M.IST)
        idx = pd.DatetimeIndex([base, base + pd.Timedelta(minutes=5),
                                base + pd.Timedelta(minutes=10)]).tz_convert("UTC")
        df = pd.DataFrame({
            "open": [1243.4, 1242.6, 1251.0],
            "high": [1243.5, 1245.9, 1251.0],
            "low": [1242.1, 1242.1, 1251.0],
            "close": [1242.6, 1245.9, 1251.0],
            "volume": [32598, 42690, 0],
        }, index=idx)
        meta = {"regularMarketPrice": 1251.0, "chartPreviousClose": 1200.0}
        F._HIST.clear()
        with unittest.mock.patch.object(F, "_frame", return_value=(df, meta, "VOLTAS.NS")):
            d = F.candles("TESTVOL", "5m", ttl=0)
        self.assertEqual(len(d["candles"]), 2)
        last = d["candles"][-1]
        self.assertEqual(last["time"], int(base.timestamp()) + 300)
        self.assertEqual(last["close"], 1251.0)      # official close kept
        self.assertEqual(last["high"], 1251.0)
        self.assertEqual(last["volume"], 42690)      # closing print adds no volume


if __name__ == "__main__":
    unittest.main()
