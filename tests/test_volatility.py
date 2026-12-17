"""Tests for the standalone Historical Volatility Analytics layer.

Synthetic data only; no network and no real cache mutation.
"""
import math
from datetime import date, time, timedelta
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from volatility import config as CFG
from volatility import data_quality as DQ
from volatility import metrics as MT
from volatility import profile as PF
from volatility import ranking as RK
from volatility import store as ST

IST = ZoneInfo("Asia/Kolkata")


def _bday_index(n, start="2024-01-01"):
    return pd.DatetimeIndex(pd.bdate_range(start, periods=n))


def _ohlc_from_close(close, start="2024-01-01", spread=0.01, volume=1000.0):
    idx = _bday_index(len(close), start)
    c = pd.Series(close, index=idx, dtype=float)
    o = c.shift(1).fillna(c.iloc[0])
    h = c * (1 + spread)
    l = c * (1 - spread)
    lo = pd.concat([o, h, l, c], axis=1).min(axis=1)
    hi = pd.concat([o, h, l, c], axis=1).max(axis=1)
    return pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c, "volume": volume}, index=idx)


class TestConfig(unittest.TestCase):
    def test_config_hash_is_stable_and_sensitive(self):
        a = CFG.VolConfig()
        b = CFG.VolConfig()
        self.assertEqual(a.config_hash(), b.config_hash())
        c = CFG.VolConfig(percentile_window="rolling_252")
        self.assertNotEqual(a.config_hash(), c.config_hash())

    def test_confidence_labels(self):
        self.assertEqual(CFG.confidence_label(0), "none")
        self.assertEqual(CFG.confidence_label(19), "none")
        self.assertEqual(CFG.confidence_label(20), "very_low")
        self.assertEqual(CFG.confidence_label(59), "very_low")
        self.assertEqual(CFG.confidence_label(60), "low")
        self.assertEqual(CFG.confidence_label(119), "low")
        self.assertEqual(CFG.confidence_label(120), "medium")
        self.assertEqual(CFG.confidence_label(249), "medium")
        self.assertEqual(CFG.confidence_label(250), "high")


class TestPercentiles(unittest.TestCase):
    def test_strictly_prior_midrank(self):
        # values: 10, 20, 10, 30, nan, 20
        s = pd.Series([10.0, 20.0, 10.0, 30.0, np.nan, 20.0])
        p, m = PF.prior_percentiles(s)
        self.assertTrue(np.isnan(p[0]))
        self.assertEqual(m[0], 0)
        self.assertAlmostEqual(p[1], 1.0)              # prior [10]
        self.assertEqual(m[1], 1)
        self.assertAlmostEqual(p[2], 0.25)             # prior [10,20]: <10=0, =10=1 -> .5/2
        self.assertEqual(m[2], 2)
        self.assertAlmostEqual(p[3], 1.0)              # prior [10,10,20]
        self.assertEqual(m[3], 3)
        self.assertTrue(np.isnan(p[4]))
        self.assertAlmostEqual(p[5], 0.625)            # prior [10,10,20,30]: lt=2, eq=1 -> 2.5/4
        self.assertEqual(m[5], 4)

    def test_current_observation_is_excluded(self):
        s = pd.Series([1.0, 2.0, 3.0])
        p, m = PF.prior_percentiles(s)
        self.assertEqual(m.tolist(), [0, 1, 2])
        self.assertAlmostEqual(p[2], 1.0)  # 3 compared to [1,2], not itself

    def test_rolling_window_limited(self):
        s = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
        p, m = PF.prior_percentiles(s, window="rolling_252", rolling_n=2)
        self.assertEqual(m.tolist(), [0, 1, 2, 2, 2])
        # at index 4 (5), prior window is [3,4] -> percentile 1.0
        self.assertAlmostEqual(p[4], 1.0)
        # at index 3 (4), prior window is [2,3] -> percentile 1.0
        self.assertAlmostEqual(p[3], 1.0)

    def test_no_future_dependence(self):
        base = pd.Series(np.linspace(1, 10, 10))
        perturbed = base.copy()
        perturbed.iloc[7:] = perturbed.iloc[7:] * 100
        p1, m1 = PF.prior_percentiles(base)
        p2, m2 = PF.prior_percentiles(perturbed)
        np.testing.assert_allclose(p1[:6], p2[:6], equal_nan=True)
        self.assertEqual(m1[:6].tolist(), m2[:6].tolist())

    def test_bounds_and_ties(self):
        s = pd.Series([1.0] * 20)
        p, m = PF.prior_percentiles(s)
        self.assertTrue(all((v >= 0.0 and v <= 1.0) for v in p[1:]))
        self.assertTrue(all(abs(v - 0.5) < 1e-12 for v in p[1:]))


