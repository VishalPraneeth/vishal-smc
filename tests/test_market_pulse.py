"""Offline tests for the standalone Market Pulse module.

No test makes an external network request.  Services use temporary caches and
either the bundled demo/observed fixtures, in-memory payloads, or synthetic
local bar pickles written to a temporary directory.
"""
import copy
import json
import os
import tempfile
import threading
import time
import unittest
import unittest.mock as mock
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from market_pulse import bar_sync as BS
from market_pulse import config as CFG
from market_pulse import data_source as DS
from market_pulse import local_engine as LE
from market_pulse import normalizer as NORM
from market_pulse import scanners as SC
from market_pulse import validation as V
from market_pulse import service as SVC
from market_pulse.service import PulseService

IST = ZoneInfo("Asia/Kolkata")
FIXED_NOW = datetime(2026, 12, 17, 15, 22, 0, tzinfo=IST)
FNO_STUB = {
    "GLENMARK", "ANANDRATHI", "ATHERENERG", "SIEMENS", "TCS", "RELIANCE",
    "HDFCBANK", "INFY", "ICICIBANK", "SBIN", "BHARTIARTL", "TATASTEEL",
    "IDEA", "YESBANK", "NTPC", "BEL", "HAL", "ETERNAL", "MAZDOCK",
    "PERSISTENT", "DIXON",
}


class Clock:
    def __init__(self, when=FIXED_NOW):
        self.when = when

    def __call__(self):
        return self.when

    def advance(self, seconds):
        self.when = self.when + timedelta(seconds=seconds)


def fixture_raw():
    return json.loads(CFG.FIXTURE_PATH.read_text(encoding="utf-8"))


def observed_raw():
    return json.loads(CFG.OBSERVED_FIXTURE_PATH.read_text(encoding="utf-8"))


def payload_categories(raw=None):
    if raw is None:
        raw = fixture_raw()
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def make_service(tmpdir, raw=None, *, clock=None, mode="fixture", fno=None,
                 retrieve_fn=None, stale_after=None, poll_interval=None):
    calls = {"n": 0}
    payload = copy.deepcopy(raw if raw is not None else fixture_raw())

    def retrieve():
        calls["n"] += 1
        if retrieve_fn is not None:
            return retrieve_fn()
        return copy.deepcopy(payload)

    svc = PulseService(
        cache_path=Path(tmpdir) / "cache.json",
        mode=mode,
        clock=clock or Clock(),
        fno_provider=lambda: sorted(FNO_STUB if fno is None else fno),
        retrieve_fn=retrieve,
        stale_after=stale_after,
        poll_interval=poll_interval,
    )
    return svc, calls, payload


def bars_frame(rows):
    """Build an OHLCV frame with a naive IST-like DatetimeIndex."""
    idx = pd.DatetimeIndex([r[0] for r in rows])
    return pd.DataFrame(
        [r[1:] for r in rows],
        index=idx,
        columns=["open", "high", "low", "close", "volume"],
        dtype=float,
    )


def daily_frame(rows):
    idx = pd.DatetimeIndex([r[0] for r in rows])
    return pd.DataFrame(
        [r[1:] for r in rows],
        index=idx,
        columns=["open", "high", "low", "close", "volume"],
        dtype=float,
    )


def write_local_bars(root, symbol, intraday, daily):
    root = Path(root)
    for sub, frame in (("5m", intraday), ("1d", daily)):
        folder = root / "bars" / sub
        folder.mkdir(parents=True, exist_ok=True)
        if frame is not None:
            frame.to_pickle(folder / f"{symbol}.pkl")


def synthetic_local_dataset(root):
    """Two usable symbols plus missing/session-invalid warning cases."""
    alpha_intraday = bars_frame([
        ("2026-12-17 09:15", 1.0, 2.0, 0.5, 1.5, 0),        # zero-volume anomaly, excluded
        ("2026-12-17 09:20", 104, 106, 103, 105, 1000),
        ("2026-12-17 09:25", 105, 107, 104, 106, 2000),
        ("2026-12-17 09:30", 106, 108, 105, 107, 1500),
        ("2026-12-17 09:35", 107, 110, 106, 109, 2500),    # first BULL break
        ("2026-12-17 09:40", 109, 109, 100, 101, 3000),    # first BEAR break
        ("2026-12-17 09:45", 101, 102, 99, 100, 1000),
    ])
    alpha_daily = daily_frame([
        ("2026-12-14", 99, 101, 98, 100, 10000),
        ("2026-12-15", 100, 102, 99, 101, 10000),
        ("2026-12-16", 102, 104, 101, 103, 10000),
    ])
    beta_intraday = bars_frame([
        ("2026-12-17 09:20", 200, 202, 199, 201, 500),
        ("2026-12-17 09:25", 201, 203, 200, 202, 500),
        ("2026-12-17 09:30", 202, 205, 201, 204, 500),
        ("2026-12-17 09:35", 204, 206, 203, 205, 500),
    ])
    beta_daily = daily_frame([
        ("2026-12-14", 198, 200, 197, 199, 5000),
        ("2026-12-15", 199, 201, 198, 200, 5000),
        ("2026-12-16", 201, 203, 200, 202, 5000),
    ])
    write_local_bars(root, "ALPHA", alpha_intraday, alpha_daily)
    write_local_bars(root, "BETA", beta_intraday, beta_daily)
    # GAMMA has a session but no daily history file -> warning, skipped.
    write_local_bars(root, "GAMMA", beta_intraday, None)
    # DELTA has only a zero-volume bar -> no valid session bars, skipped.
    write_local_bars(root, "DELTA", bars_frame([
        ("2026-12-17 09:15", 1.0, 2.0, 0.5, 1.5, 0),
    ]), beta_daily)
    # NIFTY must never enter the stock universe.
    write_local_bars(root, "NIFTY", beta_intraday, beta_daily)
    return root


class ParsingAndNormalizationTest(unittest.TestCase):
    def _norm(self, raw, mode="fixture", retrieved_at="2026-12-17T15:22:00+05:30"):
        return NORM.normalize_response(raw, mode=mode, retrieved_at=retrieved_at)

    def test_fixture_parses_all_seven_categories_with_exact_counts(self):
        raw = fixture_raw()
        snap = self._norm(raw)
        expected = {c: len(raw[c]) for c in CFG.CATEGORIES}
        self.assertEqual(list(snap["categories"].keys()), list(CFG.CATEGORIES))
        self.assertEqual({c: len(snap["categories"][c]) for c in CFG.CATEGORIES}, expected)
        self.assertEqual(expected, {
            "breakout_beacon": 8, "intraday_boost": 7, "top_level_stocks": 6,
            "low_level_stocks": 6, "top_gainers": 8, "top_losers": 7,
            "high_powered_stocks": 6,
        })
        self.assertEqual(snap["data_mode"], "fixture")
        self.assertTrue(snap["demo"])
        self.assertEqual(snap["source_timestamp"], "2026-12-17T15:20:00+05:30")
        self.assertNotEqual(snap["source_timestamp"], snap["retrieved_at"])
        self.assertEqual(snap["warnings"], [])

    def test_wrapper_variants_parse_identically(self):
        cats = payload_categories()
        variants = [
            cats,
            {"status": "SUCCESS", "payload": {"data": cats}},
            {"data": cats},
        ]
        counts = []
        for raw in variants:
            snap = self._norm(raw)
            counts.append({c: len(snap["categories"][c]) for c in CFG.CATEGORIES})
        self.assertEqual(counts[0], counts[1])
        self.assertEqual(counts[0], counts[2])
        self.assertEqual(self._norm(variants[1])["source"]["mode"], "fixture")

    def test_wrapped_source_timestamp_extracted(self):
        cats = payload_categories()
        raw = {"payload": {"data": cats}, "timestamp": "2026-12-17T09:45:00+05:30"}
        snap = self._norm(raw, mode="reference")
        self.assertEqual(snap["source_timestamp"], "2026-12-17T09:45:00+05:30")
        self.assertFalse(snap["demo"])
        self.assertTrue(snap["source"]["is_live"])

    def test_missing_category_and_non_list_are_safe_partial(self):
        raw = {"top_gainers": [{"Symbol": "TCS", "param_2": 1.25}]}
        snap = self._norm(raw)
        self.assertEqual(len(snap["categories"]["top_gainers"]), 1)
        for cat in CFG.CATEGORIES:
            if cat != "top_gainers":
                self.assertEqual(snap["categories"][cat], [])
                self.assertEqual(snap["raw"][cat], [])
        codes = {w["code"] for w in snap["warnings"]}
        self.assertIn("missing_category", codes)
        # non-list category becomes empty + warning, valid category preserved
        raw2 = {"top_gainers": [{"Symbol": "TCS", "param_2": 1.25}], "top_losers": "oops"}
        snap2 = self._norm(raw2)
        self.assertEqual(len(snap2["categories"]["top_gainers"]), 1)
        self.assertEqual(snap2["categories"]["top_losers"], [])
        self.assertIn("category_not_list", {w["code"] for w in snap2["warnings"]})

    def test_empty_arrays_are_valid_zero_counts(self):
        raw = {c: [] for c in CFG.CATEGORIES}
        snap = self._norm(raw)
        self.assertTrue(all(snap["categories"][c] == [] for c in CFG.CATEGORIES))
        self.assertEqual(snap["warnings"], [])

    def test_missing_root_or_unknown_schema_rejected(self):
        for bad in ([], "nope", {}, {"unrelated": []}):
            with self.subTest(bad=bad):
                with self.assertRaises(V.ResponseValidationError):
                    self._norm(bad)

    def test_invalid_and_null_numeric_fields_become_none_not_zero(self):
        raw = {
            "breakout_beacon": [
                {"Symbol": "GLENMARK", "param_0": None, "param_1": "abc", "param_2": "BULL", "param_3": "10:45"},
                {"Symbol": "TCS", "param_0": float("nan"), "param_1": True, "param_2": "SIDEWAYS", "param_3": ""},
            ]
        }
        snap = self._norm(raw)
        rows = snap["categories"]["breakout_beacon"]
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0]["change_pct"])
        self.assertIsNone(rows[0]["sgn_pct"])
        self.assertEqual(rows[0]["direction"], "BULL")
        self.assertEqual(rows[0]["event_time"], "10:45")
        self.assertIsNone(rows[1]["change_pct"])
        self.assertIsNone(rows[1]["sgn_pct"])
        self.assertIsNone(rows[1]["direction"])
        self.assertIsNone(rows[1]["event_time"])
        codes = {w["code"] for w in snap["warnings"]}
        self.assertIn("invalid_numeric", codes)
        self.assertIn("invalid_enum", codes)
        self.assertNotIn("param_", json.dumps(snap["warnings"]))
        # Raw values are preserved internally for debugging.
        self.assertEqual(snap["raw"]["breakout_beacon"][0]["param_0"], None)
        self.assertEqual(snap["raw"]["breakout_beacon"][1]["param_1"], True)

    def test_numeric_strings_and_missing_fields(self):
        raw = {"top_gainers": [{"Symbol": "TCS", "param_2": "1.25"}, {"Symbol": "INFY"}]}
        snap = self._norm(raw)
        rows = snap["categories"]["top_gainers"]
        self.assertEqual(rows[0]["change_pct"], 1.25)
        self.assertIsNone(rows[1]["change_pct"])

    def test_duplicate_symbols_flagged_and_not_zeroed(self):
        raw = {
            "top_gainers": [
                {"Symbol": "TCS", "param_2": 1.0},
                {"Symbol": " tcs ", "param_2": 2.0},
            ]
        }
        snap = self._norm(raw)
        self.assertEqual(len(snap["categories"]["top_gainers"]), 2)
        dups = [w for w in snap["warnings"] if w["code"] == "duplicate_symbol"]
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0]["category"], "top_gainers")
        self.assertEqual(dups[0]["symbol"], "TCS")

    def test_symbol_normalization(self):
        raw = {
            "top_gainers": [
                {"Symbol": " nse:glenmark.ns ", "param_2": 5.69},
                {"Symbol": "  reliance  ", "param_2": 0.85},
                {"Symbol": "   ", "param_2": 1.0},
                {"param_2": 1.0},
                "not-a-record",
            ]
        }
        snap = self._norm(raw)
        syms = [r["symbol"] for r in snap["categories"]["top_gainers"]]
        self.assertEqual(syms, ["GLENMARK", "RELIANCE"])
        codes = {w["code"] for w in snap["warnings"]}
        self.assertIn("invalid_symbol", codes)
        self.assertIn("invalid_record", codes)

    def test_verified_mapping_and_source_score_fields_exposed(self):
        snap = self._norm(fixture_raw())
        # Breakout exposes all source table columns.
        bb = snap["categories"]["breakout_beacon"][0]
        self.assertEqual(set(bb.keys()), {"symbol", "direction", "change_pct", "sgn_pct", "event_time"})
        # Generic scanners expose Symbol + verified Change % + their source score column.
        score_keys = {
            "intraday_boost": "rfac",
            "top_level_stocks": "diff",
            "low_level_stocks": "diff",
            "top_gainers": "rfac",
            "top_losers": "rfac",
            "high_powered_stocks": "turnover_cr",
        }
        for cat, score_key in score_keys.items():
            rec = snap["categories"][cat][0]
            self.assertEqual(set(rec.keys()), {"symbol", "change_pct", score_key})
            for forbidden in ("ltp", "prev_close", "turnover", "param_0", "param_1", "param_2", "param_3"):
                self.assertNotIn(forbidden, rec)
        # Raw records remain available internally for debugging.
        self.assertIn("param_3", snap["raw"]["high_powered_stocks"][0])

    def test_field_mapping_configuration_centralized(self):
        self.assertEqual(tuple(CFG.FIELD_MAPPINGS.keys()), CFG.CATEGORIES)
        self.assertEqual(CFG.FIELD_MAPPINGS["breakout_beacon"]["change_pct"]["source_field"], "param_0")
        self.assertEqual(CFG.FIELD_MAPPINGS["breakout_beacon"]["direction"]["source_field"], "param_2")
        self.assertEqual(CFG.FIELD_MAPPINGS["intraday_boost"]["rfac"]["source_field"], "param_3")
        self.assertEqual(CFG.FIELD_MAPPINGS["top_level_stocks"]["diff"]["source_field"], "param_3")
        self.assertEqual(CFG.FIELD_MAPPINGS["high_powered_stocks"]["turnover_cr"]["source_field"], "param_3")
        for cat in CFG.CATEGORIES:
            for key, spec in CFG.FIELD_MAPPINGS[cat].items():
                self.assertTrue(spec["verified"], f"{cat}.{key}")
        fields = {c["id"]: [f["key"] for f in c["fields"]] for c in CFG.meta_categories()}
        self.assertEqual(fields, {
            "breakout_beacon": ["direction", "symbol", "change_pct", "sgn_pct", "event_time"],
            "intraday_boost": ["symbol", "change_pct", "rfac"],
            "top_level_stocks": ["symbol", "change_pct", "diff"],
            "low_level_stocks": ["symbol", "change_pct", "diff"],
            "top_gainers": ["symbol", "change_pct", "rfac"],
            "top_losers": ["symbol", "change_pct", "rfac"],
            "high_powered_stocks": ["symbol", "change_pct", "turnover_cr"],
        })
        labels = {c["id"]: [f["label"] for f in c["fields"]] for c in CFG.meta_categories()}
        self.assertEqual(labels["breakout_beacon"], ["SGN", "Symbol", "%", "SGN %", "Time"])
        self.assertEqual(labels["intraday_boost"], ["Symbol", "%", "R.Fac"])
        self.assertEqual(labels["top_level_stocks"], ["Symbol", "%", "Diff"])
        self.assertEqual(labels["low_level_stocks"], ["Symbol", "%", "Diff"])
        self.assertEqual(labels["top_gainers"], ["Symbol", "%", "R.Fac"])
        self.assertEqual(labels["top_losers"], ["Symbol", "%", "R.Fac"])
        self.assertEqual(labels["high_powered_stocks"], ["Symbol", "%", "T.O."])


class ServiceAndScannerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.svc, self.calls, self.raw = make_service(self.tmp.name, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_meta_overview_category_and_all_categories(self):
        meta = self.svc.meta()
        self.assertEqual(meta["module"], "market_pulse")
        self.assertEqual(meta["data_mode"], "fixture")
        self.assertTrue(meta["demo"])
        self.assertIn("DEMO FIXTURE", meta["source"]["label"])
        self.assertEqual([c["id"] for c in meta["categories"]], list(CFG.CATEGORIES))
        self.assertEqual(meta["source_timestamp"], "2026-12-17T15:20:00+05:30")
        self.assertEqual(meta["retrieved_at"], "2026-12-17T15:22:00+05:30")
        self.assertFalse(meta["stale"])
        self.assertEqual(meta["cache_age_seconds"], 0.0)
        self.assertTrue(meta["cache_present"])
        self.assertEqual(set(meta["verified_fields"]), set(CFG.CATEGORIES))
        self.assertTrue(meta["hidden_fields"])
        self.assertNotIn("param_", json.dumps(meta))

        ov = self.svc.overview()
        self.assertEqual(ov["scope"], "all")
        self.assertEqual([c["id"] for c in ov["categories"]], list(CFG.CATEGORIES))
        for cat in CFG.CATEGORIES:
            self.assertEqual(ov["counts"][cat]["constituent_count"], len(self.raw[cat]))
            cat_view = self.svc.category(cat, {"limit": "2000"})
            self.assertEqual(cat_view["category"], cat)
            self.assertEqual(cat_view["constituent_count"], len(self.raw[cat]))
            self.assertEqual(cat_view["filtered_count"], len(self.raw[cat]))
            self.assertEqual(cat_view["scope_count"], len(self.raw[cat]))
            self.assertEqual(cat_view["source_record_count"], len(self.raw[cat]))
            self.assertEqual(cat_view["fields"], CFG.field_definitions(cat))
            self.assertEqual(len(cat_view["pagination"]) >= 4, True)
        all_api = json.dumps([meta, ov] + [self.svc.category(c) for c in CFG.CATEGORIES])
        self.assertNotIn("param_", all_api)

    def test_breakout_verified_values_and_default_sort(self):
        view = self.svc.category("breakout_beacon")
        self.assertEqual(view["sort"], {"key": "sgn_pct", "direction": "desc"})
        first = view["records"][0]
        self.assertEqual(first["symbol"], "GLENMARK")
        self.assertEqual(first["change_pct"], 5.69)
        self.assertEqual(first["sgn_pct"], 4.32)
        self.assertEqual(first["direction"], "BULL")
        self.assertEqual(first["event_time"], "10:45")
        # Nulls/invalid enum are never displayed as zero and sort last.
        custom = {"breakout_beacon": [
            {"Symbol": "AAA", "param_0": 1.0, "param_1": None, "param_2": "BULL", "param_3": "09:15"},
            {"Symbol": "BBB", "param_0": 2.0, "param_1": 2.5, "param_2": "BEAR", "param_3": "09:20"},
        ]}
        with tempfile.TemporaryDirectory() as d:
            svc, _, _ = make_service(d, custom, clock=self.clock)
            v = svc.category("breakout_beacon", {"sort": "sgn_pct", "dir": "desc"})
            self.assertEqual([r["symbol"] for r in v["records"]], ["BBB", "AAA"])
            self.assertIsNone(v["records"][1]["sgn_pct"])

    def test_search_is_case_insensitive_and_does_not_change_counts(self):
        before = self.svc.category("top_gainers")
        self.assertEqual(before["constituent_count"], 8)
        searched = self.svc.category("top_gainers", {"q": "gLeN"})
        self.assertEqual([r["symbol"] for r in searched["records"]], ["GLENMARK"])
        self.assertEqual(searched["constituent_count"], 8)
        self.assertEqual(searched["filtered_count"], 1)
        self.assertEqual(searched["scope_count"], 8)
        self.assertEqual(searched["search"], "GLEN")
        none = self.svc.category("top_gainers", {"q": "ZZZZ"})
        self.assertEqual(none["constituent_count"], 8)
        self.assertEqual(none["filtered_count"], 0)
        self.assertEqual(none["records"], [])
        # Empty search restores all rows and count remains original.
        restored = self.svc.category("top_gainers", {"q": ""})
        self.assertEqual(restored["filtered_count"], 8)
        self.assertEqual(restored["constituent_count"], 8)
        # Normalized symbol search works for lower-case/spaced input.
        norm_search = self.svc.category("top_gainers", {"q": " nse:tcs.ns "})
        self.assertEqual(norm_search["constituent_count"], 8)
        self.assertEqual(norm_search["filtered_count"], 0 if "TCS" not in [r["symbol"] for r in before["records"]] else 1)

    def test_sorting_on_verified_fields_only_and_counts_unchanged(self):
        gainers = self.svc.category("top_gainers", {"sort": "change_pct", "dir": "asc"})
        vals = [r["change_pct"] for r in gainers["records"]]
        self.assertEqual(vals, sorted(vals))
        self.assertEqual(gainers["constituent_count"], 8)
        self.assertEqual(gainers["filtered_count"], 8)
        self.assertEqual(gainers["sort"], {"key": "change_pct", "direction": "asc"})
        losers = self.svc.category("top_losers")
        self.assertEqual(losers["sort"], {"key": "change_pct", "direction": "asc"})
        self.assertEqual(losers["records"][0]["symbol"], "IDEA")
        self.assertEqual(losers["records"][0]["change_pct"], -4.95)
        breakout = self.svc.category("breakout_beacon", {"sort": "symbol", "dir": "asc"})
        self.assertEqual([r["symbol"] for r in breakout["records"]], sorted([r["symbol"] for r in breakout["records"]]))
        self.assertEqual(breakout["constituent_count"], 8)
        for bad_key in ("param_2", "ltp", "turnover", "sgn_pct"):
            with self.subTest(key=bad_key):
                with self.assertRaises(SC.InvalidQuery):
                    self.svc.category("top_gainers", {"sort": bad_key})
        # Newly exposed source score keys are sortable.
        by_rfac = self.svc.category("top_gainers", {"sort": "rfac", "dir": "desc"})
        self.assertEqual([r["rfac"] for r in by_rfac["records"]],
                         sorted([r["rfac"] for r in by_rfac["records"]], reverse=True))
        with self.assertRaises(SC.InvalidQuery):
            self.svc.category("top_gainers", {"sort": "change_pct", "dir": "sideways"})
        with self.assertRaises(SC.InvalidQuery):
            self.svc.category("top_gainers", {"limit": "abc"})
        with self.assertRaises(SC.UnknownCategory):
            self.svc.category("not_a_scanner")

    def test_pagination_keeps_constituent_count_and_filtered_count(self):
        p1 = self.svc.category("top_gainers", {"sort": "change_pct", "dir": "desc", "limit": "3", "offset": "0"})
        p2 = self.svc.category("top_gainers", {"sort": "change_pct", "dir": "desc", "limit": "3", "offset": "3"})
        self.assertEqual(len(p1["records"]), 3)
        self.assertEqual(len(p2["records"]), 3)
        self.assertFalse(set(r["symbol"] for r in p1["records"]) & set(r["symbol"] for r in p2["records"]))
        self.assertEqual(p1["constituent_count"], 8)
        self.assertEqual(p2["constituent_count"], 8)
        self.assertEqual(p1["filtered_count"], 8)
        self.assertEqual(p1["pagination"]["filtered_total"], 8)
        self.assertEqual(p1["pagination"]["returned"], 3)

    def test_fno_scope_filtering_and_immutability(self):
        all_ov = self.svc.overview({"scope": "all"})
        fno_ov = self.svc.overview({"scope": "fno"})
        self.assertEqual(all_ov["scope"], "all")
        self.assertEqual(fno_ov["scope"], "fno")
        self.assertEqual(fno_ov["scope_label"], "F&O stocks only")
        self.assertEqual(fno_ov["universe"]["fno_universe_count"], len(FNO_STUB))
        self.assertEqual(fno_ov["universe"]["source_symbols"], all_ov["universe"]["source_symbols"])
        self.assertLessEqual(fno_ov["universe"]["scoped_symbols"], all_ov["universe"]["source_symbols"])
        for cat in CFG.CATEGORIES:
            total = all_ov["counts"][cat]["constituent_count"]
            expected_scope = sum(1 for r in self.svc._memory["categories"][cat] if r["symbol"] in FNO_STUB)
            self.assertEqual(fno_ov["counts"][cat]["constituent_count"], total)
            self.assertEqual(fno_ov["counts"][cat]["scope_count"], expected_scope)
            self.assertLessEqual(fno_ov["counts"][cat]["scope_count"], total)
        # Non-F&O OLAELEC is removed from Top Gainers, original count preserved.
        v = self.svc.category("top_gainers", {"scope": "fno", "limit": "2000"})
        syms = [r["symbol"] for r in v["records"]]
        self.assertNotIn("OLAELEC", syms)
        self.assertNotIn("TATAMOTORS", syms)
        self.assertEqual(v["constituent_count"], 8)
        self.assertEqual(v["scope_count"], 6)
        self.assertEqual(v["filtered_count"], 6)
        # Cache/snapshot was not mutated.
        self.assertEqual(len(self.svc._memory["categories"]["top_gainers"]), 8)
        self.assertEqual(len(self.svc._memory["raw"]["top_gainers"]), 8)
        self.assertIn("OLAELEC", [r["symbol"] for r in self.svc._memory["categories"]["top_gainers"]])
        # Search inside F&O scope keeps original total.
        v2 = self.svc.category("top_gainers", {"scope": "fno", "q": "glen"})
        self.assertEqual(v2["constituent_count"], 8)
        self.assertEqual(v2["scope_count"], 6)
        self.assertEqual(v2["filtered_count"], 1)
        with self.assertRaises(SC.InvalidQuery):
            self.svc.category("top_gainers", {"scope": "midcap"})

    def test_normalized_symbol_matches_fno_scope(self):
        raw = {"top_gainers": [{"Symbol": " nse:glenmark.ns ", "param_2": 5.0}], "top_losers": []}
        with tempfile.TemporaryDirectory() as d:
            svc, _, _ = make_service(d, raw, clock=self.clock)
            v = svc.category("top_gainers", {"scope": "fno"})
            self.assertEqual([r["symbol"] for r in v["records"]], ["GLENMARK"])
            self.assertEqual(v["scope_count"], 1)
            self.assertEqual(v["constituent_count"], 1)

    def test_overlap_computed_from_normalized_data_without_score(self):
        ov = self.svc.overview({"scope": "all"})
        rows = ov["overlap"]
        syms = [r["symbol"] for r in rows]
        self.assertEqual(syms, sorted(syms))
        by_sym = {r["symbol"]: r for r in rows}
        self.assertEqual(by_sym["GLENMARK"]["categories"],
                         ["breakout_beacon", "intraday_boost", "top_gainers"])
        self.assertEqual(by_sym["GLENMARK"]["appearance_count"], 3)
        self.assertEqual(by_sym["GLENMARK"]["category_labels"],
                         ["Breakout Beacon", "Intraday Boost", "Top Gainers"])
        self.assertEqual(by_sym["SBIN"]["categories"], ["top_losers", "high_powered_stocks"])
        self.assertEqual(by_sym["SBIN"]["appearance_count"], 2)
        self.assertNotIn("ANANDRATHI", by_sym)  # only appears in Breakout Beacon
        for r in rows:
            self.assertEqual(set(r.keys()), {"symbol", "categories", "category_labels", "appearance_count"})
            self.assertNotIn("rank", r)
            self.assertNotIn("score", r)
            self.assertGreaterEqual(r["appearance_count"], 2)
        # Duplicate rows inside one category do not inflate appearance count.
        raw = {"top_gainers": [{"Symbol": "TCS", "param_2": 1.0}, {"Symbol": "tcs", "param_2": 2.0}],
               "top_losers": []}
        with tempfile.TemporaryDirectory() as d:
            svc, _, _ = make_service(d, raw, clock=self.clock)
            self.assertEqual(svc.overview()["overlap"], [])

    def test_overlap_respects_active_scope(self):
        all_rows = {r["symbol"]: r for r in self.svc.overview({"scope": "all"})["overlap"]}
        fno_rows = {r["symbol"]: r for r in self.svc.overview({"scope": "fno"})["overlap"]}
        self.assertIn("OLAELEC", all_rows)
        self.assertNotIn("OLAELEC", fno_rows)  # non-F&O OLAELEC removed
        self.assertIn("GLENMARK", fno_rows)
        self.assertEqual(fno_rows["GLENMARK"]["categories"],
                         ["breakout_beacon", "intraday_boost", "top_gainers"])

    def test_cache_persists_and_avoids_source_request(self):
        meta1 = self.svc.meta()
        self.assertEqual(self.calls["n"], 1)
        self.assertEqual(meta1["retrieved_at"], "2026-12-17T15:22:00+05:30")
        self.assertEqual(meta1["source_timestamp"], "2026-12-17T15:20:00+05:30")
        cache_file = Path(self.tmp.name) / "cache.json"
        self.assertTrue(cache_file.exists())
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        self.assertIn("raw", cached)
        self.assertEqual(cached["retrieved_at"], "2026-12-17T15:22:00+05:30")

        calls2 = {"n": 0}

        def bad_retrieve():
            calls2["n"] += 1
            raise AssertionError("source must not be contacted while cache is fresh")

        later = Clock(FIXED_NOW + timedelta(seconds=30))
        svc2 = PulseService(
            cache_path=cache_file, mode="fixture", clock=later,
            fno_provider=lambda: sorted(FNO_STUB), retrieve_fn=bad_retrieve,
        )
        ov = svc2.overview()
        self.assertEqual(calls2["n"], 0)
        self.assertEqual(ov["retrieved_at"], "2026-12-17T15:22:00+05:30")
        self.assertEqual(ov["source_timestamp"], "2026-12-17T15:20:00+05:30")
        self.assertEqual(ov["cache_age_seconds"], 30.0)
        self.assertEqual(ov["counts"]["breakout_beacon"]["constituent_count"], 8)
        self.assertFalse(ov["stale"])
        # force=False returns fresh cache without calling source.
        res = svc2.refresh(force=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "fresh")
        self.assertEqual(calls2["n"], 0)

    def test_stale_age_and_force_refresh(self):
        self.svc.overview()
        self.clock.advance(400)
        meta = self.svc.meta()
        self.assertTrue(meta["stale"])
        self.assertEqual(meta["stale_reason"], "cache_age")
        self.assertEqual(meta["cache_age_seconds"], 400.0)
        self.assertEqual(self.calls["n"], 1)
        # Update fixture's declared timestamp so refreshed response is not old.
        self.raw["_fixture_meta"]["source_timestamp"] = self.clock().isoformat()
        res = self.svc.refresh(force=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "refreshed")
        self.assertEqual(self.calls["n"], 2)
        self.assertEqual(res["cache_age_seconds"], 0.0)
        self.assertFalse(res["stale"])
        self.assertFalse(self.svc.meta()["stale"])
        self.assertEqual(res["constituent_counts"]["breakout_beacon"], 8)

    def test_refresh_without_force_fetches_when_stale(self):
        self.svc.overview()
        self.assertEqual(self.calls["n"], 1)
        self.clock.advance(400)
        self.raw["_fixture_meta"]["source_timestamp"] = self.clock().isoformat()
        res = self.svc.refresh(force=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "refreshed")
        self.assertEqual(self.calls["n"], 2)

    def test_failed_refresh_preserves_last_successful_cache(self):
        before = self.svc.overview()
        self.assertTrue(before["cache_present"] if "cache_present" in before else True)
        self.assertEqual(before["counts"]["top_gainers"]["constituent_count"], 8)
        original_retrieved = before["retrieved_at"]
        self.clock.advance(12)

        def fail():
            self.calls["n"] += 1
            raise DS.SourceError("network timeout")

        self.svc._retrieve_fn = fail
        res = self.svc.refresh(force=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "failed")
        self.assertIn("network timeout", res["error"])
        self.assertTrue(res["cached_preserved"])
        self.assertEqual(res["retrieved_at"], original_retrieved)
        self.assertEqual(res["constituent_counts"]["top_gainers"], 8)
        after = self.svc.overview()
        self.assertEqual(after["retrieved_at"], original_retrieved)
        self.assertEqual(after["counts"]["top_gainers"]["constituent_count"], 8)
        meta = self.svc.meta()
        self.assertEqual(meta["cache_state"]["last_refresh_ok"], False)
        self.assertIn("network timeout", meta["cache_state"]["last_error"])
        self.assertTrue(meta["cache_present"])
        # Disk cache is still the last successful snapshot.
        disk = json.loads((Path(self.tmp.name) / "cache.json").read_text(encoding="utf-8"))
        self.assertEqual(disk["retrieved_at"], original_retrieved)
        self.assertEqual(len(disk["categories"]["top_gainers"]), 8)

    def test_invalid_schema_refresh_preserves_cache(self):
        self.svc.overview()
        original = self.svc.overview()["retrieved_at"]
        self.svc._retrieve_fn = lambda: {"schema_version_changed": [], "foo": "bar"}
        res = self.svc.refresh(force=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["cached_preserved"])
        self.assertEqual(self.svc.overview()["retrieved_at"], original)
        self.assertIn("recognized Market Pulse categories", res["error"])

    def test_refresh_does_not_overlap(self):
        self.svc.overview()
        started = threading.Event()
        release = threading.Event()

        def slow():
            started.set()
            release.wait(5)
            return copy.deepcopy(self.raw)

        self.svc._retrieve_fn = slow
        out = {}

        def run():
            out["res"] = self.svc.refresh(force=True)

        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(started.wait(2))
        second = self.svc.refresh(force=True)
        self.assertFalse(second["ok"])
        self.assertEqual(second["status"], "busy")
        self.assertTrue(second["cached_preserved"])
        release.set()
        t.join(5)
        self.assertTrue(out["res"]["ok"])
        self.assertEqual(out["res"]["status"], "refreshed")

    def test_invalid_timestamp_is_reported_and_not_substituted(self):
        raw = fixture_raw()
        raw["_fixture_meta"]["source_timestamp"] = "not-a-timestamp"
        with tempfile.TemporaryDirectory() as d:
            svc, _, _ = make_service(d, raw, clock=self.clock)
            meta = svc.meta()
            self.assertIsNone(meta["source_timestamp"])
            self.assertEqual(meta["retrieved_at"], "2026-12-17T15:22:00+05:30")
            self.assertIn("invalid_source_timestamp", {w["code"] for w in meta["warnings"]})

    def test_source_timestamp_note_and_fixture_labels(self):
        meta = self.svc.meta()
        self.assertIn("not live", meta["source"]["label"].lower())
        self.assertEqual(meta["source_timestamp_note"],
                         "Synthetic demo timestamp for the fixture envelope, not a live market timestamp.")
        self.assertFalse(meta["source"]["is_live"])

    def test_reference_mode_is_manual_only_and_token_gated_without_network(self):
        with tempfile.TemporaryDirectory() as d:
            svc = PulseService(
                cache_path=Path(d) / "cache.json", mode="reference", token="",
                clock=self.clock, fno_provider=lambda: sorted(FNO_STUB),
            )
            res = svc.refresh(force=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "manual_only")
            self.assertIn("manual-only", res["error"])
            self.assertFalse(res["cached_preserved"])
            meta = svc.meta()
            self.assertEqual(meta["data_mode"], "reference")
            self.assertFalse(meta["cache_present"])
            self.assertFalse(meta["demo"])
            self.assertTrue(meta["source"]["is_live"])
            self.assertIn("MANUAL ONLY", meta["source"]["label"])

            # Explicit manual enablement still requires the user's own token.
            svc2 = PulseService(
                cache_path=Path(d) / "cache2.json", mode="reference", token="",
                manual_reference=True, clock=self.clock,
                fno_provider=lambda: sorted(FNO_STUB),
            )
            res2 = svc2.refresh(force=True)
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["status"], "failed")
            self.assertIn("MARKET_PULSE_API_TOKEN", res2["error"])

    def test_reference_mode_non_forced_refresh_never_fetches(self):
        calls = {"n": 0}

        def retrieve():
            calls["n"] += 1
            return {"top_gainers": []}

        with tempfile.TemporaryDirectory() as d:
            svc = PulseService(
                cache_path=Path(d) / "cache.json", mode="reference", token="test",
                manual_reference=True, clock=self.clock,
                fno_provider=lambda: sorted(FNO_STUB), retrieve_fn=retrieve,
            )
            res = svc.refresh(force=False)
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "manual_only")
            self.assertEqual(calls["n"], 0)
            # A forced manual refresh is allowed to call the source.
            forced = svc.refresh(force=True)
            self.assertTrue(forced["ok"])
            self.assertEqual(calls["n"], 1)
            self.assertEqual(forced["data_mode"], "reference")

    def test_stale_cache_never_masks_reference_mode(self):
        shared = Path(self.tmp.name) / "shared_cache.json"
        fx = PulseService(
            cache_path=shared, mode="fixture", clock=self.clock,
            fno_provider=lambda: sorted(FNO_STUB),
            retrieve_fn=lambda: copy.deepcopy(self.raw),
        )
        self.assertEqual(fx.overview()["data_mode"], "fixture")
        calls = {"n": 0}

        def reference_retrieve():
            calls["n"] += 1
            return {"status": "SUCCESS", "payload": {"data": {"top_gainers": [
                {"Symbol": "TCS", "param_0": 100, "param_1": 99, "param_2": 1.01, "param_3": 2.5}
            ]}}}

        ref = PulseService(
            cache_path=shared, mode="reference", token="test-token", manual_reference=True,
            clock=self.clock, fno_provider=lambda: sorted(FNO_STUB),
            retrieve_fn=reference_retrieve,
        )
        ov = ref.overview()
        self.assertEqual(calls["n"], 1)
        self.assertEqual(ov["data_mode"], "reference")
        self.assertFalse(ov["demo"])
        self.assertTrue(ov["source"]["is_live"])
        self.assertIn("MANUAL ONLY", ov["source"]["label"])
        self.assertEqual(ov["counts"]["top_gainers"]["constituent_count"], 1)
        self.assertEqual(ref.category("top_gainers")["records"][0]["symbol"], "TCS")
        self.assertNotEqual(CFG.cache_path_for_mode("reference"), CFG.cache_path_for_mode("fixture"))

    def test_existing_fno_universe_reused_when_present(self):
        if not CFG.FNO_META_PATH.exists():
            self.skipTest("F&O metadata file is not present in this checkout")
        syms = CFG.load_fno_universe()
        self.assertEqual(len(syms), 218)
        self.assertIn("RELIANCE", syms)
        self.assertEqual(syms, sorted(syms))


