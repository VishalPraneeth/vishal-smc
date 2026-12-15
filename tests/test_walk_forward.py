"""Tests for model/walk_forward.py.

Everything here runs on small synthetic frames: the harness must be correct
before it is pointed at the real events file, and the tests must not depend on
the training store.  Run with:

    python -m unittest tests.test_walk_forward -v
"""
import unittest

import numpy as np
import pandas as pd

from model.walk_forward import (
    add_net_r, bootstrap_ci, build_folds, daily_metrics, fold_frames,
    run, select_first, select_oracle, select_random, session_bootstrap_indices,
)


def make_events(years=(2022, 2023, 2024, 2025, 2026), per_year=6, per_day=2, cost=0.0):
    """One session on the 15th of each month; `per_day` events per session."""
    rows = []
    for year in years:
        for month in range(1, per_year + 1):
            date = pd.Timestamp(year=year, month=month, day=15)
            for i in range(per_day):
                rows.append({
                    "date": date,
                    "symbol": f"S{i}",
                    "trigger_time": f"09:{45 + 5 * i:02d}:00",
                    "good_trade": int((i + month) % 2),
                    "r_multiple": float(i),
                    "risk_pct": 1.0,
                })
    frame = pd.DataFrame(rows)
    frame = add_net_r(frame, cost)
    return frame.sort_values(["date", "trigger_time", "symbol"]).reset_index(drop=True)


class FoldTests(unittest.TestCase):
    def setUp(self):
        self.events = make_events()
        self.sessions = pd.DatetimeIndex(sorted(self.events["date"].unique()))

    def test_three_folds_over_five_years(self):
        folds = build_folds(self.sessions, purge=0, embargo=0)
        self.assertEqual(len(folds), 3)
        self.assertEqual([sorted(set(f.test.year)) for f in folds], [[2024], [2025], [2026]])

    def test_partitions_are_chronological(self):
        for fold in build_folds(self.sessions, purge=1, embargo=1):
            self.assertLess(fold.train.max(), fold.val.min())
            self.assertLess(fold.val.max(), fold.test.min())
            self.assertLess(fold.purge_train.max(), fold.embargo_val.min())

    def test_train_window_expands(self):
        folds = build_folds(self.sessions, purge=1, embargo=1)
        self.assertTrue(set(folds[0].train) < set(folds[1].train))
        self.assertTrue(set(folds[1].train) < set(folds[2].train))

    def test_purge_and_embargo_drop_one_session_at_each_boundary(self):
        fold = build_folds(self.sessions, purge=1, embargo=1)[0]
        self.assertEqual(len(fold.purge_train), 1)
        self.assertEqual(len(fold.embargo_val), 1)
        self.assertEqual(len(fold.purge_val), 1)
        self.assertEqual(len(fold.embargo_test), 1)
        self.assertEqual(len(fold.excluded), 4)

        gap = self.sessions[(self.sessions > fold.train.max()) & (self.sessions < fold.val.min())]
        self.assertEqual(len(gap), 2)
        self.assertIn(fold.purge_train[0], gap)
        self.assertIn(fold.embargo_val[0], gap)

    def test_zero_purge_leaves_adjacent_boundaries(self):
        fold = build_folds(self.sessions, purge=0, embargo=0)[0]
        self.assertEqual(len(fold.excluded), 0)
        gap = self.sessions[(self.sessions > fold.train.max()) & (self.sessions < fold.val.min())]
        self.assertEqual(len(gap), 0)

    def test_every_session_lands_in_exactly_one_place(self):
        for fold in build_folds(self.sessions, purge=1, embargo=1):
            groups = [set(fold.train), set(fold.val), set(fold.test), set(fold.excluded)]
            span = self.sessions[(self.sessions >= fold.train.min())
                                 & (self.sessions <= fold.test.max())]
            self.assertEqual(set().union(*groups), set(span))
            for i in range(len(groups)):
                for j in range(i + 1, len(groups)):
                    self.assertFalse(groups[i] & groups[j])

    def test_partitions_have_no_holes(self):
        for fold in build_folds(self.sessions, purge=1, embargo=1):
            for part in (fold.train, fold.val, fold.test):
                inside = self.sessions[(self.sessions >= part.min()) & (self.sessions <= part.max())]
                self.assertEqual(list(part), list(inside))

    def test_excluded_sessions_are_not_in_any_partition(self):
        fold = build_folds(self.sessions, purge=1, embargo=1)[0]
        for excluded in fold.excluded:
            self.assertNotIn(excluded, fold.train)
            self.assertNotIn(excluded, fold.val)
            self.assertNotIn(excluded, fold.test)

    def test_negative_purge_is_rejected(self):
        with self.assertRaises(ValueError):
            build_folds(self.sessions, purge=-1)

    def test_frames_contain_only_their_partition(self):
        fold = build_folds(self.sessions, purge=1, embargo=1)[0]
        train, val, test = fold_frames(self.events, fold)
        self.assertEqual(set(train["date"]), set(fold.train))
        self.assertEqual(set(val["date"]), set(fold.val))
        self.assertEqual(set(test["date"]), set(fold.test))
        span = self.events[(self.events["date"] >= fold.train.min())
                           & (self.events["date"] <= fold.test.max())]
        expected = span[~span["date"].isin(fold.excluded)]
        self.assertEqual(len(train) + len(val) + len(test), len(expected))