class TestMetrics(unittest.TestCase):
    def test_rv_formula_and_full_window(self):
        n = 30
        r = np.full(n, 0.01)
        close = 100 * np.exp(np.cumsum(r))
        df = _ohlc_from_close(close)
        rv = MT.rolling_rv(df["close"], 20)
        self.assertTrue(rv.iloc[:20].isna().all())
        self.assertAlmostEqual(rv.iloc[20], math.sqrt((0.01 ** 2) * 252) * 100, places=6)

    def test_adr_and_atr_positive(self):
        close = 100 * np.exp(np.cumsum(np.full(30, 0.005)))
        df = _ohlc_from_close(close, spread=0.01)
        adr = MT.adr_pct(df, 20)
        atr = MT.atr_pct(df, 20)
        self.assertTrue(adr.iloc[:19].isna().all())
        self.assertGreater(adr.iloc[19], 0)
        # 20 true ranges: row 0 uses high-low, so first ATR20 is at row 19
        self.assertTrue(atr.iloc[:19].isna().all())
        self.assertGreater(atr.iloc[19], 0)

    def test_compute_daily_has_required_columns(self):
        close = 100 * np.exp(np.cumsum(np.random.default_rng(0).normal(0, 0.01, 300)))
        df = _ohlc_from_close(close)
        cfg = CFG.VolConfig()
        out = MT.compute_daily(df, cfg)
        for col in ("rv20", "rv60", "rv252", "atr20_pct", "adr20_pct",
                    "downside_vol60", "upside_vol60", "semivol_ratio60",
                    "range_expansion_5_60", "rv_stability"):
            self.assertIn(col, out.columns)
        self.assertTrue(out["rv252"].iloc[:252].isna().all())

    def test_suspect_gap_masks_window(self):
        close = np.full(40, 100.0)
        df = _ohlc_from_close(close)
        # create a -50% gap on row 30 (unverified split-like jump)
        df.iloc[30, df.columns.get_loc("open")] = 50.0
        df.iloc[30, df.columns.get_loc("high")] = 51.0
        df.iloc[30, df.columns.get_loc("low")] = 49.0
        df.iloc[30, df.columns.get_loc("close")] = 50.0
        suspect = [df.index[30]]
        out = MT.compute_daily(df, CFG.VolConfig(), suspect_dates=suspect)
        # rv20 at row 30 and next 19 rows must be masked by the suspect window
        self.assertTrue(np.isnan(out["rv20"].iloc[30:50]).all())

    def test_verified_action_removes_suspect_and_adjusts(self):
        close = np.full(40, 100.0)
        df = _ohlc_from_close(close)
        # ex-date row 30: 5:1 split -> new price 20
        ex_date = df.index[30]
        for c in ("open", "high", "low", "close"):
            df.iloc[30:, df.columns.get_loc(c)] = df.iloc[30:, df.columns.get_loc(c)] / 5.0
        acts = [{"ex_date": ex_date, "factor": 5.0, "type": "split", "source": "test"}]
        suspect = DQ.detect_suspect_gaps(df, acts, 0.20)
        self.assertEqual(suspect, [])
        adj = DQ.apply_actions(df, acts)
        # pre-ex close adjusted to 20 so the return is continuous (0)
        self.assertAlmostEqual(adj["close"].iloc[29], 20.0, places=6)
        self.assertAlmostEqual(adj["close"].iloc[30], 20.0, places=6)

    def test_detect_suspect_gap_negative_only(self):
        close = np.full(10, 100.0)
        df = _ohlc_from_close(close)
        df.iloc[5, df.columns.get_loc("open")] = 40.0  # -60% gap
        suspect = DQ.detect_suspect_gaps(df, [], 0.20)
        self.assertEqual(len(suspect), 1)
        self.assertEqual(suspect[0], df.index[5])