class DataSourceTest(unittest.TestCase):
    def test_default_mode_is_local_and_env_aliases_are_normalized(self):
        with tempfile.TemporaryDirectory() as d:
            missing_env = Path(d) / ".env"
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(CFG, "ENV_FILE", missing_env):
                    self.assertEqual(CFG.env_source_mode(), "local")
                    self.assertEqual(CFG.normalize_mode("demo"), "fixture")
                    self.assertEqual(CFG.normalize_mode("observed"), "fixture")
                    self.assertEqual(CFG.normalize_mode("live"), "reference")
                    self.assertEqual(CFG.normalize_mode("tradefinder"), "reference")
                    self.assertNotEqual(CFG.cache_path_for_mode("local"), CFG.cache_path_for_mode("fixture"))
                    self.assertNotEqual(CFG.cache_path_for_mode("local"), CFG.cache_path_for_mode("reference"))
                    self.assertNotEqual(CFG.cache_path_for_mode("fixture"), CFG.cache_path_for_mode("reference"))

    def test_local_env_file_configures_reference_mode_without_committing_token(self):
        with tempfile.TemporaryDirectory() as d:
            env_file = Path(d) / ".env"
            env_file.write_text(
                "# local reference settings\n"
                "MARKET_PULSE_SOURCE=live\n"
                "MARKET_PULSE_API_TOKEN='secret-token'\n"
                "MARKET_PULSE_POLL_SECONDS=30\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(CFG, "ENV_FILE", env_file):
                    self.assertEqual(CFG.env_source_mode(), "reference")
                    self.assertEqual(CFG.env_token(), "secret-token")
                    self.assertEqual(CFG.poll_interval_seconds(), 30.0)
                    # Real environment variables take precedence over .env.
                    os.environ["MARKET_PULSE_SOURCE"] = "fixture"
                    self.assertEqual(CFG.env_source_mode(), "fixture")

    def test_fixture_and_missing_fixture(self):
        raw = DS.load_fixture()
        self.assertIsInstance(raw, dict)
        self.assertIn("breakout_beacon", raw)
        with self.assertRaises(DS.SourceError):
            DS.load_fixture(Path(tempfile.gettempdir()) / "definitely-missing-mp-fixture.json")
        with self.assertRaises(DS.SourceError):
            DS.retrieve("not-a-mode")

    def test_reference_retrieve_is_manual_gated_before_network(self):
        called = {"n": 0}

        def opener(*a, **k):
            called["n"] += 1
            raise AssertionError("opener must not be called when manual gate is off")

        with self.assertRaises(DS.SourceError) as ctx:
            DS.retrieve(
                "reference", token="secret-token", manual_reference=False,
                api_url="https://example.invalid/api_be/data/market_pulse",
                opener=opener,
            )
        self.assertIn("manual-only", str(ctx.exception))
        self.assertEqual(called["n"], 0)
        # Legacy alias still maps to the same manual-gated reference mode.
        with self.assertRaises(DS.SourceError) as ctx2:
            DS.retrieve("live", token="secret-token", manual_reference=False, opener=opener)
        self.assertIn("manual-only", str(ctx2.exception))
        self.assertEqual(called["n"], 0)

    def test_local_retrieve_missing_data_raises_local_data_error(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(LE.LocalDataError):
                DS.retrieve("local", data_dir=Path(d))

    def test_live_requires_token_before_any_request(self):
        called = {"n": 0}

        def opener(*a, **k):
            called["n"] += 1
            raise AssertionError("opener must not be called without token")

        with self.assertRaises(DS.SourceError) as ctx:
            DS.fetch_live(api_url="https://example.invalid/market_pulse", token="", opener=opener)
        self.assertIn("MARKET_PULSE_API_TOKEN", str(ctx.exception))
        self.assertEqual(called["n"], 0)

    def _json_response(self, payload, status=200):
        class Resp:
            def __init__(self):
                self.status = status

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(payload).encode()

        return Resp()

    def test_live_fetch_builds_request_and_parses_json(self):
        seen = {"requests": []}

        def opener(req, timeout=None):
            headers = {k.lower(): v for k, v in req.headers.items()}
            seen["requests"].append({
                "url": req.full_url,
                "headers": headers,
                "timeout": timeout,
            })
            if req.full_url.endswith("/servertime"):
                return self._json_response({"payload": {"data": "1797569378000"}})
            return self._json_response({"payload": {"data": {"top_gainers": []}}})

        raw = DS.fetch_live(api_url="https://example.invalid/api_be/data/market_pulse",
                            token="secret-token", timeout=3.5, opener=opener)
        self.assertEqual(len(seen["requests"]), 2)
        time_req, data_req = seen["requests"]
        self.assertEqual(time_req["url"], "https://example.invalid/api_be/servertime")
        self.assertNotIn("authorization", time_req["headers"])
        self.assertEqual(data_req["url"], "https://example.invalid/api_be/data/market_pulse")
        self.assertEqual(data_req["headers"].get("authorization"), "Bearer secret-token")
        self.assertEqual(data_req["headers"].get("content-type"), "application/json")
        # Source frontend accessToken derivation for server time 1797569378000.
        self.assertEqual(data_req["headers"].get("accesstoken"), "426415")
        self.assertEqual(time_req["timeout"], 3.5)
        self.assertEqual(data_req["timeout"], 3.5)
        self.assertEqual(raw, {"payload": {"data": {"top_gainers": []}}})

    def test_access_token_derivation_matches_source_algorithm(self):
        self.assertEqual(DS.access_token_for_time(1797569378000), "426415")
        self.assertEqual(DS.access_token_for_time(1797569408000), "912954")
        self.assertEqual(DS.access_token_for_time("1797569378000"), "426415")
        self.assertEqual(DS.access_token_for_time(0), "808824")
        self.assertEqual(DS._server_time_url("https://example.invalid/api_be/data/market_pulse"),
                         "https://example.invalid/api_be/servertime")

    def test_live_http_error_and_invalid_json_raise_source_error(self):
        def http_err(req, timeout=None):
            if req.full_url.endswith("/servertime"):
                return self._json_response({"payload": {"data": "1797569378000"}})
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", None, None)

        with self.assertRaises(DS.SourceError) as ctx:
            DS.fetch_live(api_url="https://example.invalid/api_be/data/market_pulse",
                          token="t", opener=http_err)
        self.assertIn("401", str(ctx.exception))

        class BadResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"not-json"

        def invalid_json(req, timeout=None):
            if req.full_url.endswith("/servertime"):
                return self._json_response({"payload": {"data": "1797569378000"}})
            return BadResp()

        with self.assertRaises(DS.SourceError):
            DS.fetch_live(api_url="https://example.invalid/api_be/data/market_pulse",
                          token="t", opener=invalid_json)

    def test_live_requires_valid_server_time(self):
        def bad_time(req, timeout=None):
            return self._json_response({"payload": {"data": "not-a-time"}})

        with self.assertRaises(DS.SourceError) as ctx:
            DS.fetch_live(api_url="https://example.invalid/api_be/data/market_pulse",
                          token="t", opener=bad_time)
        self.assertIn("source time", str(ctx.exception))

    def test_reference_wrapper_normalizes_as_manual_reference_not_demo(self):
        raw = {"status": "SUCCESS", "payload": {"data": {"top_gainers": [
            {"Symbol": "tcs", "param_2": 1.25, "param_3": 99.9}
        ]}}}
        snap = NORM.normalize_response(raw, mode="reference", retrieved_at="2026-12-17T10:00:00+05:30")
        self.assertEqual(snap["data_mode"], "reference")
        self.assertFalse(snap["demo"])
        self.assertTrue(snap["source"]["is_live"])
        self.assertEqual(snap["source"]["label"], "TRADEFINDER REFERENCE — MANUAL ONLY")
        self.assertEqual(snap["categories"]["top_gainers"], [{"symbol": "TCS", "change_pct": 1.25, "rfac": 99.9}])


class LocalEngineTest(unittest.TestCase):
    def test_intraday_cleaning_excludes_zero_volume_and_invalid_ohlc(self):
        raw = bars_frame([
            ("2026-12-17 09:15", 1.0, 2.0, 0.5, 1.5, 0),       # zero volume excluded
            ("2026-12-17 09:20", 100, 102, 99, 101, 10),
            ("2026-12-17 09:25", 100, 99, 101, 100, 10),      # invalid high < low
            ("2026-12-17 09:30", 101, 104, 100, 103, 20),
            ("2026-12-16 15:25", 90, 91, 89, 90, 5),          # previous session
        ])
        norm = LE.normalize_intraday(raw)
        session = LE.select_session_bars(norm, date(2026, 12, 17))
        times = [ts.strftime("%H:%M") for ts in session.index]
        self.assertEqual(times, ["09:20", "09:30"])
        self.assertTrue((session["volume"] > 0).all())
        # A cutoff keeps only bars up to that time.
        cutoff = LE.select_session_bars(norm, date(2026, 12, 17), cutoff="2026-12-17 09:20")
        self.assertEqual([ts.strftime("%H:%M") for ts in cutoff.index], ["09:20"])

    def test_previous_daily_bars_strictly_before_session_and_holiday_filter(self):
        daily = daily_frame([
            ("2026-12-14", 99, 101, 98, 100, 10000),
            ("2026-12-15", 100, 100, 100, 100, 0),            # flat zero-volume synthetic holiday
            ("2026-12-16", 102, 104, 101, 103, 10000),
            ("2026-12-17", 104, 106, 103, 105, 10000),        # same session, excluded
        ])
        norm = LE.normalize_daily(daily)
        prior = LE.previous_daily_bars(norm, date(2026, 12, 17))
        self.assertEqual([d.date().isoformat() for d in prior.index],
                         ["2026-12-14", "2026-12-16"])
        self.assertEqual(float(prior["close"].iloc[-1]), 103.0)

    def test_compute_symbol_metrics_formulas_and_breakout_proxy(self):
        with tempfile.TemporaryDirectory() as d:
            root = synthetic_local_dataset(d)
            intraday = LE.normalize_intraday(pd.read_pickle(Path(root) / "bars" / "5m" / "ALPHA.pkl"))
            session = LE.select_session_bars(intraday, date(2026, 12, 17))
            daily = LE.normalize_daily(pd.read_pickle(Path(root) / "bars" / "1d" / "ALPHA.pkl"))
            prior = LE.previous_daily_bars(daily, date(2026, 12, 17))

        # First positive-volume bar is 09:20; zero-volume 09:15 is excluded.
        self.assertEqual(session.index[0].strftime("%H:%M"), "09:20")
        m = LE.compute_symbol_metrics("ALPHA", session, prior)
        self.assertEqual(m["prev_close"], 103.0)
        self.assertEqual(m["ltp"], 100.0)
        self.assertEqual(m["day_high"], 110.0)
        self.assertEqual(m["day_low"], 99.0)
        self.assertEqual(m["change_pct"], -2.91)
        self.assertAlmostEqual(m["low_diff"], (100.0 - 99.0) / 99.0 * 100.0)
        self.assertEqual(m["top_diff"], 9.09)
        self.assertEqual(m["turnover_cr"], 0.12)
        # R.Fac proxy: day range / mean abs daily close change over prior closes.
        self.assertEqual(m["rfac"], round((110.0 - 99.0) / np.mean(np.abs(np.diff([100, 101, 103]))), 2))
        self.assertEqual(m["rfac"], 7.33)

        rows = LE.detect_breakouts(session, m["change_pct"])
        self.assertEqual([r["param_2"] for r in rows], ["BULL", "BEAR"])
        bull, bear = rows
        self.assertEqual(bull["param_0"], -2.91)
        self.assertEqual(bull["param_1"], 2.8)
        self.assertEqual(bull["param_3"], "09:35")
        self.assertEqual(bear["param_0"], -2.91)
        self.assertEqual(bear["param_1"], -9.17)
        self.assertEqual(bear["param_3"], "09:40")

    def test_scanner_rows_selection_limits_ordering_and_raw_shape(self):
        metrics = []
        for i in range(60):
            metrics.append({
                "symbol": f"S{i:02d}",
                "ltp": 100.0 + i,
                "prev_close": 100.0,
                "change_pct": float(i - 30),
                "top_diff": float(60 - i),
                "low_diff": float(i),
                "turnover_cr": float(i * 10),
                "rfac": float(i) / 10.0,
            })
        breakout = [{"Symbol": "ALPHA", "param_0": 1.0, "param_1": 2.0,
                     "param_2": "BULL", "param_3": "09:35"}]
        cats = LE.scanner_rows(metrics, breakout)

        self.assertEqual(cats["breakout_beacon"], breakout)
        gain = cats["top_gainers"]
        self.assertEqual(len(gain), 25)
        self.assertEqual([r["Symbol"] for r in gain[:2]], ["S59", "S58"])
        self.assertEqual(gain[0]["param_2"], 29.0)
        self.assertEqual(gain[0]["param_3"], 5.9)
        self.assertEqual(gain[0]["param_0"], 159.0)
        self.assertEqual(gain[0]["param_1"], 100.0)
        losers = cats["top_losers"]
        self.assertEqual(len(losers), 25)
        self.assertEqual([r["Symbol"] for r in losers[:2]], ["S00", "S01"])
        self.assertEqual(losers[0]["param_2"], -30.0)
        self.assertEqual(losers[0]["param_3"], 0.0)

        top_level = cats["top_level_stocks"]
        self.assertEqual(len(top_level), 25)
        self.assertEqual(top_level[0]["Symbol"], "S59")
        self.assertEqual(top_level[0]["param_3"], 1.0)
        low_level = cats["low_level_stocks"]
        self.assertEqual(len(low_level), 25)
        self.assertEqual(low_level[0]["Symbol"], "S00")
        self.assertEqual(low_level[0]["param_3"], 0.0)

        high = cats["high_powered_stocks"]
        self.assertEqual(len(high), 50)
        self.assertEqual(high[0]["Symbol"], "S59")
        self.assertEqual(high[-1]["Symbol"], "S10")
        self.assertEqual(high[0]["param_3"], 590.0)

        boost = cats["intraday_boost"]
        # rfac must be strictly > 1.0; S10 (rfac == 1.0) is excluded.
        self.assertEqual(len(boost), 49)
        self.assertEqual(boost[0]["Symbol"], "S59")
        self.assertEqual(boost[-1]["Symbol"], "S11")
        self.assertTrue(all(r["param_3"] > 1.0 for r in boost))
        self.assertEqual([r["param_3"] for r in boost],
                         sorted([r["param_3"] for r in boost], reverse=True))

    def test_build_local_payload_meta_warnings_and_universe_rules(self):
        with tempfile.TemporaryDirectory() as d:
            root = synthetic_local_dataset(d)
            payload = LE.build_local_payload(as_of="2026-12-17", data_dir=root)

        meta = payload["_local_meta"]
        self.assertEqual(meta["as_of"], "2026-12-17")
        self.assertEqual(meta["symbols_considered"], 4)  # NIFTY excluded
        self.assertEqual(meta["symbols_included"], 2)
        self.assertEqual(meta["symbols_skipped"], 2)
        self.assertEqual(meta["source_timestamp"], "2026-12-17T09:45:00+05:30")
        self.assertEqual(meta["label"], CFG.LOCAL_DATA_LABEL)
        self.assertIn("NON-LIVE", meta["label"])
        codes = {w["code"] for w in meta["warnings"]}
        self.assertIn("local_missing_daily_file", codes)
        self.assertIn("local_missing_session_bars", codes)
        self.assertEqual({w["symbol"] for w in meta["warnings"]}, {"GAMMA", "DELTA"})
        self.assertNotIn("param_", json.dumps(meta, default=str))

        for cat in CFG.CATEGORIES:
            self.assertIsInstance(payload[cat], list)
            for row in payload[cat]:
                self.assertNotEqual(row.get("Symbol"), "NIFTY")
        self.assertEqual([r["Symbol"] for r in payload["top_gainers"]], ["BETA", "ALPHA"])
        self.assertEqual(payload["top_gainers"][0]["param_2"], 1.49)
        self.assertEqual(payload["top_gainers"][0]["param_3"], 4.67)
        self.assertEqual(payload["top_gainers"][1]["param_3"], 7.33)
        self.assertEqual([r["Symbol"] for r in payload["top_losers"]], ["ALPHA", "BETA"])
        self.assertEqual(payload["top_losers"][0]["param_3"], 7.33)
        self.assertEqual([r["Symbol"] for r in payload["high_powered_stocks"]], ["ALPHA", "BETA"])
        self.assertEqual(payload["high_powered_stocks"][0]["param_3"], 0.12)
        self.assertEqual([r["Symbol"] for r in payload["intraday_boost"]], ["ALPHA", "BETA"])
        self.assertEqual(payload["intraday_boost"][0]["param_3"], 7.33)
        breakouts = [(r["Symbol"], r["param_2"], r["param_3"]) for r in payload["breakout_beacon"]]
        self.assertEqual(breakouts, [
            ("ALPHA", "BULL", "09:35"),
            ("ALPHA", "BEAR", "09:40"),
            ("BETA", "BULL", "09:35"),
        ])

    def test_local_service_labels_non_live_and_never_exposes_raw_params(self):
        with tempfile.TemporaryDirectory() as d:
            root = synthetic_local_dataset(d)
            clock = Clock(datetime(2026, 12, 17, 9, 50, tzinfo=IST))
            svc = PulseService(
                cache_path=Path(d) / "local_cache.json", mode="local",
                data_dir=root, as_of="2026-12-17", clock=clock,
                fno_provider=lambda: ["ALPHA"],
            )
            meta = svc.meta()
            self.assertEqual(meta["data_mode"], "local")
            self.assertFalse(meta["demo"])
            self.assertFalse(meta["source"]["is_live"])
            self.assertEqual(meta["source"]["mode"], "local")
            self.assertIsNone(meta["source"]["page"])
            self.assertEqual(meta["source"]["name"], CFG.LOCAL_SOURCE_NAME)
            self.assertEqual(meta["source"]["label"], CFG.LOCAL_DATA_LABEL)
            self.assertIn("NON-LIVE", meta["source"]["label"])
            self.assertEqual(meta["source_timestamp"], "2026-12-17T09:45:00+05:30")
            self.assertEqual(meta["source_timestamp_note"], CFG.LOCAL_TIMESTAMP_NOTE)
            self.assertFalse(meta["stale"])
            self.assertTrue(meta["cache_present"])
            self.assertIn("local_missing_daily_file", {w["code"] for w in meta["warnings"]})

            ov = svc.overview()
            self.assertEqual(ov["data_mode"], "local")
            self.assertEqual(ov["counts"]["breakout_beacon"]["constituent_count"], 3)
            self.assertEqual(ov["counts"]["top_gainers"]["constituent_count"], 2)
            self.assertEqual(ov["counts"]["intraday_boost"]["constituent_count"], 2)

            gainers = svc.category("top_gainers")
            self.assertEqual([r["symbol"] for r in gainers["records"]], ["BETA", "ALPHA"])
            self.assertEqual(set(gainers["records"][0].keys()), {"symbol", "change_pct", "rfac"})
            self.assertEqual(gainers["records"][0]["rfac"], 4.67)
            self.assertEqual(gainers["records"][1]["rfac"], 7.33)
            breakout = svc.category("breakout_beacon")
            self.assertEqual([r["symbol"] for r in breakout["records"]],
                             ["ALPHA", "ALPHA", "BETA"])
            self.assertEqual([r["direction"] for r in breakout["records"]],
                             ["BEAR", "BULL", "BULL"])

            fno = svc.category("top_gainers", {"scope": "fno"})
            self.assertEqual([r["symbol"] for r in fno["records"]], ["ALPHA"])
            self.assertEqual(fno["constituent_count"], 2)
            self.assertEqual(fno["scope_count"], 1)

            dump = json.dumps([meta, ov, gainers, breakout, fno])
            self.assertNotIn("param_", dump)
            self.assertNotIn("param_", " ".join(w["message"] for w in meta["warnings"]))

            cached = json.loads((Path(d) / "local_cache.json").read_text(encoding="utf-8"))
            self.assertEqual(cached["data_mode"], "local")
            self.assertIn("raw", cached)
            self.assertIn("param_0", cached["raw"]["top_gainers"][0])

    def test_local_service_without_bars_reports_local_non_live_no_data_meta(self):
        with tempfile.TemporaryDirectory() as d:
            empty = Path(d) / "empty"
            empty.mkdir()
            svc = PulseService(
                cache_path=Path(d) / "local_cache.json", mode="local",
                data_dir=empty, as_of="2026-12-17", clock=Clock(),
                fno_provider=lambda: sorted(FNO_STUB),
            )
            res = svc.refresh(force=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "failed")
            self.assertIn("no local 5m stock bar files", res["error"])
            meta = svc.meta()
            self.assertEqual(meta["data_mode"], "local")
            self.assertFalse(meta["demo"])
            self.assertFalse(meta["source"]["is_live"])
            self.assertEqual(meta["source"]["label"], CFG.LOCAL_DATA_LABEL)
            self.assertFalse(meta["cache_present"])
            self.assertIn("no_data", {w["code"] for w in meta["warnings"]})
            self.assertNotIn("param_", json.dumps(meta))

    def test_calibration_report_is_explicitly_offline_reference_only(self):
        local_payload = {
            "_local_meta": {"as_of": "2026-12-17", "symbols_included": 2},
            "top_gainers": [
                {"Symbol": "TCS", "param_0": 101, "param_1": 100, "param_2": 1.0, "param_3": 2.0},
                {"Symbol": "INFY", "param_0": 99, "param_1": 100, "param_2": -1.0, "param_3": 1.5},
            ],
            "breakout_beacon": [
                {"Symbol": "TCS", "param_0": 1.0, "param_1": 2.0, "param_2": "BULL", "param_3": "09:35"},
            ],
        }
        observed_payload = {"data": {
            "top_gainers": [
                {"Symbol": "TCS", "param_2": 0.8, "param_3": 2.2},
                {"Symbol": "INFY", "param_2": -0.5, "param_3": 1.3},
            ],
            "breakout_beacon": [
                {"Symbol": "TCS", "param_1": 1.5, "param_2": "BULL", "param_3": "09:40"},
            ],
        }}
        report = LE.calibration_report(local_payload, observed_payload)
        self.assertEqual(report["label"],
                         "OFFLINE CALIBRATION ONLY — local proxy vs static observed fixture (non-live)")
        self.assertEqual(report["as_of"], "2026-12-17")
        self.assertEqual(set(report["categories"]), set(CFG.CATEGORIES))
        self.assertEqual(report["categories"]["top_gainers"]["symbol_overlap"], 2)
        self.assertEqual(report["metrics"]["top_gainers"]["change_pct_error"]["n"], 2)
        self.assertEqual(report["metrics"]["breakout_beacon"]["matched_symbol_direction"], 1)
        self.assertEqual(report["metrics"]["breakout_beacon"]["event_time_within_10_minutes"], 1)


class LocalSyncTest(unittest.TestCase):
    """Offline tests for the current-session 5m bar sync helper and integration."""

    def _session_frame(self, base_date="2026-12-18", closes=(100.0, 101.0, 102.0)):
        rows = []
        times = ("09:20", "09:25", "09:30", "09:35")
        for t, c in zip(times, closes):
            rows.append((f"{base_date} {t}", c - 1, c + 1, c - 2, c, 1000))
        return bars_frame(rows)

    def test_fetch_latest_5m_parses_and_filters_session(self):
        ts = [
            datetime(2026, 12, 18, 9, 10, tzinfo=IST),
            datetime(2026, 12, 18, 9, 15, tzinfo=IST),
            datetime(2026, 12, 18, 9, 20, tzinfo=IST),
            datetime(2026, 12, 18, 15, 35, tzinfo=IST),
        ]
        payload = {
            "chart": {
                "result": [{
                    "timestamp": [int(t.timestamp()) for t in ts],
                    "indicators": {"quote": [{
                        "open": [1, 10, 11, 12],
                        "high": [1, 12, 13, 13],
                        "low": [1, 9, 10, 11],
                        "close": [1, 11, 12, 12],
                        "volume": [0, 100, None, 200],
                    }]},
                }]
            }
        }

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(payload).encode("utf-8")

        seen = {}

        def opener(req, timeout=None):
            seen["url"] = req.full_url
            seen["timeout"] = timeout
            return Resp()

        df = BS.fetch_latest_5m("reliance", opener=opener, timeout=7)
        self.assertIn("RELIANCE.NS", seen["url"])
        self.assertIn("interval=5m", seen["url"])
        self.assertEqual(seen["timeout"], 7)
        self.assertEqual(len(df), 2)
        self.assertEqual(list(df.columns), ["open", "high", "low", "close", "volume"])
        self.assertEqual(df["volume"].tolist(), [100.0, 0.0])
        self.assertEqual(df.index[0], pd.Timestamp("2026-12-18 09:15", tz=IST))

    def test_sync_latest_5m_cache_and_partial_failure_preserves_bars(self):
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "intraday_sync.pkl"
            alpha = self._session_frame(closes=(100, 101, 102, 103))
            beta = self._session_frame(closes=(200, 201, 202, 203))

            def fetch_ok(sym):
                return {"ALPHA": alpha, "BETA": beta}[sym]

            res = BS.sync_latest_5m(
                ["ALPHA", "BETA", "NIFTY"], session_date="2026-12-18",
                cache_path=cache, fetch_fn=fetch_ok,
                now=datetime(2026, 12, 18, 11, 50, tzinfo=IST), max_workers=2,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["session_date"], "2026-12-18")
            self.assertEqual(res["requested"], 2)  # NIFTY excluded
            self.assertEqual(res["updated"], 2)
            self.assertEqual(res["failed"], 0)
            self.assertEqual(res["synced_at"], "2026-12-18T11:50:00+05:30")
            self.assertEqual(set(res["bars"]), {"ALPHA", "BETA"})
            stored = BS.load_sync_cache(cache)
            self.assertEqual(stored["session_date"], "2026-12-18")
            self.assertEqual(len(stored["bars"]["ALPHA"]), 4)

            alpha2 = self._session_frame(closes=(101, 102, 103, 104))

            def fetch_partial(sym):
                if sym == "BETA":
                    raise BS.BarSyncError("HTTP 429")
                return alpha2

            res2 = BS.sync_latest_5m(
                ["ALPHA", "BETA"], session_date="2026-12-18",
                cache_path=cache, fetch_fn=fetch_partial,
                now=datetime(2026, 12, 18, 11, 55, tzinfo=IST), max_workers=2,
            )
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["updated"], 1)
            self.assertEqual(res2["preserved"], 1)
            self.assertEqual(res2["failed"], 1)
            self.assertEqual(res2["bars"]["BETA"]["close"].iloc[-1], 203.0)
            self.assertEqual(res2["bars"]["ALPHA"]["close"].iloc[-1], 104.0)
            stored2 = BS.load_sync_cache(cache)
            self.assertEqual(set(stored2["bars"]), {"ALPHA", "BETA"})
            self.assertEqual(stored2["synced_at"], "2026-12-18T11:55:00+05:30")

    def test_data_source_local_sync_offline_and_store_is_isolated(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(synthetic_local_dataset(d))
            cache = Path(d) / "mp" / "intraday_sync.pkl"
            called = []
            lock = threading.Lock()

            def fake_fetch(sym):
                with lock:
                    called.append(sym)
                return pd.read_pickle(root / "bars" / "5m" / f"{sym}.pkl")

            payload = DS.retrieve(
                "local", data_dir=root, sync=True, sync_fn=fake_fetch,
                sync_cache_path=cache, sync_now=datetime(2026, 12, 17, 9, 50, tzinfo=IST),
            )
            meta = payload["_local_meta"]
            self.assertEqual(sorted(called), ["ALPHA", "BETA", "DELTA", "GAMMA"])
            self.assertEqual(meta["bar_source"], "5m_sync")
            self.assertEqual(meta["as_of"], "2026-12-17")
            self.assertEqual(meta["synced_at"], "2026-12-17T09:50:00+05:30")
            self.assertTrue(meta["sync"]["ok"])
            self.assertEqual(meta["sync"]["session_date"], "2026-12-17")
            self.assertEqual(meta["source_timestamp"], "2026-12-17T09:45:00+05:30")
            self.assertTrue(cache.exists())
            self.assertNotIn("param_", json.dumps(meta, default=str))
            self.assertEqual([r["Symbol"] for r in payload["top_gainers"]], ["BETA", "ALPHA"])
            self.assertEqual([r["Symbol"] for r in payload["top_losers"]], ["ALPHA", "BETA"])

    def test_local_service_sync_freshness_uses_sync_time_not_bar_start(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(synthetic_local_dataset(d))
            clock = Clock(datetime(2026, 12, 17, 9, 50, tzinfo=IST))
            lock = threading.Lock()

            def fake_fetch(sym):
                with lock:
                    return pd.read_pickle(root / "bars" / "5m" / f"{sym}.pkl")

            svc = PulseService(
                cache_path=Path(d) / "local_cache.json", mode="local",
                data_dir=root, clock=clock, bar_sync=True,
                bar_sync_fn=fake_fetch,
                bar_sync_cache_path=Path(d) / "mp" / "intraday_sync.pkl",
                fno_provider=lambda: ["ALPHA"],
            )
            meta = svc.meta()
            self.assertEqual(meta["data_mode"], "local")
            self.assertEqual(meta["source_timestamp"], "2026-12-17T09:45:00+05:30")
            self.assertEqual(meta["local_as_of"], "2026-12-17")
            self.assertEqual(meta["local_sync"]["synced_at"], "2026-12-17T09:50:00+05:30")
            self.assertFalse(meta["stale"])

            # 2 minutes later the bar-start timestamp is older than 5m, but the
            # sync/compute timestamp is recent so the local snapshot is fresh.
            clock.advance(120)
            meta2 = svc.meta()
            self.assertFalse(meta2["stale"])

            # A forced refresh re-syncs with the current clock time.
            clock.advance(120)
            res = svc.refresh(force=True)
            self.assertTrue(res["ok"])
            meta3 = svc.meta()
            self.assertEqual(meta3["local_sync"]["synced_at"], "2026-12-17T09:54:00+05:30")
            self.assertEqual(meta3["retrieved_at"], "2026-12-17T09:54:00+05:30")
            self.assertFalse(meta3["stale"])

    def test_local_freshness_flags_previous_session_as_of(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(synthetic_local_dataset(d))
            clock = Clock(datetime(2026, 12, 18, 9, 20, tzinfo=IST))
            svc = PulseService(
                cache_path=Path(d) / "cache.json", mode="local",
                data_dir=root, as_of="2026-12-17", clock=clock,
                fno_provider=lambda: ["ALPHA"],
            )
            meta = svc.meta()
            self.assertTrue(meta["stale"])
            self.assertIn(meta["stale_reason"], ("cache_age", "stale_session_date", "source_timestamp_age"))
            # Direct freshness check with recent retrieval but old session date.
            fr = svc._freshness({
                "data_mode": "local",
                "retrieved_at": "2026-12-18T09:19:00+05:30",
                "source_timestamp": "2026-12-17T09:45:00+05:30",
                "local_synced_at": "2026-12-18T09:19:00+05:30",
                "local_as_of": "2026-12-17",
            }, now=datetime(2026, 12, 18, 9, 20, tzinfo=IST))
            self.assertTrue(fr["stale"])
            self.assertEqual(fr["stale_reason"], "stale_session_date")


class ApiRouteTest(unittest.TestCase):
    def setUp(self):
        import app as APP
        self.app = APP

    def _get(self, path):
        class Stub:
            def __init__(self, path):
                self.path = path
                self.calls = []

            def send_json(self, obj, code=200):
                self.calls.append((obj, code))

        stub = Stub(path)
        self.app.Handler.do_GET(stub)
        return stub.calls

    def _post(self, path):
        class Stub:
            def __init__(self, path):
                self.path = path
                self.calls = []

            def send_json(self, obj, code=200):
                self.calls.append((obj, code))

        stub = Stub(path)
        self.app.Handler.do_POST(stub)
        return stub.calls

    def test_meta_overview_category_routes(self):
        with mock.patch.object(self.app.MP, "meta", return_value={"module": "market_pulse"}) as m:
            calls = self._get("/api/market-pulse/meta")
            self.assertEqual(calls, [({"module": "market_pulse"}, 200)])
            m.assert_called_once_with()
        with mock.patch.object(self.app.MP, "overview", return_value={"scope": "fno"}) as m:
            calls = self._get("/api/market-pulse/overview?scope=fno")
            self.assertEqual(calls, [({"scope": "fno"}, 200)])
            m.assert_called_once_with({"scope": "fno"})
        with mock.patch.object(self.app.MP, "category", return_value={"records": []}) as m:
            calls = self._get("/api/market-pulse/top_gainers?scope=fno&q=glen&sort=change_pct&dir=desc")
            self.assertEqual(calls, [({"records": []}, 200)])
            m.assert_called_once_with("top_gainers", {
                "scope": "fno", "q": "glen", "sort": "change_pct", "dir": "desc",
            })

    def test_route_errors(self):
        with mock.patch.object(self.app.MP, "category", side_effect=self.app.MPUnknownCategory("unknown Market Pulse category: x")):
            calls = self._get("/api/market-pulse/x")
            self.assertEqual(calls[0][1], 404)
        with mock.patch.object(self.app.MP, "category", side_effect=self.app.MPInvalidQuery("bad sort")):
            calls = self._get("/api/market-pulse/top_gainers?sort=ltp")
            self.assertEqual(calls[0][1], 400)
        with mock.patch.object(self.app.MP, "overview", side_effect=self.app.MPSourceError("offline")):
            calls = self._get("/api/market-pulse/overview")
            self.assertEqual(calls[0][1], 503)
        calls = self._get("/api/market-pulse/")
        self.assertEqual(calls[0][1], 404)
        calls = self._get("/api/market-pulse/top_gainers/extra")
        self.assertEqual(calls[0][1], 404)

    def test_refresh_route_success_failure_busy(self):
        with mock.patch.object(self.app.MP, "refresh", return_value={"ok": True, "status": "refreshed"}) as m:
            calls = self._post("/api/market-pulse/refresh?force=1")
            self.assertEqual(calls, [({"ok": True, "status": "refreshed"}, 200)])
            m.assert_called_once_with(force=True)
        with mock.patch.object(self.app.MP, "refresh", return_value={"ok": False, "status": "failed", "error": "boom"}) as m:
            calls = self._post("/api/market-pulse/refresh")
            self.assertEqual(calls[0][1], 502)
            m.assert_called_once_with(force=True)
        with mock.patch.object(self.app.MP, "refresh", return_value={"ok": False, "status": "busy"}) as m:
            calls = self._post("/api/market-pulse/refresh?force=0")
            self.assertEqual(calls[0][1], 409)
            m.assert_called_once_with(force=False)

    def test_full_service_through_routes_without_network(self):
        with tempfile.TemporaryDirectory() as d:
            svc, _, _ = make_service(d, clock=Clock())
            with mock.patch.object(self.app.MP, "default_service", return_value=svc):
                meta = self._get("/api/market-pulse/meta")[0][0]
                self.assertEqual(meta["data_mode"], "fixture")
                ov = self._get("/api/market-pulse/overview?scope=fno")[0][0]
                self.assertEqual(ov["scope"], "fno")
                cat = self._get("/api/market-pulse/breakout_beacon")[0][0]
                self.assertEqual(cat["constituent_count"], 8)
                self.assertEqual(cat["records"][0]["symbol"], "GLENMARK")
                ref = self._post("/api/market-pulse/refresh?force=1")
                self.assertEqual(ref[0][1], 200)
                self.assertTrue(ref[0][0]["ok"])


class FrontendIntegrationTest(unittest.TestCase):
    def test_shell_navigation_links_and_route(self):
        html = (CFG.PROJECT_DIR / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="#/market-pulse"', html)
        self.assertIn('data-nav="market-pulse"', html)
        self.assertIn('id="market-pulse-host"', html)
        self.assertIn('"market-pulse": "Market Pulse"', html)
        self.assertIn('"market-pulse": "/market-pulse.html"', html)
        self.assertIn('"market-pulse": "market-pulse-host"', html)
        self.assertIn('h === "#/market-pulse"', html)

    def test_two_column_layout_scrolling_sticky_headers_and_mobile(self):
        html = (CFG.PROJECT_DIR / "web" / "market-pulse.html").read_text(encoding="utf-8")
        self.assertIn(".mp-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", html)
        self.assertIn("@media(max-width:900px)", html)
        self.assertIn(".mp-grid{grid-template-columns:1fr}", html)
        self.assertIn(".panel{", html)
        self.assertIn("display:flex;flex-direction:column;height:335px", html)
        self.assertIn(".pbody{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain", html)
        self.assertIn(".mp-tbl thead th{position:sticky;top:0", html)
        self.assertIn("empty-slot", html)
        self.assertIn("Reserved slot", html)
        self.assertEqual(CFG.CATEGORIES, (
            "breakout_beacon", "intraday_boost", "top_level_stocks", "low_level_stocks",
            "top_gainers", "top_losers", "high_powered_stocks",
        ))

    def test_dynamic_counts_search_sort_and_fixture_badge(self):
        html = (CFG.PROJECT_DIR / "web" / "market-pulse.html").read_text(encoding="utf-8")
        self.assertIn("/api/market-pulse/meta", html)
        self.assertIn("/api/market-pulse/overview", html)
        self.assertIn("/api/market-pulse/refresh", html)
        self.assertIn("constituent_count", html)
        self.assertIn("constituent\" + (total === 1", html)
        self.assertIn("DEMO FIXTURE — NOT LIVE", html)
        self.assertIn("OBSERVED FIXTURE — NOT LIVE", html)
        self.assertIn("LOCAL COMPUTED — NON-LIVE", html)
        self.assertIn("TRADEFINDER REFERENCE — MANUAL ONLY", html)
        self.assertIn('m.data_mode === "reference"', html)
        self.assertIn('ts-label', html)
        self.assertIn("F&O stocks only", html)
        self.assertIn("search", html)
        self.assertIn("data-sort", html)
        self.assertIn("Cross-scanner overlap", html)
        self.assertIn("no score or ranking", html)
        self.assertIn("overscroll-behavior:contain", html)
        self.assertNotIn("param_", html)
        self.assertNotIn("lightweight-charts", html)

    def test_chart_handoff_reuses_existing_smart_chart(self):
        mp = (CFG.PROJECT_DIR / "web" / "market-pulse.html").read_text(encoding="utf-8")
        smart = (CFG.PROJECT_DIR / "web" / "smart.html").read_text(encoding="utf-8")
        self.assertIn("window.__pendingLab", mp)
        self.assertIn('location.hash = "#/smart"', mp)
        self.assertIn("window.labShow", mp)
        self.assertIn("data-sym", mp)
        self.assertIn("window.labShow =", smart)
        self.assertIn('id="modal"', smart)
        self.assertNotIn("createChart", mp)


class ObservedFixtureRegressionTest(unittest.TestCase):
    """Regression checks against the real user-supplied 2026-12-17 response.

    The fixture is a static, clearly labelled observed copy (never live data).
    """

    OBSERVED_COUNTS = {
        "breakout_beacon": 178,
        "intraday_boost": 80,
        "top_level_stocks": 25,
        "low_level_stocks": 25,
        "top_gainers": 25,
        "top_losers": 25,
        "high_powered_stocks": 50,
    }
    FNO_SCOPE_COUNTS = {
        "breakout_beacon": 176,
        "intraday_boost": 79,
        "top_level_stocks": 24,
        "low_level_stocks": 23,
        "top_gainers": 25,
        "top_losers": 23,
        "high_powered_stocks": 50,
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.obs = observed_raw()
        self.data = self.obs["data"]
        self.svc, self.calls, _ = make_service(self.tmp.name, self.obs, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_observed_fixture_metadata_counts_raw_duplicates_and_no_param_leak(self):
        meta = self.svc.meta()
        self.assertEqual(meta["data_mode"], "fixture")
        self.assertTrue(meta["demo"])
        self.assertFalse(meta["source"]["is_live"])
        self.assertIn("OBSERVED FIXTURE", meta["source"]["label"])
        self.assertIn("not live", meta["source"]["label"].lower())
        self.assertIsNone(meta["source_timestamp"])
        self.assertEqual(meta["retrieved_at"], "2026-12-17T15:22:00+05:30")
        self.assertIn("did not include a timestamp", meta["source_timestamp_note"])
        self.assertNotIn("param_", json.dumps(meta))

        # 178 breakout rows: 149 unique symbols + 29 duplicate-symbol pairs,
        # all preserved with duplicate warnings; other categories exact.
        dup_warnings = [w for w in meta["warnings"] if w["code"] == "duplicate_symbol"]
        self.assertEqual(len(dup_warnings), 29)
        self.assertEqual(len({w["symbol"] for w in dup_warnings}), 29)

        ov = self.svc.overview()
        views = []
        for cat, expected in self.OBSERVED_COUNTS.items():
            self.assertEqual(len(self.data[cat]), expected)
            self.assertEqual(ov["counts"][cat]["constituent_count"], expected)
            self.assertEqual(ov["counts"][cat]["source_record_count"], expected)
            self.assertEqual(ov["counts"][cat]["filtered_count"], expected)
            view = self.svc.category(cat, {"limit": "2000"})
            self.assertEqual(len(view["records"]), expected)
            self.assertEqual(view["constituent_count"], expected)
            views.append(view)

        bb = self.svc.category("breakout_beacon", {"limit": "2000"})
        syms = [r["symbol"] for r in bb["records"]]
        self.assertEqual(len(syms), 178)
        self.assertEqual(len(set(syms)), 149)
        self.assertEqual(syms.count("VMM"), 2)
        self.assertEqual({r["direction"] for r in bb["records"] if r["symbol"] == "VMM"}, {"BULL", "BEAR"})

        # Raw source keys stay internal only.
        self.assertIn("param_0", self.svc._memory["raw"]["breakout_beacon"][0])
        api_dump = json.dumps([meta, ov] + views)
        self.assertNotIn("param_", api_dump)

    def test_observed_generic_change_pct_formula_exact(self):
        generic = (
            "intraday_boost", "top_level_stocks", "low_level_stocks",
            "top_gainers", "top_losers", "high_powered_stocks",
        )
        for cat in generic:
            view = self.svc.category(cat, {"limit": "2000"})
            by_sym = {r["symbol"]: r for r in view["records"]}
            self.assertEqual(len(by_sym), len(self.data[cat]))
            for raw in self.data[cat]:
                expected = round((raw["param_0"] - raw["param_1"]) / raw["param_1"] * 100, 2)
                self.assertEqual(raw["param_2"], expected, (cat, raw["Symbol"]))
                self.assertEqual(by_sym[raw["Symbol"]]["change_pct"], expected, (cat, raw["Symbol"]))

    def test_observed_breakout_formula_sign_and_abs_sort_tiebreak(self):
        view = self.svc.category("breakout_beacon", {"limit": "2000"})
        self.assertEqual(view["sort"], {"key": "sgn_pct", "direction": "desc"})
        self.assertEqual([f["key"] for f in view["fields"]],
                         ["direction", "symbol", "change_pct", "sgn_pct", "event_time"])
        self.assertEqual([f["label"] for f in view["fields"]],
                         ["SGN", "Symbol", "%", "SGN %", "Time"])
        records = view["records"]
        self.assertEqual(len(records), 178)

        # Abs-sort descending for SGN %, then uppercase symbol ascending ties.
        vals = [r["sgn_pct"] for r in records if r["sgn_pct"] is not None]
        self.assertGreater(len(vals), 0)
        self.assertEqual([abs(v) for v in vals], sorted([abs(v) for v in vals], reverse=True))
        for a, b in zip(records, records[1:]):
            if a["sgn_pct"] is not None and b["sgn_pct"] is not None and abs(a["sgn_pct"]) == abs(b["sgn_pct"]):
                self.assertLessEqual(a["symbol"], b["symbol"])

        # Sign always follows BULL/BEAR; param_0 matches the generic % move.
        generic_p2 = {}
        for cat in ("intraday_boost", "top_level_stocks", "low_level_stocks",
                    "top_gainers", "top_losers", "high_powered_stocks"):
            for row in self.data[cat]:
                generic_p2.setdefault(row["Symbol"], set()).add(row["param_2"])
        overlap_rows = 0
        for row in self.data["breakout_beacon"]:
            self.assertIn(row["param_2"], ("BULL", "BEAR"))
            if row["param_2"] == "BULL":
                self.assertGreaterEqual(row["param_1"], 0)
            else:
                self.assertLessEqual(row["param_1"], 0)
            if row["Symbol"] in generic_p2:
                overlap_rows += 1
                self.assertTrue(
                    any(abs(row["param_0"] - v) < 1e-9 for v in generic_p2[row["Symbol"]]),
                    (row["Symbol"], row["param_0"], generic_p2[row["Symbol"]]),
                )
        self.assertEqual(overlap_rows, 126)

    def test_observed_score_columns_labels_values_and_raw_precision(self):
        expected_labels = {
            "intraday_boost": ["Symbol", "%", "R.Fac"],
            "top_level_stocks": ["Symbol", "%", "Diff"],
            "low_level_stocks": ["Symbol", "%", "Diff"],
            "top_gainers": ["Symbol", "%", "R.Fac"],
            "top_losers": ["Symbol", "%", "R.Fac"],
            "high_powered_stocks": ["Symbol", "%", "T.O."],
        }
        views = {cat: self.svc.category(cat, {"limit": "2000"}) for cat in expected_labels}
        for cat, labels in expected_labels.items():
            self.assertEqual([f["label"] for f in views[cat]["fields"]], labels, cat)

        # Low Level Diff: exact unrounded source value for SAIL, zero preserved.
        low_view = views["low_level_stocks"]
        self.assertEqual(low_view["sort"], {"key": "diff", "direction": "asc"})
        low_diffs = [r["diff"] for r in low_view["records"]]
        self.assertEqual(low_diffs, sorted(low_diffs))
        sail = next(r for r in low_view["records"] if r["symbol"] == "SAIL")
        self.assertEqual(sail["diff"], 0.032560562646529935)
        zero_raw = next(r for r in self.data["low_level_stocks"] if r["param_3"] == 0)
        zero_view = next(r for r in low_view["records"] if r["symbol"] == zero_raw["Symbol"])
        self.assertIsNotNone(zero_view["diff"])
        self.assertEqual(zero_view["diff"], 0)

        # Top Level Diff: source values {0, 0.01, 0.02}, no invented scaling.
        top_view = views["top_level_stocks"]
        self.assertEqual(top_view["sort"], {"key": "diff", "direction": "asc"})
        self.assertEqual({r["diff"] for r in top_view["records"]}, {0, 0.01, 0.02})
        top_by_sym = {r["symbol"]: r for r in top_view["records"]}
        for raw in self.data["top_level_stocks"]:
            self.assertEqual(top_by_sym[raw["Symbol"]]["diff"], raw["param_3"])

        # R.Fac values are source-reported and consistent across categories within 0.01.
        intraday = views["intraday_boost"]
        self.assertEqual(intraday["sort"], {"key": "rfac", "direction": "desc"})
        self.assertEqual([r["rfac"] for r in intraday["records"]],
                         sorted([r["rfac"] for r in intraday["records"]], reverse=True))
        self.assertTrue(all(r["rfac"] > 1 for r in intraday["records"]))
        rfac_by_cat = {}
        for cat in ("intraday_boost", "top_gainers", "top_losers"):
            by_sym = {r["symbol"]: r for r in views[cat]["records"]}
            rfac_by_cat[cat] = {r["Symbol"]: r["param_3"] for r in self.data[cat]}
            for raw in self.data[cat]:
                self.assertEqual(by_sym[raw["Symbol"]]["rfac"], raw["param_3"])
        for other in ("top_gainers", "top_losers"):
            common = set(rfac_by_cat["intraday_boost"]) & set(rfac_by_cat[other])
            self.assertGreater(len(common), 0)
            for sym in common:
                self.assertLessEqual(abs(rfac_by_cat["intraday_boost"][sym] - rfac_by_cat[other][sym]), 0.0101)

        # High Powered T.O.: source turnover values, descending default sort.
        hp = views["high_powered_stocks"]
        self.assertEqual(hp["sort"], {"key": "turnover_cr", "direction": "desc"})
        self.assertEqual(hp["records"][0]["symbol"], "APLAPOLLO")
        self.assertEqual(hp["records"][0]["turnover_cr"], 2329.9)
        self.assertEqual([r["turnover_cr"] for r in hp["records"]],
                         sorted([r["turnover_cr"] for r in hp["records"]], reverse=True))
        hp_by_sym = {r["symbol"]: r for r in hp["records"]}
        for raw in self.data["high_powered_stocks"]:
            self.assertEqual(hp_by_sym[raw["Symbol"]]["turnover_cr"], raw["param_3"])

    def test_observed_fno_scope_counts_and_snapshot_immutability(self):
        fno = CFG.load_fno_universe()
        if len(fno) != 218:
            self.skipTest("existing 218-symbol F&O universe is not available")
        with tempfile.TemporaryDirectory() as d:
            svc, _, _ = make_service(d, self.obs, clock=self.clock, fno=fno)
            all_ov = svc.overview({"scope": "all"})
            raw_before = copy.deepcopy(svc._memory["raw"])
            cats_before = copy.deepcopy(svc._memory["categories"])
            fno_ov = svc.overview({"scope": "fno"})
            self.assertEqual(all_ov["universe"]["fno_universe_count"], 218)
            self.assertEqual(fno_ov["scope_label"], "F&O stocks only")
            for cat, expected in self.OBSERVED_COUNTS.items():
                self.assertEqual(fno_ov["counts"][cat]["constituent_count"], expected, cat)
                self.assertEqual(fno_ov["counts"][cat]["scope_count"], self.FNO_SCOPE_COUNTS[cat], cat)
                self.assertEqual(fno_ov["counts"][cat]["source_record_count"], expected, cat)

            bb = svc.category("breakout_beacon", {"scope": "fno", "limit": "2000"})
            syms = {r["symbol"] for r in bb["records"]}
            self.assertNotIn("LTIM", syms)
            self.assertNotIn("TATAMOTORS", syms)
            self.assertEqual(bb["constituent_count"], 178)
            self.assertEqual(bb["scope_count"], 176)
            self.assertEqual(len(bb["records"]), 176)

            losers = svc.category("top_losers", {"scope": "fno", "limit": "2000"})
            self.assertNotIn("IEX", {r["symbol"] for r in losers["records"]})
            self.assertNotIn("LTIM", {r["symbol"] for r in losers["records"]})
            self.assertEqual(losers["constituent_count"], 25)
            self.assertEqual(losers["scope_count"], 23)

            # Scoped views never mutate the cached snapshot or raw copies.
            self.assertEqual(svc._memory["raw"], raw_before)
            self.assertEqual(svc._memory["categories"], cats_before)

    def test_invalid_values_no_zero_fill_and_no_param_names_in_warnings(self):
        raw = {"top_gainers": [
            {"Symbol": "TCS", "param_0": 100, "param_1": 99, "param_2": "bad", "param_3": 1.5},
            {"Symbol": "INFY", "param_0": 100, "param_1": 0, "param_2": 1.25, "param_3": None},
        ]}
        with tempfile.TemporaryDirectory() as d:
            svc, _, _ = make_service(d, raw, clock=self.clock)
            meta = svc.meta()
            ov = svc.overview()
            view = svc.category("top_gainers")
            by_sym = {r["symbol"]: r for r in view["records"]}
            self.assertIsNone(by_sym["TCS"]["change_pct"])
            self.assertEqual(by_sym["TCS"]["rfac"], 1.5)
            self.assertEqual(by_sym["INFY"]["change_pct"], 1.25)
            self.assertIsNone(by_sym["INFY"]["rfac"])
            self.assertIn("invalid_numeric", {w["code"] for w in view["warnings"]})
            dump = json.dumps([meta, ov, view])
            self.assertNotIn("param_", dump)
            self.assertNotIn("param_", " ".join(w["message"] for w in view["warnings"]))
            self.assertNotIn("param_", " ".join(w["message"] for w in meta["warnings"]))


if __name__ == "__main__":
    unittest.main()
