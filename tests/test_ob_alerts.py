"""Order-block alert monitor and notification channel tests.

No network is touched: bars/rankings/detector/clock/notifier are injected and
HTTP transports are replaced with in-memory fakes.
"""
import json
import tempfile
import unittest
import unittest.mock as mock
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from vishal import ob_alerts as OBA
from vishal import notify as N
from vishal.events import EventLog, MemoryNotifier, NullNotifier

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 8)
COLS = ["open", "high", "low", "close", "volume"]


def make_bars(rows, start_h=9, start_m=15):
    idx = [datetime.combine(DAY, time(start_h, start_m), tzinfo=IST) + timedelta(minutes=5 * i)
           for i in range(len(rows))]
    return pd.DataFrame(rows, columns=COLS, index=pd.DatetimeIndex(idx))


def ts_at(i):
    return datetime.combine(DAY, time(9, 15), tzinfo=IST) + timedelta(minutes=5 * i)


def ob_at(formed_idx, direction=1, lo=100.0, hi=102.0):
    return {"dir": direction, "lo": lo, "hi": hi, "time": ts_at(formed_idx - 1) if formed_idx else ts_at(0),
            "formed": ts_at(formed_idx), "type": "BOS"}


class FakeFeed:
    def __init__(self, frames, now):
        self.frames = frames
        self.now = now

    def bars(self, sym, now_ts):
        return self.frames.get(sym), {}

    def clock(self):
        return self.now


def event_sample(etype="OB_TOUCHED"):
    return {
        "event_key": "X:1:1:1:100.0000:102.0000:OB_TOUCHED",
        "event_type": etype,
        "time": 1,
        "symbol": "TEST",
        "direction": "bull",
        "rank": 3,
        "rank_total": 20,
        "ob_dir": "bull",
        "ob_lo": 100.0,
        "ob_hi": 102.0,
        "ob_origin_time": "2026-12-08T09:15:00+05:30",
        "ob_formed_time": "2026-12-08T09:20:00+05:30",
        "candle_time": "2026-12-08T09:30:00+05:30",
        "candle_open": 102.5,
        "candle_high": 103.0,
        "candle_low": 101.5,
        "candle_close": 102.7,
        "ltp": 102.8,
        "from_open": 1.2,
        "disp": 0.6,
    }


