"""Tests for model/label_v2.py — pure functions only, no training store needed.

Run with:  python -m unittest tests.test_label_v2 -v
"""
import unittest
from datetime import time

import numpy as np
import pandas as pd

from model.label_v2 import (
    MAE_LIMIT_R, STOP_BARS, TARGET_BARS, classify, r_net, walk,
)


def make_bars(ohlc):
    """(open, high, low, close) rows starting at 09:15 IST, 5 minutes apart."""
    times = []
    for i in range(len(ohlc)):
        minutes = 9 * 60 + 15 + 5 * i
        times.append(time(minutes // 60, minutes % 60))
    return pd.DataFrame(ohlc, columns=["open", "high", "low", "close"]).assign(time=times)


def result(stop=None, target=None, mae_3=0.0, mae_before_target=None):
    return {"stop_bar": stop, "target_bar": target, "mae_3": mae_3,
            "mae_before_target": mae_before_target}


class NetRTests(unittest.TestCase):
    def test_cost_is_a_price_fraction_converted_to_r(self):
        # 10 bps of a 100 entry on a 2-point risk = 0.10 price / 2 risk = 0.05R
        self.assertAlmostEqual(r_net(100.0, 2.0, 2.0), 1.95)
        # the same 10 bps on a 1% stop costs twice as much in R
        self.assertAlmostEqual(r_net(100.0, 1.0, 2.0), 1.90)
        # a tight 0.25% stop: 0.4R, nowhere near 0.001R
        self.assertAlmostEqual(r_net(1000.0, 2.5, 2.0), 1.60)

    def test_not_a_fixed_milli_r(self):
        # 0.25% stop: the cost is 0.4R, so the net is nowhere near 1.999R
        self.assertAlmostEqual(r_net(100.0, 0.25, 2.0), 1.60)
        self.assertNotAlmostEqual(r_net(100.0, 0.25, 2.0), 1.999, places=3)

    def test_bad_risk_is_nan(self):
        self.assertTrue(np.isnan(r_net(100.0, 0.0, 2.0)))
        self.assertTrue(np.isnan(r_net(100.0, -1.0, 2.0)))


class WalkTests(unittest.TestCase):
    def test_entry_bar_is_bar_one(self):
        out = walk(make_bars([(100, 104, 99, 103), (103, 103, 102, 103)]), 0, 100.0, 98.0, 2.0)
        self.assertEqual(out["target_bar"], 1)
        self.assertIsNone(out["stop_bar"])
        self.assertAlmostEqual(out["r_multiple"], 2.0)
        self.assertAlmostEqual(out["mae_before_target"], 0.5)

    def test_stop_on_the_entry_bar(self):
        out = walk(make_bars([(100, 101, 97.5, 98), (98, 99, 97, 98)]), 0, 100.0, 98.0, 2.0)
        self.assertEqual(out["stop_bar"], 1)
        self.assertIsNone(out["target_bar"])
        self.assertAlmostEqual(out["r_multiple"], -1.0)
        self.assertEqual(out["exit_reason"], "STOP_HIT")

    def test_same_bar_stop_and_target_resolves_to_stop(self):
        out = walk(make_bars([(100, 105, 97, 100)]), 0, 100.0, 98.0, 2.0)
        self.assertEqual(out["stop_bar"], 1)
        self.assertIsNone(out["target_bar"])
        self.assertEqual(out["exit_reason"], "STOP_HIT")
        self.assertAlmostEqual(out["r_multiple"], -1.0)

    def test_target_bar_counting(self):
        bars = make_bars([(100, 100.5, 99.5, 100), (100, 101, 99.5, 100), (100, 104, 100, 104)])
        out = walk(bars, 0, 100.0, 98.0, 2.0)
        self.assertEqual(out["target_bar"], 3)
        self.assertAlmostEqual(out["mae_before_target"], 0.25)   # 0.5 price / 2 risk

    def test_fills_are_at_the_barrier_not_the_pokethrough(self):
        out = walk(make_bars([(100, 106, 99, 105)]), 0, 100.0, 98.0, 2.0)
        self.assertAlmostEqual(out["exit_price"], 104.0)          # capped at +2R
        self.assertAlmostEqual(out["r_multiple"], 2.0)
        self.assertAlmostEqual(out["mfe"], 3.0)                   # MFE still sees the high

    def test_gap_through_stop_fills_at_stop(self):
        out = walk(make_bars([(100, 100, 96, 96.5)]), 0, 100.0, 98.0, 2.0)
        self.assertAlmostEqual(out["exit_price"], 98.0)           # not 96.5
        self.assertAlmostEqual(out["r_multiple"], -1.0)

    def test_time_barrier(self):
        out = walk(make_bars([(100, 100.2, 99.8, 100), (100, 100.6, 99.9, 100.5)]),
                   0, 100.0, 98.0, 2.0, time_barrier=time(9, 20))
        self.assertEqual(out["exit_reason"], "TIME_BARRIER_POSITIVE")
        self.assertAlmostEqual(out["r_multiple"], 0.25)

    def test_cost_pct_is_applied_like_the_pipeline(self):
        out = walk(make_bars([(100, 104, 99, 103)]), 0, 100.0, 98.0, 2.0, cost_pct=0.0010)
        self.assertAlmostEqual(out["r_multiple"], 1.95)

    def test_entry_offset_is_respected(self):
        bars = make_bars([(90, 91, 89, 90), (100, 104, 99, 103)])
        out = walk(bars, 1, 100.0, 98.0, 2.0)
        self.assertEqual(out["target_bar"], 1)


class ClassifyTests(unittest.TestCase):
    def test_stop_window_boundary(self):
        self.assertEqual(classify(result(stop=3))["cls_reversal"], 1)
        self.assertEqual(classify(result(stop=4))["cls_reversal"], 0)

    def test_mae_boundary_is_inclusive(self):
        self.assertEqual(classify(result(mae_3=MAE_LIMIT_R))["cls_reversal"], 1)
        self.assertEqual(classify(result(mae_3=MAE_LIMIT_R - 0.001))["cls_reversal"], 0)

    def test_runner_requires_a_clean_mae(self):
        clean = classify(result(target=5, mae_3=0.1, mae_before_target=0.49))
        self.assertEqual((clean["cls_runner"], clean["cls_reversal"]), (1, 0))
        dirty = classify(result(target=5, mae_3=0.1, mae_before_target=0.5))
        self.assertEqual((dirty["cls_runner"], dirty["cls_reversal"]), (0, 0))

    def test_target_window_boundary(self):
        self.assertEqual(classify(result(target=TARGET_BARS, mae_before_target=0.1))["cls_runner"], 1)
        self.assertEqual(classify(result(target=TARGET_BARS + 1, mae_before_target=0.1))["cls_runner"], 0)

    def test_reversal_takes_precedence_over_runner(self):
        # both conditions true at once: reversal must win
        out = classify(result(stop=2, target=4, mae_3=0.1, mae_before_target=0.1))
        self.assertEqual(out["cls_reversal"], 1)
        self.assertEqual(out["cls_runner"], 0)
        self.assertEqual(out["cls_weak"], 0)
        self.assertEqual(out["cls_v2"], 0)

    def test_exactly_one_class_across_the_grid(self):
        for stop in (None, 1, STOP_BARS, STOP_BARS + 1):
            for target in (None, 3, TARGET_BARS, TARGET_BARS + 1):
                for mae_3 in (0.0, 0.25, MAE_LIMIT_R, 0.9):
                    for mae_bt in (None, 0.1, 0.49, MAE_LIMIT_R):
                        out = classify(result(stop, target, mae_3, mae_bt))
                        self.assertEqual(out["cls_reversal"] + out["cls_runner"] + out["cls_weak"], 1,
                                         (stop, target, mae_3, mae_bt))
                        expected = 0 if out["cls_reversal"] else (2 if out["cls_runner"] else 1)
                        self.assertEqual(out["cls_v2"], expected)

    def test_reversal_does_not_require_a_stop(self):
        out = classify(result(stop=None, mae_3=0.8))
        self.assertEqual(out["cls_reversal"], 1)

    def test_weak_when_neither(self):
        out = classify(result(stop=6, target=None, mae_3=0.2))
        self.assertEqual((out["cls_reversal"], out["cls_runner"], out["cls_weak"]), (0, 0, 1))


class IntegrationTests(unittest.TestCase):
    """A hand-built session that exercises walk + classify together."""

    def test_early_stop_is_a_reversal_even_if_it_would_have_run(self):
        bars = make_bars([(100, 100.2, 97.0, 97.2), (97.2, 106, 97, 105)])
        out = walk(bars, 0, 100.0, 98.0, 2.0)
        labels = classify(out)
        self.assertEqual((labels["cls_reversal"], labels["cls_runner"], labels["cls_weak"]), (1, 0, 0))

    def test_clean_runner(self):
        bars = make_bars([(100, 100.4, 99.6, 100), (100, 100.8, 99.7, 100.5),
                          (100.5, 104, 100.3, 104)])
        out = walk(bars, 0, 100.0, 98.0, 2.0)
        labels = classify(out)
        self.assertEqual((labels["cls_reversal"], labels["cls_runner"], labels["cls_weak"]), (0, 1, 0))

    def test_slow_grind_target_is_weak_not_runner(self):
        rows = [(100, 100.4, 99.6, 100)]
        rows += [(100 + 0.2 * i, 100 + 0.2 * i + 0.3,
                  100 + 0.2 * i - 0.3, 100 + 0.2 * i + 0.1)
                 for i in range(1, 20)]
        out = walk(make_bars(rows), 0, 100.0, 98.0, 2.0)
        self.assertEqual(out["target_bar"], 20)       # +2R takes until bar 20
        self.assertIsNone(out["stop_bar"])
        labels = classify(out)
        self.assertEqual((labels["cls_reversal"], labels["cls_runner"], labels["cls_weak"]), (0, 0, 1))


if __name__ == "__main__":
    unittest.main()