class TestCleaning(unittest.TestCase):
    def test_drops_flat_zero_volume_holiday(self):
        idx = pd.DatetimeIndex(["2026-01-14", "2026-01-15", "2026-01-16"])
        raw = pd.DataFrame({
            "open": [100.0, 100.0, 101.0], "high": [102.0, 100.0, 103.0],
            "low": [99.0, 100.0, 100.0], "close": [101.0, 100.0, 102.0],
            "volume": [1000.0, 0.0, 1200.0],
        }, index=idx)
        cal = idx
        with mock.patch.object(DQ, "holidays", return_value={"2026-01-15"}):
            clean, meta = DQ.clean_daily(raw, CFG.VolConfig(), calendar=cal, cutoff=pd.Timestamp("2026-01-16"))
        self.assertEqual(len(clean), 2)
        self.assertNotIn(pd.Timestamp("2026-01-15"), clean.index)

    def test_cutoff_excludes_partial_day(self):
        raw = _ohlc_from_close(np.full(5, 100.0), start="2026-12-14")
        # add 2026-12-17 partial bar
        raw.loc[pd.Timestamp("2026-12-17")] = [100, 101, 99, 100.5, 1.0]
        cal = raw.index
        clean, _ = DQ.clean_daily(raw, CFG.VolConfig(), calendar=cal, cutoff=pd.Timestamp("2026-12-16"))
        self.assertNotIn(pd.Timestamp("2026-12-17"), clean.index)

    def test_weekend_date_excluded(self):
        idx = pd.DatetimeIndex(["2026-12-18", "2026-12-19", "2026-12-21"])
        raw = pd.DataFrame({
            "open": [100.0, 101.0, 102.0], "high": [102.0, 103.0, 104.0],
            "low": [99.0, 100.0, 101.0], "close": [101.0, 102.0, 103.0],
            "volume": [1000.0, 1200.0, 1300.0],
        }, index=idx)
        with mock.patch.object(DQ, "holidays", return_value=set()), \
             mock.patch.object(DQ, "validated_special_sessions", return_value=set()):
            clean, _ = DQ.clean_daily(raw, CFG.VolConfig(), calendar=idx, cutoff=idx[-1])
        self.assertNotIn(pd.Timestamp("2026-12-19"), clean.index)
        self.assertEqual(len(clean), 2)

    def test_validated_special_session_kept(self):
        idx = pd.DatetimeIndex(["2026-12-18", "2026-12-19", "2026-12-21"])
        raw = pd.DataFrame({
            "open": [100.0, 101.0, 102.0], "high": [102.0, 103.0, 104.0],
            "low": [99.0, 100.0, 101.0], "close": [101.0, 102.0, 103.0],
            "volume": [1000.0, 1200.0, 1300.0],
        }, index=idx)
        with mock.patch.object(DQ, "holidays", return_value=set()), \
             mock.patch.object(DQ, "validated_special_sessions", return_value={"2026-12-19"}):
            clean, _ = DQ.clean_daily(raw, CFG.VolConfig(), calendar=idx, cutoff=idx[-1])
        self.assertIn(pd.Timestamp("2026-12-19"), clean.index)
        self.assertEqual(len(clean), 3)

    def test_excludes_stale_flat_zero_volume(self):
        idx = pd.DatetimeIndex(["2026-01-05", "2026-01-06", "2026-01-07"])
        raw = pd.DataFrame({
            "open": [100, 100, 100], "high": [101, 100, 101],
            "low": [99, 100, 99], "close": [100, 100, 100],
            "volume": [1000, 0, 1000],
        }, index=idx)
        with mock.patch.object(DQ, "holidays", return_value=set()):
            clean, _ = DQ.clean_daily(raw, CFG.VolConfig(), calendar=idx, cutoff=idx[-1])
        self.assertNotIn(pd.Timestamp("2026-01-06"), clean.index)


