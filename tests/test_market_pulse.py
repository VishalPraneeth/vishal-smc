"""Fixture-based tests for the standalone Market Pulse module.

No test makes an external network request.  All services use a temporary
cache directory and either the bundled demo fixture or an in-memory payload.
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
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from market_pulse import config as CFG
from market_pulse import data_source as DS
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
        snap = self._norm(raw, mode="live")
        self.assertEqual(snap["source_timestamp"], "2026-12-17T09:45:00+05:30")
        self.assertFalse(snap["demo"])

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

    def test_live_mode_without_token_fails_cleanly_without_network(self):
        with tempfile.TemporaryDirectory() as d:
            svc = PulseService(
                cache_path=Path(d) / "cache.json", mode="live", token="",
                clock=self.clock, fno_provider=lambda: sorted(FNO_STUB),
            )
            res = svc.refresh(force=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "failed")
            self.assertIn("MARKET_PULSE_API_TOKEN", res["error"])
            self.assertFalse(res["cached_preserved"])
            meta = svc.meta()
            self.assertEqual(meta["data_mode"], "live")
            self.assertFalse(meta["cache_present"])
            self.assertFalse(meta["demo"])

    def test_stale_cache_never_masks_live_mode(self):
        shared = Path(self.tmp.name) / "shared_cache.json"
        fx = PulseService(
            cache_path=shared, mode="fixture", clock=self.clock,
            fno_provider=lambda: sorted(FNO_STUB),
            retrieve_fn=lambda: copy.deepcopy(self.raw),
        )
        self.assertEqual(fx.overview()["data_mode"], "fixture")
        calls = {"n": 0}

        def live_retrieve():
            calls["n"] += 1
            return {"status": "SUCCESS", "payload": {"data": {"top_gainers": [
                {"Symbol": "TCS", "param_0": 100, "param_1": 99, "param_2": 1.01, "param_3": 2.5}
            ]}}}

        lv = PulseService(
            cache_path=shared, mode="live", token="test-token", clock=self.clock,
            fno_provider=lambda: sorted(FNO_STUB), retrieve_fn=live_retrieve,
        )
        ov = lv.overview()
        self.assertEqual(calls["n"], 1)
        self.assertEqual(ov["data_mode"], "live")
        self.assertFalse(ov["demo"])
        self.assertEqual(ov["counts"]["top_gainers"]["constituent_count"], 1)
        self.assertEqual(lv.category("top_gainers")["records"][0]["symbol"], "TCS")
        self.assertNotEqual(CFG.cache_path_for_mode("live"), CFG.cache_path_for_mode("fixture"))

    def test_existing_fno_universe_reused_when_present(self):
        if not CFG.FNO_META_PATH.exists():
            self.skipTest("F&O metadata file is not present in this checkout")
        syms = CFG.load_fno_universe()
        self.assertEqual(len(syms), 218)
        self.assertIn("RELIANCE", syms)
        self.assertEqual(syms, sorted(syms))


class DataSourceTest(unittest.TestCase):
    def test_local_env_file_configures_live_mode_without_committing_token(self):
        with tempfile.TemporaryDirectory() as d:
            env_file = Path(d) / ".env"
            env_file.write_text(
                "# local live settings\n"
                "MARKET_PULSE_SOURCE=live\n"
                "MARKET_PULSE_API_TOKEN='secret-token'\n"
                "MARKET_PULSE_POLL_SECONDS=30\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=True):
                with mock.patch.object(CFG, "ENV_FILE", env_file):
                    self.assertEqual(CFG.env_source_mode(), "live")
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

    def test_live_requires_token_before_any_request(self):
        called = {"n": 0}

        def opener(*a, **k):
            called["n"] += 1
            raise AssertionError("opener must not be called without token")

        with self.assertRaises(DS.SourceError) as ctx:
            DS.fetch_live(api_url="https://example.invalid/market_pulse", token="", opener=opener)
        self.assertIn("MARKET_PULSE_API_TOKEN", str(ctx.exception))
        self.assertEqual(called["n"], 0)

    def test_live_fetch_builds_request_and_parses_json(self):
        seen = {}

        class Resp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"payload": {"data": {"top_gainers": []}}}).encode()

        def opener(req, timeout=None):
            seen["url"] = req.full_url
            seen["auth"] = req.get_header("Authorization")
            seen["timeout"] = timeout
            return Resp()

        raw = DS.fetch_live(api_url="https://example.invalid/api_be/data/market_pulse",
                            token="secret-token", timeout=3.5, opener=opener)
        self.assertEqual(seen["url"], "https://example.invalid/api_be/data/market_pulse")
        self.assertEqual(seen["auth"], "Bearer secret-token")
        self.assertEqual(seen["timeout"], 3.5)
        self.assertEqual(raw, {"payload": {"data": {"top_gainers": []}}})

    def test_live_http_error_and_invalid_json_raise_source_error(self):
        def http_err(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", None, None)

        with self.assertRaises(DS.SourceError) as ctx:
            DS.fetch_live(api_url="https://example.invalid/x", token="t", opener=http_err)
        self.assertIn("401", str(ctx.exception))

        class BadResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"not-json"

        with self.assertRaises(DS.SourceError):
            DS.fetch_live(api_url="https://example.invalid/x", token="t",
                          opener=lambda req, timeout=None: BadResp())

    def test_live_wrapper_normalizes_as_live_not_demo(self):
        raw = {"status": "SUCCESS", "payload": {"data": {"top_gainers": [
            {"Symbol": "tcs", "param_2": 1.25, "param_3": 99.9}
        ]}}}
        snap = NORM.normalize_response(raw, mode="live", retrieved_at="2026-12-17T10:00:00+05:30")
        self.assertEqual(snap["data_mode"], "live")
        self.assertFalse(snap["demo"])
        self.assertIsNone(snap["source"]["label"])
        self.assertEqual(snap["categories"]["top_gainers"], [{"symbol": "TCS", "change_pct": 1.25, "rfac": 99.9}])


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