class NetRTests(unittest.TestCase):
    def test_cost_is_expressed_in_r_from_risk_pct(self):
        frame = pd.DataFrame({"r_multiple": [2.0], "risk_pct": [1.0]})
        out = add_net_r(frame, cost=0.0010)
        self.assertAlmostEqual(out["net_r"].iloc[0], 1.9)   # 0.10% price move / 1% risk

    def test_zero_cost_keeps_gross(self):
        frame = pd.DataFrame({"r_multiple": [2.0], "risk_pct": [1.0]})
        self.assertAlmostEqual(add_net_r(frame, cost=0.0)["net_r"].iloc[0], 2.0)

    def test_non_positive_risk_is_nan_not_inf(self):
        frame = pd.DataFrame({"r_multiple": [1.0, 1.0], "risk_pct": [1.0, 0.0]})
        out = add_net_r(frame, cost=0.0010)
        self.assertTrue(np.isfinite(out["net_r"].iloc[0]))
        self.assertTrue(np.isnan(out["net_r"].iloc[1]))


class BootstrapTests(unittest.TestCase):
    def test_indices_resample_whole_sessions(self):
        idx = session_bootstrap_indices(7, n_boot=25, seed=3)
        self.assertEqual(idx.shape, (25, 7))
        self.assertTrue(((idx >= 0) & (idx < 7)).all())
        self.assertTrue(all(len(row) == 7 for row in idx))
        self.assertTrue(any(len(set(row)) < 7 for row in idx))

    def test_reproducible_with_the_same_seed(self):
        first = bootstrap_ci([0.0, 1.0, 0.5, 0.25], n_boot=200, seed=11)
        second = bootstrap_ci([0.0, 1.0, 0.5, 0.25], n_boot=200, seed=11)
        self.assertEqual(first, second)

    def test_different_seed_changes_the_draws(self):
        a = session_bootstrap_indices(4, 200, seed=11)
        b = session_bootstrap_indices(4, 200, seed=12)
        self.assertFalse(np.array_equal(a, b))

    def test_constant_series_has_zero_width(self):
        stat = bootstrap_ci([0.4] * 10, n_boot=100, seed=0)
        self.assertAlmostEqual(stat["mean"], 0.4)
        self.assertAlmostEqual(stat["lo"], 0.4)
        self.assertAlmostEqual(stat["hi"], 0.4)

    def test_empty_series(self):
        self.assertEqual(bootstrap_ci([])["n"], 0)


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self.events = make_events(years=(2024,), per_year=1, per_day=6)
        self.day = self.events

    def test_first_takes_the_earliest_setups(self):
        shuffled = self.day.sample(frac=1, random_state=0)
        picks = select_first(shuffled, 3, None)
        self.assertEqual(shuffled.loc[picks, "trigger_time"].tolist(),
                         sorted(self.day["trigger_time"])[:3])

    def test_oracle_is_the_upper_bound(self):
        for k in (1, 2, 3):
            first = self.day.loc[select_first(self.day, k, None), "net_r"].mean()
            oracle = self.day.loc[select_oracle(self.day, k, None), "net_r"].mean()
            self.assertGreaterEqual(oracle + 1e-12, first)
            rng = np.random.default_rng([0, k])
            for _ in range(20):
                random_pick = self.day.loc[select_random(self.day, k, rng), "net_r"].mean()
                self.assertGreaterEqual(oracle + 1e-12, random_pick)

    def test_random_is_seeded(self):
        a = select_random(self.day, 2, np.random.default_rng([5, 3]))
        b = select_random(self.day, 2, np.random.default_rng([5, 3]))
        self.assertEqual(list(a), list(b))

    def test_random_picks_distinct_in_day_rows(self):
        picks = select_random(self.day, 4, np.random.default_rng([2, 4]))
        self.assertEqual(len(picks), 4)
        self.assertEqual(len(set(picks)), 4)
        self.assertTrue(set(picks).issubset(set(self.day.index)))


