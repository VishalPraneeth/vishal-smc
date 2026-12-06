"""Floor pivot tests: formulas, completed-session/week basis, IST and caching."""
import unittest
from datetime import date, datetime

import pandas as pd

from sx import market as M
from sx import pivots as P


def ist(y, mo, d, h=10, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=M.IST)


def frame(rows):
    """rows: (IST date string, high, low, close); stored as UTC like Yahoo daily bars."""
    idx = pd.to_datetime([r[0] + " 03:45" for r in rows], utc=True)   # 09:15 IST
    return pd.DataFrame({"high": [r[1] for r in rows], "low": [r[2] for r in rows],
                         "close": [r[3] for r in rows]}, index=idx)


class FloorPivotTest(unittest.TestCase):
    def setUp(self):
        P.clear_cache()

    def test_formula(self):
        lv = P.floor_pivots(110, 90, 100)
        self.assertAlmostEqual(lv["P"], 100.0)
        self.assertAlmostEqual(lv["R1"], 110.0)
        self.assertAlmostEqual(lv["S1"], 90.0)
        self.assertAlmostEqual(lv["R2"], 120.0)
        self.assertAlmostEqual(lv["S2"], 80.0)
        self.assertEqual(set(lv), set(P.LEVELS))

    def test_bad_basis_is_rejected(self):
        with self.assertRaises(P.PivotDataError):
            P.floor_pivots(90, 110, 100)
        with self.assertRaises(P.PivotDataError):
            P.floor_pivots(float("nan"), 90, 100)

    def test_daily_basis_excludes_the_target_bar(self):
        df = frame([("2026-12-03", 110, 90, 100), ("2026-12-04", 115, 95, 105),
                    ("2026-12-07", 120, 100, 110)])       # today's partial bar
        b = P.daily_basis(df, date(2026, 12, 7))
        self.assertEqual(b["date"], "2026-12-04")
        self.assertEqual((b["high"], b["low"], b["close"]), (115, 95, 105))

    def test_weekend_targets_next_trading_day(self):
        self.assertEqual(P.target_day(ist(2026, 12, 5), hol=set()), date(2026, 12, 7))
        self.assertEqual(P.target_day(ist(2026, 12, 6), hol=set()), date(2026, 12, 7))

    def test_holiday_is_skipped(self):
        self.assertEqual(P.target_day(ist(2026, 12, 4), hol={"2026-12-04"}), date(2026, 12, 7))

    def test_injected_clock_is_converted_to_ist(self):
        from datetime import timezone
        # 20:00 UTC on Friday is 01:30 IST on Saturday, so the target is Monday.
        utc = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
        self.assertEqual(P.target_day(utc, hol=set()), date(2026, 12, 7))

    def test_trading_day_is_kept(self):
        self.assertEqual(P.target_day(ist(2026, 12, 4), hol=set()), date(2026, 12, 4))

    def test_weekly_basis_is_the_previous_complete_week(self):
        df = frame([
            ("2026-11-30", 100, 90, 95),    # previous week
            ("2026-12-01", 105, 94, 102),
            ("2026-12-04", 112, 98, 108),
            ("2026-12-07", 120, 110, 118),  # current week: must not be used
            ("2026-12-08", 122, 115, 120),
        ])
        b = P.weekly_basis(df, date(2026, 12, 9))
        self.assertEqual(b["week_start"], "2026-11-30")
        self.assertEqual((b["from"], b["to"]), ("2026-11-30", "2026-12-04"))
        self.assertEqual((b["high"], b["low"], b["close"]), (112, 90, 108))

    def test_weekly_on_monday_uses_last_week(self):
        df = frame([("2026-12-04", 112, 98, 108), ("2026-12-07", 120, 110, 118)])
        b = P.weekly_basis(df, date(2026, 12, 7))
        self.assertEqual(b["week_start"], "2026-11-30")

    def test_naive_index_is_rejected(self):
        df = pd.DataFrame({"high": [1.0], "low": [1.0], "close": [1.0]},
                          index=pd.to_datetime(["2026-12-04"]))
        with self.assertRaises(P.PivotDataError):
            P.daily_basis(df, date(2026, 12, 7))

    def test_utc_bar_is_bucketed_by_ist_date(self):
        # 20:00 UTC on 4 Dec is 01:30 IST on 5 Dec, so it must not be the 4 Dec basis.
        idx = pd.to_datetime(["2026-12-04 03:45", "2026-12-04 20:00"], utc=True)
        df = pd.DataFrame({"high": [110, 200], "low": [90, 180], "close": [100, 190]}, index=idx)
        b = P.daily_basis(df, date(2026, 12, 5))
        self.assertEqual(b["date"], "2026-12-04")
        self.assertEqual(b["high"], 110)

    def test_daily_cache_recalculates_on_a_new_session(self):
        df = frame([("2026-12-03", 110, 90, 100), ("2026-12-04", 115, 95, 105)])
        a = P.levels_for("TEST", "daily", daily=df, now=ist(2026, 12, 4), hol=set())
        b = P.levels_for("TEST", "daily", daily=df, now=ist(2026, 12, 4, 14), hol=set())
        self.assertIs(a, b)                                  # same session: cached
        c = P.levels_for("TEST", "daily", daily=df, now=ist(2026, 12, 7), hol=set())
        self.assertIsNot(a, c)
        self.assertEqual(a["basis"]["date"], "2026-12-03")
        self.assertEqual(c["basis"]["date"], "2026-12-04")

    def test_weekly_cache_holds_for_the_whole_week(self):
        df = frame([("2026-12-04", 112, 98, 108), ("2026-12-07", 120, 110, 118)])
        a = P.levels_for("TEST", "weekly", daily=df, now=ist(2026, 12, 7), hol=set())
        b = P.levels_for("TEST", "weekly", daily=df, now=ist(2026, 12, 9), hol=set())
        self.assertIs(a, b)                                  # same target week: cached
        c = P.levels_for("TEST", "weekly", daily=df, now=ist(2026, 12, 14), hol=set())
        self.assertIsNot(a, c)

    def test_payload_is_available_and_rounded(self):
        df = frame([("2026-12-03", 110, 90, 100)])
        out = P.levels_for("TEST", "daily", daily=df, now=ist(2026, 12, 4), hol=set())
        self.assertTrue(out["available"])
        self.assertEqual(out["target"], "2026-12-04")
        self.assertEqual(out["basis"]["date"], "2026-12-03")
        self.assertEqual(out["levels"], {"P": 100.0, "R1": 110.0, "R2": 120.0, "S1": 90.0, "S2": 80.0})

    def test_unavailable_without_a_completed_bar(self):
        df = frame([("2026-12-04", 110, 90, 100)])
        out = P.levels_for("TEST", "daily", daily=df, now=ist(2026, 12, 4), hol=set())
        self.assertFalse(out["available"])
        self.assertIsNone(out["levels"])


if __name__ == "__main__":
    unittest.main()