class TestCutoff(unittest.TestCase):
    def test_approved_cutoff_cap_excludes_2026_12_17_after_close(self):
        from datetime import datetime
        cal = pd.DatetimeIndex(["2026-12-15", "2026-12-16", "2026-12-17"])
        now = datetime(2026, 12, 17, 17, 0, tzinfo=IST)
        self.assertEqual(DQ.latest_completed_session(cal, now=now), pd.Timestamp("2026-12-16"))

    def test_before_close_excludes_today(self):
        from datetime import datetime
        cal = pd.DatetimeIndex(["2026-12-15", "2026-12-16", "2026-12-17"])
        now = datetime(2026, 12, 17, 11, 0, tzinfo=IST)
        self.assertEqual(DQ.latest_completed_session(cal, now=now), pd.Timestamp("2026-12-16"))

    def test_intraday_cutoff_never_beyond_cap(self):
        self.assertEqual(str(CFG.DEFAULT.as_of_cap), "2026-12-16")


class TestIntraday(unittest.TestCase):
    def _session_bars(self, day, n=75, start=(9, 15), ret=0.001):
        times = [pd.Timestamp(day, tz=IST) + timedelta(minutes=5 * i) for i in range(n)]
        idx0 = pd.Timestamp(day, tz=IST) + timedelta(hours=start[0], minutes=start[1])
        idx = [idx0 + timedelta(minutes=5 * i) for i in range(n)]
        close = 100 * np.exp(np.cumsum(np.full(n, ret)))
        o = np.r_[100.0, close[:-1]]
        h = np.maximum(o, close) * 1.0005
        l = np.minimum(o, close) * 0.9995
        return pd.DataFrame({"open": o, "high": h, "low": l, "close": close, "volume": 100.0},
                            index=pd.DatetimeIndex(idx))

    def test_short_sessions_excluded_from_rv(self):
        days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]
        frames = [self._session_bars(d, n=75) for d in days[:2]]
        frames.append(self._session_bars(days[2], n=50))  # short special session
        frames += [self._session_bars(d, n=75) for d in days[3:]]
        bars = pd.concat(frames).sort_index()
        cfg = CFG.VolConfig(intraday_window=3)
        daily_close = pd.Series([100, 101, 102, 103, 104],
                                index=pd.DatetimeIndex([pd.Timestamp(d) for d in days]))
        out = MT.compute_intraday(bars, daily_close, cfg)
        self.assertEqual(int(out["iv_valid_session"].sum()), 4)
        # session index still includes the short day but it is marked invalid
        self.assertFalse(bool(out.loc[pd.Timestamp(days[2]), "iv_valid_session"]))

    def test_intraday_rv_positive_after_window(self):
        days = list(pd.bdate_range("2026-12-01", periods=25))
        bars = pd.concat([self._session_bars(d.strftime("%Y-%m-%d")) for d in days]).sort_index()
        cfg = CFG.VolConfig(intraday_window=20)
        out = MT.compute_intraday(bars, None, cfg)
        self.assertTrue(out["iv_rv20"].iloc[:19].isna().all())
        self.assertGreater(out["iv_rv20"].iloc[19], 0)
        self.assertTrue(0 <= out["iv_fh_share20"].iloc[19] <= 1)

    def test_suspect_date_masks_intraday_windows(self):
        days = list(pd.bdate_range("2026-12-01", periods=25))
        bars = pd.concat([self._session_bars(d.strftime("%Y-%m-%d")) for d in days]).sort_index()
        cfg = CFG.VolConfig(intraday_window=5)
        out = MT.compute_intraday(bars, None, cfg, suspect_dates=[days[10]])
        self.assertTrue(np.isnan(out.loc[pd.Timestamp(days[10]), "iv_rv5"]))
        self.assertTrue(out.iloc[11:15]["iv_rv5"].isna().all())
        self.assertTrue(np.isfinite(out.iloc[15]["iv_rv5"]))
        # Session counts remain the real valid-session counts.
        self.assertEqual(int(out.loc[pd.Timestamp(days[10]), "iv_sessions5"]), 5)