class DailyMetricsTests(unittest.TestCase):
    def _events(self):
        rows = [{"date": pd.Timestamp("2024-01-02"), "symbol": "A", "trigger_time": "09:45:00",
                 "good_trade": 0, "r_multiple": -1.0, "risk_pct": 1.0}]
        for i in range(9):
            rows.append({"date": pd.Timestamp("2024-01-03"), "symbol": f"B{i}",
                         "trigger_time": f"09:{45 + i:02d}:00", "good_trade": 1,
                         "r_multiple": 1.0, "risk_pct": 1.0})
        return add_net_r(pd.DataFrame(rows), cost=0.0)

    def test_sessions_are_weighted_equally_not_rows(self):
        table = daily_metrics(self._events(), select_first, 1, seed=0)
        self.assertEqual(len(table), 2)
        self.assertAlmostEqual(table["prec"].mean(), 0.5)      # not 9/10

    def test_days_with_too_few_candidates_are_skipped(self):
        table = daily_metrics(self._events(), select_first, 3, seed=0)
        self.assertEqual(len(table), 1)
        self.assertEqual(table["date"].iloc[0], pd.Timestamp("2024-01-03"))

    def test_metrics_are_bounded(self):
        table = daily_metrics(make_events(per_day=4), select_first, 2, seed=0)
        self.assertTrue(table["prec"].between(0.0, 1.0).all())


class RunTests(unittest.TestCase):
    def setUp(self):
        # 4 events a day so k=3 has eligible sessions in every fold
        self.events = make_events(per_day=4)

    def test_every_fold_is_scored_for_every_selector(self):
        result = run(self.events, 1, 1, (3,), 50, 0,
                     ["first", "random", "oracle"], verbose=False)
        self.assertEqual(len(result["folds"]), 3)
        for fold in result["folds"]:
            self.assertEqual(set(fold["scores"]), {"first@3", "random@3", "oracle@3"})
            self.assertEqual(fold["scores"]["first@3"]["days"], 5)   # 6 sessions - 1 embargo
            self.assertEqual(len(fold["excluded"]), 4)
        self.assertEqual(len(result["pooled"]), 3)

    def test_oracle_beats_first_on_net_r(self):
        result = run(self.events, 1, 1, (3,), 50, 0, ["first", "oracle"], verbose=False)
        for fold in result["folds"]:
            self.assertGreaterEqual(fold["scores"]["oracle@3"]["net_r"]["mean"] + 1e-12,
                                    fold["scores"]["first@3"]["net_r"]["mean"])

    def test_run_is_reproducible(self):
        a = run(self.events, 1, 1, (3,), 100, 7, ["random"], verbose=False)
        b = run(self.events, 1, 1, (3,), 100, 7, ["random"], verbose=False)
        self.assertEqual(a["pooled"], b["pooled"])

    def test_config_is_logged(self):
        result = run(self.events, 2, 1, (3, 5), 10, 99, ["first"], verbose=False)
        self.assertEqual(result["config"]["purge"], 2)
        self.assertEqual(result["config"]["embargo"], 1)
        self.assertEqual(result["config"]["seed"], 99)


if __name__ == "__main__":
    unittest.main()