class NotifierTest(unittest.TestCase):
    def test_ntfy_payload_and_optional_token(self):
        calls = []

        def transport(url, data, headers, timeout):
            calls.append((url, data, headers, timeout))
            return True

        n = N.NtfyNotifier("my-topic", server="https://ntfy.example/", token="secret",
                           transport=transport)
        n.send(event_sample())
        self.assertEqual(len(calls), 1)
        url, data, headers, _ = calls[0]
        self.assertEqual(url, "https://ntfy.example/my-topic")
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertIn("Order block touched", headers["Title"])
        body = data.decode("utf-8")
        for text in ("OB_TOUCHED", "TEST", "#3", "100.00", "102.00", "101.50", "103.00", "102.70"):
            self.assertIn(text, body)

    def test_telegram_optional_channel(self):
        calls = []

        def transport(url, data, headers, timeout):
            calls.append((url, data, headers, timeout))

        n = N.TelegramNotifier("tok", "42", transport=transport)
        n.send(event_sample())
        url, data, _, _ = calls[0]
        self.assertEqual(url, "https://api.telegram.org/bottok/sendMessage")
        payload = json.loads(data.decode("utf-8"))
        self.assertEqual(payload["chat_id"], "42")
        self.assertIn("OB_TOUCHED", payload["text"])

    def test_channels_are_configured_independently(self):
        self.assertIsInstance(N.build_notifier({}), NullNotifier)
        ntfy = N.build_notifier({"NTFY_TOPIC": "t"})
        self.assertIsInstance(ntfy, N.NtfyNotifier)
        tg = N.build_notifier({"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "42"})
        self.assertIsInstance(tg, N.TelegramNotifier)
        both = N.build_notifier({"NTFY_TOPIC": "t", "TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "42"})
        self.assertIsInstance(both, N.MultiNotifier)
        self.assertEqual({x.name for x in both.notifiers}, {"ntfy", "telegram"})
        only = N.build_notifier({"OB_ALERT_CHANNELS": "ntfy", "NTFY_TOPIC": "t",
                                 "TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "42"})
        self.assertIsInstance(only, N.NtfyNotifier)

    def test_env_file_loading_does_not_override_existing_environment(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / ".env"
            p.write_text("# local\nNTFY_TEST_TOPIC=from-file\nNTFY_TEST_QUOTED='abc'\n")
            old_topic = os.environ.get("NTFY_TEST_TOPIC")
            old_quoted = os.environ.get("NTFY_TEST_QUOTED")
            try:
                os.environ["NTFY_TEST_TOPIC"] = "from-env"
                os.environ.pop("NTFY_TEST_QUOTED", None)
                loaded = N.load_env_file(p)
                self.assertEqual(loaded["NTFY_TEST_TOPIC"], "from-file")
                self.assertEqual(os.environ["NTFY_TEST_TOPIC"], "from-env")
                self.assertEqual(os.environ["NTFY_TEST_QUOTED"], "abc")
            finally:
                if old_topic is None:
                    os.environ.pop("NTFY_TEST_TOPIC", None)
                else:
                    os.environ["NTFY_TEST_TOPIC"] = old_topic
                if old_quoted is None:
                    os.environ.pop("NTFY_TEST_QUOTED", None)
                else:
                    os.environ["NTFY_TEST_QUOTED"] = old_quoted

    def test_multi_notifier_isolates_failures(self):
        class Boom(N.Notifier):
            name = "boom"

            def send(self, event):
                raise RuntimeError("down")

        mem = MemoryNotifier()
        multi = N.MultiNotifier([Boom(), mem])
        multi.send(event_sample())
        self.assertEqual(len(mem.sent), 1)
        self.assertEqual(len(multi.errors), 1)

    def test_event_log_honours_notify_false_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = MemoryNotifier()
            log = EventLog(Path(tmp) / "events.json", mem)
            internal = {**event_sample("OB_FULLY_MITIGATED"), "event_key": "k:full", "notify": False}
            self.assertEqual(len(log.append([internal])), 1)
            self.assertEqual(mem.sent, [])
            visible = {**event_sample(), "event_key": "k:touch", "notify": True}
            self.assertEqual(len(log.append([visible])), 1)
            self.assertEqual(len(log.append([visible])), 0)
            self.assertEqual(len(mem.sent), 1)
            # survives a restart: the same key is still deduplicated
            log2 = EventLog(Path(tmp) / "events.json", MemoryNotifier())
            self.assertEqual(log2.append([visible]), [])


class OBMonitorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.state_path = self.base / "ob_state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, frames, obs, now, rankings=None, market="open", mem=None, event_path=None):
        self.feed = FakeFeed(frames, now)
        self.mem = mem or MemoryNotifier()
        ev_path = event_path or (self.base / "events.json")
        self.log = EventLog(ev_path, self.mem)
        ranks = rankings or {"bull": [], "bear": []}
        self.mon = OBA.OBMonitor(
            state_path=self.state_path,
            event_log=self.log,
            rank_provider=lambda: ranks,
            bars_provider=self.feed.bars,
            ob_detector=lambda sym, df: obs.get(sym, []),
            clock=self.feed.clock,
            market_status=lambda t: market,
            notify_events=("OB_TOUCHED",),
            fetch_per_tick=None,
        )
        return self.mon

    def test_formation_candle_ignored_and_first_touch_once(self):
        rows = [
            (103.0, 104.0, 102.0, 103.0, 1000),      # 09:15 origin
            (102.5, 103.0, 100.5, 102.2, 1000),      # 09:20 formation candle: inside zone -> must be ignored
            (103.0, 103.5, 102.5, 103.0, 1000),      # 09:25 above zone
            (103.0, 103.5, 103.0, 103.2, 1000),      # 09:30 above zone
        ]
        frames = {"TEST": make_bars(rows)}
        obs = {"TEST": [ob_at(1)]}                   # formed on index 1 (09:20)
        ranks = {"bull": [{"sym": "TEST", "rank": 1, "disp": 0.5, "from_open": 1.0, "ltp": 103.2}]}
        now = datetime.combine(DAY, time(9, 35), tzinfo=IST)
        mon = self.build(frames, obs, now, ranks)
        res = mon.tick()
        self.assertEqual(res["events"], [])          # formation candle is not a touch
        st = mon._state["symbols"]["TEST:bull"]["obs"]
        self.assertEqual(len(st), 1)
        self.assertIsNone(next(iter(st.values()))["touched_at"])

        # New bar wicks into [100, 102] -> first touch notification
        rows.append((102.8, 103.0, 101.5, 102.6, 1000))   # 09:35
        frames["TEST"] = make_bars(rows)
        self.feed.now = datetime.combine(DAY, time(9, 40), tzinfo=IST)
        res = mon.tick()
        self.assertEqual(len(res["events"]), 1)
        ev = res["events"][0]
        self.assertEqual(ev["event_type"], "OB_TOUCHED")
        self.assertEqual(ev["symbol"], "TEST")
        self.assertEqual(ev["rank"], 1)
        self.assertEqual(ev["direction"], "bull")
        self.assertEqual(ev["ob_lo"], 100.0)
        self.assertEqual(ev["ob_hi"], 102.0)
        self.assertEqual(ev["candle_low"], 101.5)
        self.assertEqual(ev["candle_high"], 103.0)
        self.assertEqual(ev["candle_close"], 102.6)
        self.assertIn("09:35", ev["candle_time"])
        self.assertEqual(len(self.mem.sent), 1)

        # Replay / remain inside the same zone: no duplicate
        rows.append((102.0, 102.4, 99.5, 101.0, 1000))    # 09:40 inside and full mitigation
        frames["TEST"] = make_bars(rows)
        self.feed.now = datetime.combine(DAY, time(9, 45), tzinfo=IST)
        res = mon.tick()
        self.assertEqual([e["event_type"] for e in res["events"]], ["OB_FULLY_MITIGATED"])
        self.assertFalse(res["events"][0]["notify"])
        self.assertEqual(len(self.mem.sent), 1)
        # internal full mitigation was tracked and logged without notifying
        self.assertTrue(any(r["event_type"] == "OB_FULLY_MITIGATED" and not r["notify"]
                            for r in self.log.rows()))
        self.assertEqual(len(self.mem.sent), 1)
        # replaying the same candle is idempotent
        mon.tick()
        self.assertEqual(len(self.mem.sent), 1)

    def test_partial_full_invalidated_are_distinct(self):
        rows = [
            (103.0, 104.0, 102.5, 103.0, 1000),      # 09:15 formation
            (102.5, 102.8, 101.0, 102.2, 1000),      # 09:20 touch only (low > 100, close > 100)
        ]
        frames = {"TEST": make_bars(rows)}
        obs = {"TEST": [ob_at(0)]}
        ranks = {"bull": [{"sym": "TEST", "rank": 1, "ltp": 102.2, "from_open": 1.0, "disp": 0.5}]}
        now = datetime.combine(DAY, time(9, 25), tzinfo=IST)
        mon = self.build(frames, obs, now, ranks)
        mon.tick()
        st = mon._state["symbols"]["TEST:bull"]["obs"]
        s = next(iter(st.values()))
        self.assertIsNotNone(s["touched_at"])
        self.assertIsNone(s["fully_mitigated_at"])
        self.assertIsNone(s["invalidated_at"])

        rows.append((101.8, 102.0, 99.8, 100.5, 1000))    # reaches lower boundary, close still above
        frames["TEST"] = make_bars(rows)
        self.feed.now = datetime.combine(DAY, time(9, 30), tzinfo=IST)
        mon.tick()
        self.assertIsNotNone(s["fully_mitigated_at"])
        self.assertIsNone(s["invalidated_at"])

        rows.append((100.4, 100.5, 99.0, 99.5, 1000))     # closes below lower boundary
        frames["TEST"] = make_bars(rows)
        self.feed.now = datetime.combine(DAY, time(9, 35), tzinfo=IST)
        mon.tick()
        self.assertIsNotNone(s["invalidated_at"])
        types = [r["event_type"] for r in self.log.rows()]
        self.assertEqual(types, ["OB_TOUCHED", "OB_FULLY_MITIGATED", "OB_INVALIDATED"])
        self.assertEqual([r["notify"] for r in self.log.rows()], [True, False, False])
        self.assertEqual(len(self.mem.sent), 1)

    def test_bear_ob_far_boundary_and_invalidation(self):
        rows = [
            (99.0, 99.5, 98.0, 98.5, 1000),          # formation, bear OB above at [100, 102]
            (98.8, 100.5, 98.7, 100.2, 1000),        # touches zone (high >= 100) but close <= 102
        ]
        frames = {"TEST": make_bars(rows)}
        obs = {"TEST": [ob_at(0, direction=-1, lo=100.0, hi=102.0)]}
        ranks = {"bear": [{"sym": "TEST", "rank": 2, "ltp": 100.2, "from_open": -1.0, "disp": 0.5}]}
        now = datetime.combine(DAY, time(9, 25), tzinfo=IST)
        mon = self.build(frames, obs, now, ranks)
        res = mon.tick()
        self.assertEqual([e["event_type"] for e in res["events"]], ["OB_TOUCHED"])
        self.assertEqual(res["events"][0]["direction"], "bear")
        self.assertEqual(res["events"][0]["ob_dir"], "bear")
        s = next(iter(mon._state["symbols"]["TEST:bear"]["obs"].values()))
        self.assertIsNone(s["fully_mitigated_at"])   # high 100.5 < upper boundary 102
        self.assertIsNone(s["invalidated_at"])

        rows.append((100.2, 102.3, 100.0, 102.2, 1000))  # reaches hi, closes > hi
        frames["TEST"] = make_bars(rows)
        self.feed.now = datetime.combine(DAY, time(9, 30), tzinfo=IST)
        mon.tick()
        self.assertIsNotNone(s["fully_mitigated_at"])
        self.assertIsNotNone(s["invalidated_at"])
        self.assertEqual(len(self.mem.sent), 1)

    def test_gap_through_zone_counts_as_touch_full_and_invalidated(self):
        rows = [
            (103.0, 104.0, 102.5, 103.0, 1000),      # 09:15 formation
            (98.0, 99.0, 97.0, 98.0, 1000),          # 09:20 gap below entire [100, 102]
        ]
        frames = {"TEST": make_bars(rows)}
        obs = {"TEST": [ob_at(0)]}
        ranks = {"bull": [{"sym": "TEST", "rank": 1, "ltp": 98.0, "from_open": 0.5, "disp": 0.2}]}
        now = datetime.combine(DAY, time(9, 25), tzinfo=IST)
        mon = self.build(frames, obs, now, ranks)
        res = mon.tick()
        self.assertEqual([e["event_type"] for e in res["events"]],
                         ["OB_TOUCHED", "OB_FULLY_MITIGATED", "OB_INVALIDATED"])
        self.assertEqual([e["notify"] for e in res["events"]], [True, False, False])
        ev = res["events"][0]
        self.assertEqual(ev["candle_low"], 97.0)
        s = next(iter(mon._state["symbols"]["TEST:bull"]["obs"].values()))
        self.assertIsNotNone(s["touched_at"])
        self.assertIsNotNone(s["fully_mitigated_at"])
        self.assertIsNotNone(s["invalidated_at"])
        self.assertEqual(len(self.mem.sent), 1)

    def test_direction_alignment_rank_snapshot_and_rank_change(self):
        bull_rows = [
            (103.0, 104.0, 102.5, 103.0, 1000),      # formation
            (103.0, 103.5, 101.5, 102.8, 1000),      # touches bull OB [100, 102]
        ]
        bear_rows = [
            (99.0, 99.5, 98.0, 98.5, 1000),
            (98.8, 100.5, 98.7, 99.0, 1000),         # touches bear OB [100, 102]
        ]
        frames = {"BULL1": make_bars(bull_rows), "BEAR1": make_bars(bear_rows)}
        # Both symbols expose both directions; only aligned OBs are eligible.
        obs = {
            "BULL1": [ob_at(0, direction=1), ob_at(0, direction=-1)],
            "BEAR1": [ob_at(0, direction=1), ob_at(0, direction=-1)],
        }
        ranks = {
            "bull": [{"sym": "BULL1", "rank": 3, "ltp": 102.8, "from_open": 1.2, "disp": 0.6}],
            "bear": [{"sym": "BEAR1", "rank": 7, "ltp": 99.0, "from_open": -0.8, "disp": 0.4}],
        }
        now = datetime.combine(DAY, time(9, 25), tzinfo=IST)
        mon = self.build(frames, obs, now, ranks)
        res = mon.tick()
        self.assertEqual(len(res["events"]), 2)
        by_sym = {e["symbol"]: e for e in res["events"]}
        self.assertEqual(by_sym["BULL1"]["direction"], "bull")
        self.assertEqual(by_sym["BULL1"]["ob_dir"], "bull")
        self.assertEqual(by_sym["BULL1"]["rank"], 3)
        self.assertEqual(by_sym["BULL1"]["rank_total"], 1)
        self.assertEqual(by_sym["BEAR1"]["direction"], "bear")
        self.assertEqual(by_sym["BEAR1"]["ob_dir"], "bear")
        self.assertEqual(by_sym["BEAR1"]["rank"], 7)
        # unaligned OBs were never tracked
        self.assertNotIn("BULL1:bear", mon._state["symbols"])
        self.assertNotIn("BEAR1:bull", mon._state["symbols"])

        # Rank changes later: stored event keeps the snapshot at touch time
        ranks["bull"][0]["rank"] = 12
        frames["BULL1"] = make_bars(bull_rows + [(102.8, 103.0, 101.8, 102.4, 1000)])
        self.feed.now = datetime.combine(DAY, time(9, 30), tzinfo=IST)
        mon.tick()
        rows = self.log.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(next(r for r in rows if r["symbol"] == "BULL1")["rank"], 3)
        self.assertEqual(len(self.mem.sent), 2)      # no second alert on re-entry

    def test_state_and_event_log_survive_restart(self):
        rows = [
            (103.0, 104.0, 102.5, 103.0, 1000),
            (103.0, 103.5, 101.5, 102.8, 1000),
        ]
        frames = {"TEST": make_bars(rows)}
        obs = {"TEST": [ob_at(0)]}
        ranks = {"bull": [{"sym": "TEST", "rank": 1, "ltp": 102.8, "from_open": 1.0, "disp": 0.5}]}
        now = datetime.combine(DAY, time(9, 25), tzinfo=IST)
        mon1 = self.build(frames, obs, now, ranks)
        mon1.tick()
        self.assertEqual(len(self.mem.sent), 1)

        # New process: same state path, same event log path, fresh notifier.
        mem2 = MemoryNotifier()
        mon2 = self.build(frames, obs, now, ranks, mem=mem2)
        self.assertTrue(Path(self.state_path).exists())
        res = mon2.tick()
        self.assertEqual(res["events"], [])
        self.assertEqual(mem2.sent, [])
        # Even a new candle touching the same OB cannot re-notify.
        rows.append((102.6, 102.9, 100.5, 101.0, 1000))
        frames["TEST"] = make_bars(rows)
        self.feed.now = datetime.combine(DAY, time(9, 30), tzinfo=IST)
        res = mon2.tick()
        self.assertEqual(res["events"], [])
        self.assertEqual(mem2.sent, [])

    def test_closed_market_does_no_work(self):
        called = []

        def bars(sym, now_ts):
            called.append(sym)
            return make_bars([(1, 1, 1, 1, 1)]), {}

        mon = OBA.OBMonitor(
            state_path=self.state_path,
            event_log=EventLog(self.base / "events.json", MemoryNotifier()),
            rank_provider=lambda: {"bull": [{"sym": "TEST", "rank": 1}], "bear": []},
            bars_provider=bars,
            ob_detector=lambda sym, df: [ob_at(0)],
            clock=lambda: datetime.combine(DAY, time(16, 0), tzinfo=IST),
            market_status=lambda t: "closed",
        )
        res = mon.tick()
        self.assertEqual(res["status"], "closed")
        self.assertEqual(called, [])
        self.assertEqual(mon._state["symbols"], {})

    def test_detector_uses_existing_structure_and_smc_order_blocks(self):
        mon = OBA.OBMonitor(
            state_path=self.state_path,
            event_log=EventLog(self.base / "events.json", MemoryNotifier()),
        )
        df = make_bars([(100 + i * 0.1, 100.2 + i * 0.1, 99.9 + i * 0.1, 100.1 + i * 0.1, 1000)
                        for i in range(40)])
        fake_events = pd.DataFrame([{"time": df.index[-1], "type": "BOS", "dir": "bull", "level": 100.0}])
        fake_analysis = {"df": df, "events": fake_events}
        with mock.patch.object(OBA.ST, "analyse", return_value=fake_analysis) as ana, \
                mock.patch.object(OBA.smc, "order_blocks", return_value=[{"dir": 1}]) as obs:
            out = mon._detect_obs("TEST", df)
        self.assertEqual(out, [{"dir": 1}])
        ana.assert_called_once_with(df)
        obs.assert_called_once_with(df, fake_events)


if __name__ == "__main__":
    unittest.main()
