"""Service orchestration for the standalone Market Pulse module."""
from __future__ import annotations

import threading
from datetime import datetime
from zoneinfo import ZoneInfo

from . import SCHEMA_VERSION
from . import cache as CACHE
from . import config as CFG
from . import data_source as DS
from . import normalizer as NORM
from . import scanners as SC
from . import schemas as SCHEMA
from . import validation as V
from .scanners import InvalidQuery, PulseError, UnknownCategory
from .validation import ResponseValidationError

IST = ZoneInfo("Asia/Kolkata")


def _default_clock():
    return datetime.now(IST)


def _aware(dt):
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def _parse_int(value, default, minimum=0, maximum=None, name="value"):
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        raise InvalidQuery(f"{name} must be an integer")
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        raise InvalidQuery(f"{name} must be an integer")
    if n < minimum:
        raise InvalidQuery(f"{name} must be >= {minimum}")
    if maximum is not None and n > maximum:
        n = maximum
    return n


class PulseService:
    """Owns source retrieval, cache state and query views for one configuration."""

    def __init__(self, *, cache_path=None, fixture_path=None, mode=None, token=None,
                 api_url=None, timeout=10.0, poll_interval=None, stale_after=None,
                 clock=None, retrieve_fn=None, fno_provider=None, cache=None,
                 manual_reference=False, data_dir=None, as_of=None,
                 bar_sync=None, bar_sync_fn=None, bar_sync_cache_path=None):
        self.mode = CFG.normalize_mode(mode or CFG.env_source_mode(), default="local")
        if self.mode not in CFG.MODES:
            self.mode = "local"
        self.fixture_path = fixture_path or CFG.FIXTURE_PATH
        self.token = token
        self.api_url = api_url or CFG.env_api_url()
        self.timeout = timeout
        self.manual_reference = bool(manual_reference)
        self.data_dir = data_dir
        self.as_of = as_of
        self.bar_sync = bar_sync
        self.bar_sync_fn = bar_sync_fn
        self.bar_sync_cache_path = bar_sync_cache_path
        self.poll_interval = float(poll_interval if poll_interval is not None else CFG.poll_interval_seconds())
        self.stale_after = float(stale_after if stale_after is not None else CFG.stale_after_seconds())
        self.clock = clock or _default_clock
        self.cache = cache or CACHE.PulseCache(cache_path or CFG.cache_path_for_mode(self.mode))
        self._retrieve_fn = retrieve_fn or self._default_retrieve
        self._fno_provider = fno_provider or CFG.load_fno_universe
        self._fno = None
        self._memory = None
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._state = {
            "last_attempt_at": None,
            "last_refresh_ok": None,
            "last_error": None,
            "last_status": "idle",
        }

    def _default_retrieve(self):
        sync = False
        if self.mode == "local":
            if self.bar_sync is not None:
                sync = bool(self.bar_sync)
            else:
                # Production default (no custom data_dir/as_of) syncs current
                # 5m bars before computing.  Explicit data_dir/as_of is used by
                # offline/synthetic runs and cached deterministic queries.
                sync = self.as_of is None and self.data_dir is None
        return DS.retrieve(
            self.mode,
            fixture_path=self.fixture_path,
            token=self.token,
            api_url=self.api_url,
            timeout=self.timeout,
            manual_reference=self.manual_reference,
            data_dir=self.data_dir,
            as_of=self.as_of,
            sync=sync,
            sync_fn=self.bar_sync_fn,
            sync_cache_path=self.bar_sync_cache_path,
            sync_now=self._now() if sync else None,
        )

    def _now(self):
        return _aware(self.clock())

    def _fno_set(self):
        if self._fno is None:
            try:
                syms = self._fno_provider() or []
            except Exception:
                syms = []
            self._fno = {str(s).strip().upper() for s in syms if str(s).strip()}
        return self._fno

    # ------------------------------------------------------------------ cache

    def _load_cache_locked(self):
        if self._memory is not None:
            return self._memory
        snap = self._cache_load_matching_mode()
        if snap is not None:
            # Normalize structural shape defensively for older/hand-edited caches.
            cats = snap.get("categories")
            if not isinstance(cats, dict):
                return None
            for cat in CFG.CATEGORIES:
                if not isinstance(cats.get(cat), list):
                    cats[cat] = []
            self._memory = snap
        return self._memory

    def _cache_load_matching_mode(self):
        snap = self.cache.load()
        if snap is not None:
            cached_mode = snap.get("data_mode")
            if cached_mode not in (None, self.mode):
                return None
        return snap

    def _get_snapshot(self):
        with self._lock:
            snap = self._load_cache_locked()
        if snap is not None:
            return snap
        res = self._refresh_impl(force=True, block=True)
        with self._lock:
            snap = self._load_cache_locked()
        if snap is None:
            raise DS.SourceError(res.get("error") or "Market Pulse data is unavailable")
        return snap

    def _freshness(self, snapshot, now=None):
        now = _aware(now or self._now())
        retrieved = V.parse_timestamp(snapshot.get("retrieved_at"))
        age = None
        if retrieved is not None:
            age = max(0.0, (now - retrieved).total_seconds())
        stale = False
        reason = None
        is_local = snapshot.get("data_mode") == "local"
        local_synced_present = False
        if age is None:
            stale, reason = True, "missing_retrieval_timestamp"
        elif age > self.stale_after:
            stale, reason = True, "cache_age"
        if not stale and is_local:
            synced = V.parse_timestamp(snapshot.get("local_synced_at"))
            if synced is not None:
                local_synced_present = True
                sync_age = max(0.0, (now - synced).total_seconds())
                if sync_age > self.stale_after:
                    stale, reason = True, "local_sync_age"
                else:
                    as_of = snapshot.get("local_as_of")
                    if as_of and str(as_of) != now.date().isoformat():
                        stale, reason = True, "stale_session_date"
            else:
                src = V.parse_timestamp(snapshot.get("source_timestamp"))
                if src is not None and (now - src).total_seconds() > self.stale_after:
                    stale, reason = True, "source_timestamp_age"
        elif not stale and not local_synced_present:
            src = V.parse_timestamp(snapshot.get("source_timestamp"))
            if src is not None and (now - src).total_seconds() > self.stale_after:
                stale, reason = True, "source_timestamp_age"
        return {
            "retrieved_at": snapshot.get("retrieved_at"),
            "source_timestamp": snapshot.get("source_timestamp"),
            "source_timestamp_note": snapshot.get("source_timestamp_note"),
            "cache_age_seconds": round(age, 1) if age is not None else None,
            "stale": stale,
            "stale_reason": reason,
            "stale_after_seconds": self.stale_after,
            "poll_interval_seconds": self.poll_interval,
            "data_mode": snapshot.get("data_mode", self.mode),
            "demo": bool(snapshot.get("demo", snapshot.get("data_mode") == "fixture")),
        }

    def _is_fresh(self, snapshot, now=None):
        fr = self._freshness(snapshot, now)
        return not fr["stale"] and fr["stale_reason"] != "missing_retrieval_timestamp"

    # ---------------------------------------------------------------- refresh

    def _refresh_summary(self, ok, status, snapshot=None, error=None, message=None):
        out = {"ok": bool(ok), "status": status}
        if error:
            out["error"] = error
        if message:
            out["message"] = message
        if snapshot:
            fr = self._freshness(snapshot, self._now())
            out.update({
                "data_mode": fr["data_mode"],
                "source_timestamp": fr["source_timestamp"],
                "retrieved_at": fr["retrieved_at"],
                "cache_age_seconds": fr["cache_age_seconds"],
                "stale": fr["stale"],
                "cached_preserved": bool(snapshot) if not ok else False,
                "constituent_counts": {
                    cat: len(snapshot.get("categories", {}).get(cat, [])) for cat in CFG.CATEGORIES
                },
            })
        else:
            out.update({
                "data_mode": None,
                "source_timestamp": None,
                "retrieved_at": None,
                "cache_age_seconds": None,
                "stale": None,
                "cached_preserved": False,
                "constituent_counts": {cat: 0 for cat in CFG.CATEGORIES},
            })
        return out

    def _refresh_impl(self, force=False, block=False):
        now = self._now()
        if self.mode == "reference" and (not self.manual_reference or not force):
            with self._lock:
                cached = self._load_cache_locked()
            if not self.manual_reference:
                error = "TradeFinder reference mode is manual-only; explicit manual_reference=True is required"
                message = "reference mode disabled for automatic refresh; no request was made"
            else:
                error = "TradeFinder reference mode is manual-only; automatic refresh is disabled"
                message = "reference mode was not contacted by a non-forced refresh"
            return self._refresh_summary(
                False, "manual_only", cached, error=error, message=message,
            )
        if not force:
            with self._lock:
                snap = self._load_cache_locked()
            if snap is not None and self._is_fresh(snap, now):
                return self._refresh_summary(True, "fresh", snap,
                                             message="cache is still fresh; source not contacted")
        acquired = self._refresh_lock.acquire(blocking=block)
        if not acquired:
            with self._lock:
                snap = self._memory
            return self._refresh_summary(False, "busy", snap,
                                         error="a Market Pulse refresh is already in progress",
                                         message="refresh skipped to avoid overlapping source requests")
        try:
            if block:
                # A concurrent initial GET may have completed while we waited.
                with self._lock:
                    existing = self._load_cache_locked()
                if existing is not None:
                    return self._refresh_summary(True, "fresh", existing,
                                                 message="another request populated the cache")
            attempt = self._now()
            with self._lock:
                self._state["last_attempt_at"] = attempt.isoformat(timespec="seconds")
                self._state["last_status"] = "refreshing"
            try:
                raw = self._retrieve_fn()
                retrieved_at = self._now().isoformat(timespec="seconds")
                source_info = {
                    "endpoint_configured": bool(self.api_url) and self.mode == "reference",
                    "reference_manual_only": self.mode == "reference",
                }
                snapshot = NORM.normalize_response(
                    raw, mode=self.mode, retrieved_at=retrieved_at, source_info=source_info
                )
                # Only successful, validated responses update the cache.
                try:
                    self.cache.save(snapshot)
                except OSError as e:
                    snapshot.setdefault("warnings", []).append(
                        V.warning("cache_write_failed", f"could not persist Market Pulse cache: {e}")
                    )
                with self._lock:
                    self._memory = snapshot
                    self._state.update({
                        "last_refresh_ok": True,
                        "last_error": None,
                        "last_status": "refreshed",
                    })
                return self._refresh_summary(True, "refreshed", snapshot)
            except Exception as e:
                with self._lock:
                    if self._memory is None:
                        self._memory = self._cache_load_matching_mode()
                    self._state.update({
                        "last_refresh_ok": False,
                        "last_error": str(e),
                        "last_status": "failed",
                    })
                    cached = self._memory
                msg = None
                if cached is not None:
                    msg = "refresh failed; last successful cached response preserved"
                return self._refresh_summary(False, "failed", cached, error=str(e), message=msg)
        finally:
            self._refresh_lock.release()

    def refresh(self, force=True):
        return self._refresh_impl(force=force, block=False)

    # -------------------------------------------------------------------- meta

    def meta(self):
        now = self._now()
        snap = None
        initial_error = None
        with self._lock:
            snap = self._load_cache_locked()
        if snap is None:
            try:
                snap = self._get_snapshot()
            except Exception as e:
                initial_error = str(e)
        with self._lock:
            state = dict(self._state)
            if snap is None:
                state["last_error"] = state.get("last_error") or initial_error

        if snap is not None:
            fresh = self._freshness(snap, now)
            source = dict(snap.get("source") or {})
            warnings = list(snap.get("warnings") or [])
        else:
            if self.mode == "local":
                no_data_source = {
                    "name": CFG.LOCAL_SOURCE_NAME,
                    "page": None,
                    "mode": self.mode,
                    "is_live": False,
                    "label": CFG.LOCAL_DATA_LABEL,
                    "note": CFG.LOCAL_DATA_NOTE,
                }
            elif self.mode == "reference":
                no_data_source = {
                    "name": CFG.SOURCE_NAME,
                    "page": CFG.SOURCE_PAGE,
                    "mode": self.mode,
                    "is_live": True,
                    "label": CFG.REFERENCE_LABEL,
                    "note": CFG.REFERENCE_NOTE,
                }
            else:
                no_data_source = {
                    "name": CFG.SOURCE_NAME,
                    "page": CFG.SOURCE_PAGE,
                    "mode": self.mode,
                    "is_live": False,
                    "label": "DEMO FIXTURE - synthetic sample, not live TradeFinder data",
                    "note": "Fixture mode only; not live market data.",
                }
            source = no_data_source
            warnings = [V.warning("no_data", initial_error or "no successful Market Pulse response is cached")]
            fresh = {
                "retrieved_at": None,
                "source_timestamp": None,
                "source_timestamp_note": None,
                "cache_age_seconds": None,
                "stale": True,
                "stale_reason": "no_data",
                "stale_after_seconds": self.stale_after,
                "poll_interval_seconds": self.poll_interval,
                "data_mode": self.mode,
                "demo": self.mode == "fixture",
            }
        state["refresh_in_progress"] = self._refresh_lock.locked()
        return {
            "module": "market_pulse",
            "schema_version": SCHEMA_VERSION,
            "data_mode": fresh["data_mode"],
            "demo": fresh["demo"],
            "source": source,
            "source_timestamp": fresh["source_timestamp"],
            "source_timestamp_note": fresh["source_timestamp_note"],
            "retrieved_at": fresh["retrieved_at"],
            "cache_age_seconds": fresh["cache_age_seconds"],
            "stale": fresh["stale"],
            "stale_reason": fresh["stale_reason"],
            "stale_after_seconds": fresh["stale_after_seconds"],
            "poll_interval_seconds": fresh["poll_interval_seconds"],
            "cache_present": snap is not None,
            "refresh_in_progress": state["refresh_in_progress"],
            "cache_state": state,
            "local_as_of": (snap or {}).get("local_as_of"),
            "local_sync": (snap or {}).get("local_sync"),
            "categories": CFG.meta_categories(),
            "verified_fields": CFG.verified_fields_meta(),
            "hidden_fields": CFG.HIDDEN_FIELDS,
            "warnings": warnings,
        }

    # ---------------------------------------------------------------- overview

    def overview(self, params=None):
        params = params or {}
        scope = SC.normalize_scope(params.get("scope", "all"))
        snap = self._get_snapshot()
        fno = self._fno_set()
        fresh = self._freshness(snap, self._now())
        counts = {}
        cats = []
        for cat in CFG.CATEGORIES:
            c, _ = SC.category_counts(snap, cat, scope=scope, q="", fno_symbols=fno)
            item = {"id": cat, "label": CFG.CATEGORY_LABELS[cat], **c}
            counts[cat] = item
            cats.append({
                "id": cat,
                "label": CFG.CATEGORY_LABELS[cat],
                "note": CFG.CATEGORY_NOTES[cat],
                "fields": CFG.field_definitions(cat),
                **c,
            })
        ov = SC.overlap(snap, scope=scope, fno_symbols=fno)
        universe = SC.universe_stats(snap, scope=scope, fno_symbols=fno)
        return {
            "module": "market_pulse",
            "schema_version": SCHEMA_VERSION,
            "data_mode": fresh["data_mode"],
            "demo": fresh["demo"],
            "source": snap.get("source") or {},
            "source_timestamp": fresh["source_timestamp"],
            "source_timestamp_note": fresh["source_timestamp_note"],
            "retrieved_at": fresh["retrieved_at"],
            "cache_age_seconds": fresh["cache_age_seconds"],
            "stale": fresh["stale"],
            "stale_reason": fresh["stale_reason"],
            "stale_after_seconds": fresh["stale_after_seconds"],
            "poll_interval_seconds": fresh["poll_interval_seconds"],
            "local_as_of": snap.get("local_as_of"),
            "local_sync": snap.get("local_sync"),
            "scope": scope,
            "scope_label": CFG.SCOPE_LABELS[scope],
            "universe": universe,
            "counts": counts,
            "categories": cats,
            "overlap": ov,
            "warnings": list(snap.get("warnings") or []),
        }

    # ---------------------------------------------------------------- category

    def category(self, category, params=None):
        params = params or {}
        cat = (category or "").strip().lower()
        if cat not in CFG.CATEGORIES:
            raise UnknownCategory(f"unknown Market Pulse category: {category}")
        scope = SC.normalize_scope(params.get("scope", "all"))
        q = params.get("q", "") or ""
        sort = params.get("sort") or None
        direction = params.get("dir", params.get("direction")) or None
        limit = _parse_int(params.get("limit"), 500, minimum=1, maximum=2000, name="limit")
        offset = _parse_int(params.get("offset"), 0, minimum=0, name="offset")
        snap = self._get_snapshot()
        fno = self._fno_set()
        view = SC.category_view(
            snap, cat, scope=scope, q=q, sort=sort, direction=direction,
            limit=limit, offset=offset, fno_symbols=fno,
        )
        fresh = self._freshness(snap, self._now())
        records = [SCHEMA.public_record(cat, r) for r in view.pop("records")]
        return {
            "module": "market_pulse",
            "schema_version": SCHEMA_VERSION,
            "data_mode": fresh["data_mode"],
            "demo": fresh["demo"],
            "source": snap.get("source") or {},
            "source_timestamp": fresh["source_timestamp"],
            "source_timestamp_note": fresh["source_timestamp_note"],
            "retrieved_at": fresh["retrieved_at"],
            "cache_age_seconds": fresh["cache_age_seconds"],
            "stale": fresh["stale"],
            "stale_reason": fresh["stale_reason"],
            "stale_after_seconds": fresh["stale_after_seconds"],
            "poll_interval_seconds": fresh["poll_interval_seconds"],
            "local_as_of": snap.get("local_as_of"),
            "local_sync": snap.get("local_sync"),
            "category": cat,
            "note": CFG.CATEGORY_NOTES[cat],
            **view,
            "records": records,
            "warnings": SCHEMA.category_warnings(snap, cat),
        }


_DEFAULT = None
_DEFAULT_LOCK = threading.Lock()


def default_service():
    global _DEFAULT
    if _DEFAULT is None:
        with _DEFAULT_LOCK:
            if _DEFAULT is None:
                _DEFAULT = PulseService()
    return _DEFAULT


def meta():
    return default_service().meta()


def overview(params=None):
    return default_service().overview(params)


def category(category_name, params=None):
    return default_service().category(category_name, params)


def refresh(force=True):
    return default_service().refresh(force=force)