class TestRanking(unittest.TestCase):
    def _rows(self):
        return [
            {"symbol": "A", "close": 100, "value": 90.0, "p": 0.60, "m": 500, "confidence": "high",
             "daily_confidence": "high", "intraday_confidence": "high", "history_sessions": 1200},
            {"symbol": "B", "close": 100, "value": 40.0, "p": 0.99, "m": 500, "confidence": "high",
             "daily_confidence": "high", "intraday_confidence": "high", "history_sessions": 1200},
            {"symbol": "C", "close": 100, "value": 20.0, "p": 0.20, "m": 500, "confidence": "high",
             "daily_confidence": "high", "intraday_confidence": "high", "history_sessions": 1200},
        ]

    def test_absolute_and_relative_order_differ(self):
        rows = self._rows()
        abs_rank = RK.rank_rows(rows, "absolute_rv", lookback=20)
        self.assertEqual([r["symbol"] for r in abs_rank["rows"]], ["A", "B", "C"])
        rel_rows = [dict(r, value=r["p"], m=r["m"]) for r in rows]
        rel_rank = RK.rank_rows(rel_rows, "relative", lookback=20)
        self.assertEqual([r["symbol"] for r in rel_rank["rows"]], ["B", "A", "C"])

    def test_relative_requires_min_m(self):
        rows = self._rows()
        rows[1]["m"] = 50
        rel_rows = [dict(r, value=r["p"]) for r in rows]
        out = RK.rank_rows(rel_rows, "relative", lookback=20, config=CFG.VolConfig())
        self.assertEqual([r["symbol"] for r in out["rows"]], ["A", "C"])
        self.assertEqual(out["excluded"], 1)

    def test_missing_values_are_not_zero(self):
        rows = self._rows()
        rows.append({"symbol": "D", "close": 100, "value": None, "p": None, "m": 0,
                     "confidence": "none", "daily_confidence": "none",
                     "intraday_confidence": "none", "history_sessions": 10})
        out = RK.rank_rows(rows, "absolute_rv", lookback=20)
        self.assertEqual(out["total"], 3)
        self.assertEqual(out["excluded"], 1)
        self.assertNotIn("D", [r["symbol"] for r in out["rows"]])

    def test_min_confidence_filter(self):
        rows = self._rows()
        rows[2]["confidence"] = "low"
        out = RK.rank_rows(rows, "absolute_rv", lookback=20, min_conf="medium")
        self.assertEqual([r["symbol"] for r in out["rows"]], ["A", "B"])
        self.assertEqual(out["excluded"], 1)

    def test_robust_z_handles_constant_and_zero(self):
        z = RK.robust_z([1.0, 1.0, 1.0])
        self.assertTrue((z == 0).all())
        z2 = RK.robust_z([1.0, 2.0, 3.0])
        self.assertTrue(np.isfinite(z2).all())
        # Non-positive levels are not log-transformed silently; they get no z.
        z3 = RK.robust_z([0.0, 1.0, 2.0])
        self.assertTrue(np.isnan(z3.iloc[0]))
        self.assertTrue(np.isfinite(z3.iloc[1:]).all())


class TestStore(unittest.TestCase):
    def test_frame_and_json_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ST, "ROOT", Path(tmp) / "volatility"):
                df = pd.DataFrame({"x": [1.0, 2.0]}, index=pd.bdate_range("2026-01-01", periods=2))
                ST.save_frame("TEST", "daily", df, "abc")
                got = ST.load_frame("TEST", "daily", "abc")
                pd.testing.assert_frame_equal(df, got)
                ST.write_json(ST.config_dir("abc") / "m.json", {"a": 1})
                self.assertEqual(ST.read_json(ST.config_dir("abc") / "m.json"), {"a": 1})
                self.assertEqual(ST.load_frame("MISSING", "daily", "abc"), None)


class TestIsolation(unittest.TestCase):
    def test_no_imports_from_ranking_engines(self):
        import re
        pkg = Path(__file__).resolve().parent.parent / "volatility"
        forbidden = {"sm", "sx", "leaders", "vishal", "smart"}
        pat = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)")
        for p in pkg.glob("*.py"):
            for line in p.read_text(encoding="utf-8").splitlines():
                m = pat.match(line)
                if m:
                    self.assertNotIn(m.group(1), forbidden,
                                     f"{p.name} imports forbidden module {m.group(1)!r}")

    def test_service_does_not_touch_shared_ranking_state(self):
        p = Path(__file__).resolve().parent.parent / "volatility" / "service.py"
        text = p.read_text(encoding="utf-8")
        for token in ("/api/sm", "/api/vishal", "/api/leaders", "data/vishal", "data/bars/1d"):
            self.assertNotIn(token, text)


if __name__ == "__main__":
    unittest.main()
