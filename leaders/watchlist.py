"""Market Leaders watchlist: allocation, pins, ranking reconciliation and session state.

The ranking itself stays in ``sm.feed`` (bullish = displaced above the open,
bearish = displaced below it).  This module only turns that ordered output into
stable 8-slot watchlists:

* pins never move and never leave, even when the stock drops out of the ranking;
* an unpinned incumbent is only replaced by a challenger that has stayed inside
  the allocation for ``stability`` consecutive evaluations and ranks better;
* empty slots are filled at once with the best eligible candidate;
* a new NSE session clears temporary pins and re-picks the watchlist;
* everything is persisted as one small JSON file so a browser reload (or an app
  restart) restores the same watchlist.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
MAX_SLOTS = 8
DEFAULTS = {"bull": 4, "bear": 4, "stability": 2, "persist_pins": False}
SIDES = ("bull", "bear")


def today_ist():
    return datetime.now(IST).date().isoformat()


def _as_int(value, name, lo, hi):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number") from None
    if n < lo or n > hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return n


def _as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


class Watchlist:
    """Thread-safe watchlist state.  Pure enough to unit-test without the feed."""

    def __init__(self, path=None, today=today_ist, clock=time.time):
        self.path = Path(path) if path else None
        self.today = today
        self.clock = clock
        self.lock = threading.RLock()
        self.state = self._blank()
        self.load()

    # ---------- persistence ----------

    @staticmethod
    def _blank():
        return {"session": None, "config": dict(DEFAULTS),
                "slots": {s: [] for s in SIDES}, "streaks": {}, "updated": None}

    def load(self):
        if not self.path or not self.path.exists():
            return self
        try:
            raw = json.loads(self.path.read_text())
        except Exception:
            return self
        with self.lock:
            cfg = dict(DEFAULTS)
            for k in DEFAULTS:
                if k in (raw.get("config") or {}):
                    cfg[k] = raw["config"][k]
            self.state = {
                "session": raw.get("session"),
                "config": self._valid_config(cfg),
                "slots": {s: self._clean_slots((raw.get("slots") or {}).get(s)) for s in SIDES},
                "streaks": {str(k): int(v) for k, v in (raw.get("streaks") or {}).items()
                            if str(k).split(":", 1)[0] in SIDES},
                "updated": raw.get("updated"),
            }
        return self

    def save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(self.state, separators=(",", ":"))
        fd, tmp = tempfile.mkstemp(prefix=".leaders-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            os.replace(tmp, self.path)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    @staticmethod
    def _valid_config(cfg):
        out = dict(DEFAULTS)
        for side in SIDES:
            try:
                out[side] = max(0, min(MAX_SLOTS, int(cfg.get(side, DEFAULTS[side]))))
            except (TypeError, ValueError):
                out[side] = DEFAULTS[side]
        try:
            out["stability"] = max(1, min(6, int(cfg.get("stability", DEFAULTS["stability"]))))
        except (TypeError, ValueError):
            out["stability"] = DEFAULTS["stability"]
        out["persist_pins"] = _as_bool(cfg.get("persist_pins", False))
        if out["bull"] + out["bear"] > MAX_SLOTS:
            out["bear"] = MAX_SLOTS - out["bull"]
        return out

    @staticmethod
    def _clean_slots(slots):
        out, seen = [], set()
        for s in slots or []:
            if not isinstance(s, dict):
                continue
            sym = s.get("sym")
            if sym is not None:
                sym = str(sym).upper()
                if not sym or sym in seen:
                    sym = None
                else:
                    seen.add(sym)
            out.append({"sym": sym, "pinned": bool(s.get("pinned")) and bool(sym)})
        return out

    # ---------- helpers ----------

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.state))

    def _touch(self):
        self.state["updated"] = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="seconds")

    def _pinned(self, side):
        return {s["sym"] for s in self.state["slots"][side] if s["pinned"] and s["sym"]}

    def _all_pinned(self):
        return self._pinned("bull") | self._pinned("bear")

    def _total(self):
        return sum(1 for side in SIDES for s in self.state["slots"][side] if s["sym"])

    # ---------- session ----------

    def roll(self):
        """Clear temporary pins and re-pick on the first evaluation of a new day."""
        day = self.today()
        with self.lock:
            if self.state["session"] == day:
                return False
            self.state["session"] = day
            self.state["streaks"] = {}
            keep_pins = bool(self.state["config"].get("persist_pins"))
            for side in SIDES:
                if keep_pins:
                    self.state["slots"][side] = [s for s in self.state["slots"][side] if s["pinned"] and s["sym"]]
                else:
                    self.state["slots"][side] = []
            self._touch()
            self.save()
            return True

    # ---------- configuration ----------

    def configure(self, bull=None, bear=None, stability=None, persist_pins=None):
        with self.lock:
            cfg = dict(self.state["config"])
            if bull is not None:
                cfg["bull"] = _as_int(bull, "bullish", 0, MAX_SLOTS)
            if bear is not None:
                cfg["bear"] = _as_int(bear, "bearish", 0, MAX_SLOTS)
            if cfg["bull"] + cfg["bear"] > MAX_SLOTS:
                raise ValueError(f"bullish + bearish cannot exceed {MAX_SLOTS} slots")
            if stability is not None:
                cfg["stability"] = _as_int(stability, "stability", 1, 6)
            if persist_pins is not None:
                cfg["persist_pins"] = _as_bool(persist_pins)
            self.state["config"] = cfg
            for side in SIDES:
                self.state["slots"][side] = self._resize(self.state["slots"][side], cfg[side])
            self._cap_total()
            self._touch()
            self.save()
            return cfg

    @staticmethod
    def _resize(slots, n):
        entries = [dict(s) for s in slots if s.get("sym")]
        room = max(0, n - sum(1 for s in entries if s["pinned"]))
        out, kept = [], 0
        for s in entries:
            if s["pinned"]:
                out.append(s)
            elif kept < room:
                out.append(s)
                kept += 1
        while len(out) < n:
            out.append({"sym": None, "pinned": False})
        return out

    def _cap_total(self):
        """Pinned stock always stays; only unpinned slots give way when over eight."""
        while self._total() > MAX_SLOTS:
            side = max(SIDES, key=lambda s: sum(1 for x in self.state["slots"][s] if x["sym"] and not x["pinned"]))
            victim = next((i for i in range(len(self.state["slots"][side]) - 1, -1, -1)
                           if not self.state["slots"][side][i]["pinned"]), None)
            if victim is None:
                break
            self.state["slots"][side].pop(victim)

    # ---------- pins ----------

    def pin(self, sym, pinned=True):
        sym = str(sym or "").upper()
        with self.lock:
            for side in SIDES:
                for slot in self.state["slots"][side]:
                    if slot["sym"] == sym:
                        slot["pinned"] = bool(pinned)
                        self._touch()
                        self.save()
                        return True
            return False

    def unpin_all(self):
        with self.lock:
            for side in SIDES:
                for slot in self.state["slots"][side]:
                    slot["pinned"] = False
            self._touch()
            self.save()

    # ---------- reconciliation ----------

    @staticmethod
    def candidates(rankings):
        """Ordered, deduplicated candidates per side (a symbol can rank on one side only)."""
        used, out = set(), {}
        for side in SIDES:
            rows = []
            for r in rankings.get(side, []) or []:
                sym = str(r.get("sym") or "").upper()
                if not sym or sym in used:
                    continue
                used.add(sym)
                rows.append({**r, "sym": sym, "rank": int(r.get("rank") or len(rows) + 1)})
            out[side] = rows
        return out

    def reconcile(self, rankings):
        """Fold one ranking evaluation into the watchlist.

        ``rankings`` is ``{"bull": [{sym, rank, ...}], "bear": [...]}`` in rank
        order.  Returns the set of symbols that entered or left a slot.
        """
        with self.lock:
            self.roll()
            cand = self.candidates(rankings or {})
            pinned = self._all_pinned()
            before = {s["sym"] for side in SIDES for s in self.state["slots"][side] if s["sym"]}
            placed = set(pinned)
            streak = self.state["streaks"]
            threshold = max(1, int(self.state["config"].get("stability", 2)))

            # A challenger builds a streak only while it actually sits inside its
            # direction's allocation (not merely somewhere in the ranking).
            pools = {}
            for side in SIDES:
                room = max(0, int(self.state["config"][side])
                           - len(self._pinned(side)))
                pools[side] = [r for r in cand[side]
                               if r["sym"] not in pinned and r["sym"] not in placed][:room]
            new_streak = {}
            for side in SIDES:
                for r in pools[side]:
                    key = f"{side}:{r['sym']}"
                    n = int(streak.get(key, 0))
                    if r["sym"] not in before:
                        n += 1
                    new_streak[key] = n

            for side in SIDES:
                self._reconcile_side(side, cand[side], pinned, placed, new_streak, threshold)

            self.state["streaks"] = {k: v for k, v in new_streak.items() if v > 0}
            self._cap_total()
            after = {s["sym"] for side in SIDES for s in self.state["slots"][side] if s["sym"]}
            self._touch()
            self.save()
            return (after - before) | (before - after)

    def _reconcile_side(self, side, candidates, pinned_all, placed, streak, threshold):
        cfg = self.state["config"]
        n = int(cfg[side])
        slots = [dict(s) for s in self.state["slots"][side]]
        pinned_slots = [s for s in slots if s["pinned"] and s["sym"]]
        unpinned = [s for s in slots if not (s["pinned"] and s["sym"])]
        room = max(0, n - len(pinned_slots))

        if not candidates:
            # No ranking at all (cold start or an empty universe): keep pins only.
            out = [{"sym": s["sym"], "pinned": True} for s in pinned_slots]
            out += [{"sym": None, "pinned": False} for _ in range(max(0, n - len(out)))]
            self.state["slots"][side] = out
            return

        cand = [r for r in candidates if r["sym"] not in pinned_all]
        by_sym = {r["sym"]: r for r in cand}
        # Best eligible candidates for the room the pins leave free.
        pool = [r for r in cand if r["sym"] not in placed][:room]
        pool_syms = {r["sym"] for r in pool}
        current = {s["sym"] for s in unpinned if s["sym"]}
        qualified = [r for r in pool if r["sym"] not in current
                     and streak.get(f"{side}:{r['sym']}", 0) >= threshold]
        used = set()

        # Replace only an incumbent outside the pool, and only with a genuinely
        # better challenger that has been stable for `threshold` evaluations.
        replacements = {}
        replaceable = [s for s in unpinned if s["sym"] and s["sym"] not in pool_syms]
        replaceable.sort(key=lambda s: (by_sym.get(s["sym"]) or {}).get("rank", 10 ** 6), reverse=True)
        for slot in replaceable:
            inc = by_sym.get(slot["sym"])
            inc_rank = inc["rank"] if inc else 10 ** 6
            pick = next((r for r in qualified if r["sym"] not in used and r["rank"] < inc_rank), None)
            if pick is None:
                continue
            used.add(pick["sym"])
            replacements[slot["sym"]] = {"sym": pick["sym"], "pinned": False}

        out = []
        for slot in slots:
            if slot["pinned"] and slot["sym"]:
                out.append({"sym": slot["sym"], "pinned": True})
            elif slot["sym"] in replacements:
                out.append(replacements[slot["sym"]])
            elif slot["sym"]:
                out.append({"sym": slot["sym"], "pinned": False})
            else:
                out.append({"sym": None, "pinned": False})

        # Never carry more than the allocation (pins excepted), then fill every
        # empty position at once with the best unused candidate.
        kept, trimmed = [], 0
        for s in out:
            if s["pinned"] or not s["sym"]:
                kept.append(s)
            elif trimmed < room:
                kept.append(s)
                trimmed += 1
        out = kept
        # Pad to the allocation first, then fill every empty position at once
        # with the best unused candidate (an empty slot does not wait for a
        # stability streak).
        while len(out) < n:
            out.append({"sym": None, "pinned": False})
        filled = {s["sym"] for s in out if s["sym"]}
        for s in out:
            if s["sym"] or len(filled) >= n:
                continue
            pick = next((r for r in cand if r["sym"] not in filled and r["sym"] not in placed), None)
            if pick is None:
                break
            s["sym"] = pick["sym"]
            s["pinned"] = False
            filled.add(pick["sym"])

        while len(out) > n and any(not s["pinned"] for s in out):
            for i in range(len(out) - 1, -1, -1):
                if not out[i]["pinned"]:
                    out.pop(i)
                    break
        placed.update(s["sym"] for s in out if s["sym"])
        self.state["slots"][side] = out
