"""Orchestration for the standalone Historical Volatility Analytics layer.

The service only reads the cached bars via ``volatility.data_quality`` (which
uses ``lab.bars.load``) and writes its own cache under ``data/volatility/``.
It does not read or write Smart Money, Leaders or Vishal state.
"""
import threading
import time
from datetime import datetime

import numpy as np
import pandas as pd

from . import config as cfgmod
from . import data_quality as DQ
from . import profile as PF
from . import ranking as RK
from . import store as ST

_LOCK = threading.Lock()
_STATE = {
    "building": False,
    "built": False,
    "built_at": None,
    "error": None,
    "as_of": None,
    "progress": 0,
    "total": 0,
}
_ROWS_CACHE = {"key": None, "rows": None, "as_of": None}


def _cfg(cfg=None):
    return cfg or cfgmod.DEFAULT


def _actions(cfg):
    return DQ.load_actions()


def _calendar(cfg, cutoff=None):
    cal = DQ.market_calendar()
    if cutoff is not None:
        cal = cal[cal <= pd.Timestamp(cutoff)]
    return cal


def _resolve_cutoff(asof=None, cfg=None):
    cfg = _cfg(cfg)
    cal = DQ.market_calendar()
    latest = DQ.latest_completed_session(cal, cap=cfg.as_of_cap)
    if asof:
        try:
            req = pd.Timestamp(str(asof)[:10])
        except Exception:
            req = latest
        if latest is not None and req > latest:
            req = latest
        eligible = cal[cal <= req] if len(cal) else []
        if len(eligible):
            return eligible[-1]
        return req
    return latest


def latest_as_of():
    return _resolve_cutoff(None)


def _universe_hash(syms):
    import hashlib
    return hashlib.sha256(",".join(syms).encode()).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Frame loading / building
# ---------------------------------------------------------------------------

def _frame_is_fresh(frame, cutoff):
    return frame is not None and len(frame) and frame.index[-1] >= cutoff


def ensure_symbol(sym, cfg=None, cutoff=None, need_intraday=True, calendar=None):
    """Return (daily, intraday, meta) for one symbol, building caches if needed."""
    cfg = _cfg(cfg)
    ch = cfg.config_hash()
    sym = str(sym).upper()
    cutoff = pd.Timestamp(cutoff) if cutoff is not None else latest_as_of()
    if cutoff is None:
        return None, None, {"status": "no_calendar"}
    cal = calendar if calendar is not None else _calendar(cfg)
    d = ST.load_frame(sym, "daily", ch)
    i = ST.load_frame(sym, "intraday", ch)
    meta = ST.load_meta(sym, ch) or {}
    need_d = not _frame_is_fresh(d, cutoff)
    need_i = need_intraday and i is None
    if need_d or need_i:
        d2, i2, meta2 = PF.compute_symbol(sym, cfg, cutoff=cutoff, calendar=cal, actions=_actions(cfg))
        if d2 is not None:
            ST.save_frame(sym, "daily", d2, ch)
            d = d2
            meta = meta2 or {}
            ST.save_meta(sym, meta, ch)
        if i2 is not None:
            ST.save_frame(sym, "intraday", i2, ch)
            i = i2
    return d, i, meta


def _latest(frame, cutoff):
    if frame is None or len(frame) == 0:
        return None
    f = frame[frame.index <= pd.Timestamp(cutoff)] if cutoff is not None else frame
    return f.iloc[-1] if len(f) else None


def _sym_summary(sym, d, i, meta, cutoff, cfg):
    """Build a summary row for cross-sectional ranking at cutoff."""
    drow = _latest(d, cutoff)
    irow = _latest(i, cutoff)
    daily_sessions = int(len(d[d.index <= pd.Timestamp(cutoff)])) if d is not None else 0
    if i is not None and len(i):
        ivalid = i[i.index <= pd.Timestamp(cutoff)]
        intraday_sessions = int(ivalid["iv_valid_session"].sum()) if "iv_valid_session" in ivalid else 0
    else:
        intraday_sessions = 0
    deta = drow.to_dict() if drow is not None else {}
    ieta = irow.to_dict() if irow is not None else {}
    return {
        "symbol": sym,
        "close": PF._f(deta.get("close")),
        "daily": deta,
        "intraday": ieta,
        "daily_sessions": daily_sessions,
        "intraday_sessions": intraday_sessions,
        "daily_confidence": cfgmod.confidence_label(daily_sessions, cfg.confidence_thresholds),
        "intraday_confidence": (cfgmod.confidence_label(intraday_sessions, cfg.confidence_thresholds)
                                if intraday_sessions else "none"),
        "meta": meta or {},
    }


def _summary_for_symbol(sym, cfg, cutoff, calendar):
    d, i, meta = ensure_symbol(sym, cfg, cutoff=cutoff, need_intraday=True, calendar=calendar)
    if d is None:
        return None
    return _sym_summary(sym, d, i, meta, cutoff, cfg)


def _all_summaries(cfg, cutoff, calendar, log=None):
    syms = DQ.universe()
    out = []
    for n, sym in enumerate(syms, 1):
        s = _summary_for_symbol(sym, cfg, cutoff, calendar)
        if s is not None:
            out.append(s)
        if log and (n % 25 == 0 or n == len(syms)):
            log(f"volatility: {n}/{len(syms)} symbols")
    return out


# ---------------------------------------------------------------------------
# Full refresh
# ---------------------------------------------------------------------------

def _source_sig(sym):
    try:
        p1 = DQ.DATA / "bars" / "1d" / f"{sym}.pkl"
        p5 = DQ.DATA / "bars" / "5m" / f"{sym}.pkl"
        parts = []
        for p in (p1, p5):
            st = p.stat() if p.exists() else None
            parts.append(f"{p.name}:{st.st_size if st else 0}:{int(st.st_mtime) if st else 0}")
        return "|".join(parts)
    except Exception:
        return ""


def refresh(force=False, intraday=True, log=None, cfg=None):
    """Build/update all per-symbol caches and the coverage report.

    A symbol is skipped when its source files, config hash and cutoff are
    unchanged.  Bumping the config creates a new config directory, so results
    from different definitions never mix.
    """
    cfg = _cfg(cfg)
    ch = cfg.config_hash()
    if _STATE["building"]:
        return {"status": "building"}
    with _LOCK:
        _STATE["building"] = True
        _STATE["error"] = None
    try:
        syms = DQ.universe()
        cal = _calendar(cfg)
        cutoff = DQ.latest_completed_session(cal, cap=cfg.as_of_cap)
        actions = _actions(cfg)
        manifest = ST.load_manifest(ch) or {}
        cov_old = ST.load_coverage(ch) or {}
        src_sig = cov_old.get("_sources") or {}
        same_cutoff = (cutoff is not None
                       and str(manifest.get("as_of")) == cutoff.strftime("%Y-%m-%d"))
        new_cov = {}
        new_src = {}
        built = 0
        skipped = 0
        _STATE["total"] = len(syms)
        _STATE["progress"] = 0
        for n, sym in enumerate(syms, 1):
            _STATE["progress"] = n
            sig = _source_sig(sym)
            new_src[sym] = sig
            d_old = ST.load_frame(sym, "daily", ch)
            i_old = ST.load_frame(sym, "intraday", ch)
            meta = ST.load_meta(sym, ch) or {}
            fresh = (
                not force
                and same_cutoff
                and src_sig.get(sym) == sig
                and _frame_is_fresh(d_old, cutoff)
                and (not intraday or i_old is not None)
            )
            if fresh:
                skipped += 1
                d, i = d_old, i_old
            else:
                d, i, meta = PF.compute_symbol(sym, cfg, cutoff=cutoff, calendar=cal, actions=actions)
                if d is not None:
                    ST.save_frame(sym, "daily", d, ch)
                    ST.save_meta(sym, meta or {}, ch)
                if i is not None:
                    ST.save_frame(sym, "intraday", i, ch)
                built += 1
            # coverage record
            drow = _latest(d, cutoff)
            irow = _latest(i, cutoff)
            daily_sessions = int(len(d)) if d is not None else 0
            intraday_sessions = int(i["iv_valid_session"].sum()) if i is not None and "iv_valid_session" in i else 0
            cov = {
                "symbol": sym,
                "first_daily_date": d.index[0].strftime("%Y-%m-%d") if d is not None and len(d) else None,
                "last_daily_date": d.index[-1].strftime("%Y-%m-%d") if d is not None and len(d) else None,
                "valid_daily_obs": daily_sessions,
                "first_5m_date": i.index[0].strftime("%Y-%m-%d") if i is not None and len(i) else None,
                "last_5m_date": i.index[-1].strftime("%Y-%m-%d") if i is not None and len(i) else None,
                "five_m_sessions": intraday_sessions,
                "daily_confidence": cfgmod.confidence_label(daily_sessions, cfg.confidence_thresholds),
                "intraday_confidence": (cfgmod.confidence_label(intraday_sessions, cfg.confidence_thresholds)
                                        if intraday_sessions else "none"),
                "corporate_action_status": (meta or {}).get("corporate_action_status"),
                "suspect_dates": (meta or {}).get("suspect_dates", []),
                "status": "ok" if d is not None else "unavailable",
                "source_signature": sig,
            }
            new_cov[sym] = cov
            if log and (n % 25 == 0 or n == len(syms)):
                log(f"volatility: {n}/{len(syms)} symbols (built {built}, skipped {skipped})")

        new_cov["_sources"] = new_src
        ST.save_coverage(new_cov, ch)
        manifest = {
            "schema_version": cfg.schema_version,
            "config": cfg.to_dict(),
            "config_hash": ch,
            "as_of": cutoff.strftime("%Y-%m-%d") if cutoff is not None else None,
            "universe": "fno_218",
            "universe_count": len(syms),
            "universe_hash": _universe_hash(syms),
            "built_at": datetime.now(DQ.IST).isoformat(timespec="seconds"),
            "built": built,
            "skipped": skipped,
            "coverage": {k: sum(1 for c in new_cov.values() if isinstance(c, dict) and c.get(k) == v)
                         for k, v in [("daily_confidence", "high"), ("intraday_confidence", "high")]},
        }
        ST.save_manifest(manifest, ch)
        _ROWS_CACHE["key"] = None
        _STATE["built"] = True
        _STATE["built_at"] = manifest["built_at"]
        _STATE["as_of"] = manifest["as_of"]
        return {"status": "ok", "as_of": manifest["as_of"], "built": built, "skipped": skipped,
                "config_hash": ch}
    except Exception as e:
        _STATE["error"] = f"{type(e).__name__}: {e}"
        if log:
            log(f"volatility refresh failed: {_STATE['error']}")
        raise
    finally:
        _STATE["building"] = False


def start(log=None):
    """Background warm-up used by app.py boot.  Never blocks the server."""
    def _run():
        try:
            cfg = _cfg()
            ch = cfg.config_hash()
            manifest = ST.load_manifest(ch) or {}
            cutoff = _resolve_cutoff(None, cfg)
            need = (manifest.get("config_hash") != ch
                    or str(manifest.get("as_of")) != (cutoff.strftime("%Y-%m-%d") if cutoff is not None else None))
            if need:
                refresh(force=False, intraday=True, log=log, cfg=cfg)
            else:
                _STATE["built"] = True
                _STATE["built_at"] = manifest.get("built_at")
                _STATE["as_of"] = manifest.get("as_of")
        except Exception as e:
            _STATE["error"] = f"{type(e).__name__}: {e}"
            if log:
                log(f"volatility warm-up failed: {_STATE['error']}")
    t = threading.Thread(target=_run, daemon=True, name="volatility-refresh")
    t.start()
    return t


def refresh_async(force=False, log=None):
    """Kick off a guarded background refresh (used by the optional API hook)."""
    if _STATE["building"]:
        return {"status": "building", "config_hash": _cfg().config_hash()}
    def _run():
        try:
            refresh(force=bool(force), intraday=True, log=log, cfg=_cfg())
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True, name="volatility-refresh-manual").start()
    return {"status": "started", "config_hash": _cfg().config_hash()}


# ---------------------------------------------------------------------------
# Public API helpers
# ---------------------------------------------------------------------------

def _summaries(cfg, cutoff, calendar, rebuild=False):
    key = (cfg.config_hash(), str(cutoff))
    if not rebuild and _ROWS_CACHE["key"] == key and _ROWS_CACHE["rows"] is not None:
        return _ROWS_CACHE["rows"]
    rows = _all_summaries(cfg, cutoff, calendar)
    _ROWS_CACHE["key"] = key
    _ROWS_CACHE["rows"] = rows
    return rows


def _view_rows(summaries, spec, cfg):
    """Project cached summaries onto the view's metric."""
    metric = spec["metric"]
    kind = spec["kind"]
    out = []
    for s in summaries:
        src = s["intraday"] if metric.startswith("iv_") or metric.startswith("p_iv_") else s["daily"]
        if kind == "percentile":
            # metric is p_rv{lookback}
            base = metric[2:] if metric.startswith("p_") else metric
            value = src.get(metric)
            m = src.get("m_" + base)
            p = value
            conf = cfgmod.confidence_label(m, cfg.confidence_thresholds) if m else "none"
        else:
            value = src.get(metric)
            base = metric
            p = src.get("p_" + metric)
            m = src.get("m_" + metric)
            is_intraday = metric.startswith("iv_")
            if is_intraday:
                conf = s["intraday_confidence"]
            else:
                conf = s["daily_confidence"]
        if value is None or (isinstance(value, float) and not np.isfinite(value)):
            continue
        out.append({
            "symbol": s["symbol"],
            "close": s["close"],
            "value": float(value),
            "p": float(p) if p is not None and np.isfinite(p) else None,
            "m": int(m) if m is not None and np.isfinite(m) else 0,
            "confidence": conf,
            "daily_confidence": s["daily_confidence"],
            "intraday_confidence": s["intraday_confidence"],
            "history_sessions": (s["intraday_sessions"] if metric.startswith("iv_") or metric.startswith("p_iv_")
                                 else s["daily_sessions"]),
            "flags": [],
        })
    return out


def ranking(params=None, cfg=None):
    """Ranking payload for one of the eight independent views."""
    cfg = _cfg(cfg)
    params = params or {}
    view = str(params.get("metric") or params.get("view") or "absolute_rv")
    lookback = params.get("lookback") or None
    try:
        spec = RK.view_spec(view, lookback)
    except ValueError as e:
        return {"error": str(e), "views": RK.VIEWS, "status": "error"}
    min_conf = str(params.get("min_conf") or "none")
    limit = params.get("limit")
    try:
        limit = int(limit) if limit not in (None, "") else None
    except ValueError:
        limit = None
    asof = _resolve_cutoff(params.get("date") or params.get("asof"), cfg)
    if asof is None:
        return {"error": "no completed session in calendar", "status": "error"}
    cal = _calendar(cfg, cutoff=asof)
    ch = cfg.config_hash()
    manifest = ST.load_manifest(ch) or {}
    if not manifest:
        # Trigger a background build, don't block the request.
        if not _STATE["building"]:
            threading.Thread(target=lambda: refresh(log=None, cfg=cfg), daemon=True).start()
        return {"status": "building", "as_of": asof.strftime("%Y-%m-%d"),
                "view": spec["view"], "rows": [], "total": 0, "config_hash": ch,
                "message": "Volatility cache is being built. Reload shortly."}
    # If the cache is older than the requested completed session, return the
    # last built snapshot and refresh in the background rather than mislabel it.
    built_asof = manifest.get("as_of")
    if built_asof and str(built_asof) < asof.strftime("%Y-%m-%d"):
        if not _STATE["building"]:
            threading.Thread(target=lambda: refresh(log=None, cfg=cfg), daemon=True).start()
        return {"status": "building", "as_of": built_asof,
                "requested_as_of": asof.strftime("%Y-%m-%d"),
                "view": spec["view"], "rows": [], "total": 0, "config_hash": ch,
                "message": "Volatility cache is updating to the latest completed session. Reload shortly."}
    summaries = _summaries(cfg, asof, cal)
    rows = _view_rows(summaries, spec, cfg)
    payload = RK.rank_rows(rows, view, lookback=spec["lookback"], min_conf=min_conf,
                           limit=limit, config=cfg)
    payload.update({
        "status": "ok",
        "as_of": asof.strftime("%Y-%m-%d"),
        "config_hash": ch,
        "views": {k: {"label": v["label"], "description": v["description"],
                      "lookbacks": [20, 60, 252] if "{lookback}" in v["metric"] else []}
                  for k, v in RK.VIEWS.items()},
        "confidence_labels": list(cfgmod.CONFIDENCE_ORDER),
    })
    return payload


def profile(sym, asof=None, cfg=None):
    """Full per-symbol profile at the requested completed session."""
    cfg = _cfg(cfg)
    sym = str(sym or "").upper()
    if not sym:
        return {"error": "sym is required", "status": "error"}
    if sym not in set(DQ.universe()):
        return {"error": f"{sym} is not in the 218 F&O universe", "status": "error"}
    cutoff = _resolve_cutoff(asof, cfg)
    if cutoff is None:
        return {"error": "no completed session in calendar", "status": "error"}
    cal = _calendar(cfg, cutoff=cutoff)
    ch = cfg.config_hash()
    d, i, meta = ensure_symbol(sym, cfg, cutoff=_resolve_cutoff(None, cfg), need_intraday=True, calendar=_calendar(cfg))
    if d is None:
        return {"symbol": sym, "status": "unavailable", "reason": (meta or {}).get("status", "no history"),
                "as_of": cutoff.strftime("%Y-%m-%d")}
    payload = PF.profile_payload(
        sym, cfg, cutoff=cutoff, calendar=cal, daily_frame=d, intraday_frame=i, meta=meta)
    # Cross-sectional ranks for the same completed session, computed locally.
    try:
        summaries = _summaries(cfg, cutoff, cal)
        ranks = {}
        for key, view, lb in (("absolute_rv20", "absolute_rv", 20),
                              ("relative_rv20", "relative", 20),
                              ("absolute_rv60", "absolute_rv", 60),
                              ("relative_rv60", "relative", 60)):
            spec = RK.view_spec(view, lb)
            rrows = _view_rows(summaries, spec, cfg)
            rp = RK.rank_rows(rrows, view, lookback=lb, config=cfg)
            hit = next((r for r in rp["rows"] if r["symbol"] == sym), None)
            ranks[key] = ({"rank": hit["rank"], "of": rp["total"], "percentile": hit["percentile"]}
                          if hit else {"rank": None, "of": rp["total"], "percentile": None})
        payload["ranks"] = ranks
    except Exception:
        payload["ranks"] = {}
    payload["config_hash"] = ch
    payload["percentile_window"] = cfg.percentile_window
    return payload


def coverage(params=None, cfg=None):
    cfg = _cfg(cfg)
    cov = ST.load_coverage(cfg.config_hash()) or {}
    rows = [v for k, v in cov.items() if k != "_sources" and isinstance(v, dict)]
    rows.sort(key=lambda r: r["symbol"])
    asof = _resolve_cutoff((params or {}).get("date"), cfg)
    return {
        "status": "ok",
        "count": len(rows),
        "as_of": asof.strftime("%Y-%m-%d") if asof is not None else None,
        "rows": rows,
        "config_hash": cfg.config_hash(),
    }


def meta(cfg=None):
    cfg = _cfg(cfg)
    ch = cfg.config_hash()
    manifest = ST.load_manifest(ch) or {}
    cov = ST.load_coverage(ch) or {}
    rows = [v for k, v in cov.items() if k != "_sources" and isinstance(v, dict)]
    conf = {k: 0 for k in cfgmod.CONFIDENCE_ORDER}
    iconf = {k: 0 for k in cfgmod.CONFIDENCE_ORDER}
    for r in rows:
        conf[r.get("daily_confidence", "none")] = conf.get(r.get("daily_confidence", "none"), 0) + 1
        iconf[r.get("intraday_confidence", "none")] = iconf.get(r.get("intraday_confidence", "none"), 0) + 1
    return {
        "status": "ok" if manifest else ("building" if _STATE["building"] else "not_built"),
        "as_of": manifest.get("as_of") or (latest_as_of().strftime("%Y-%m-%d") if latest_as_of() is not None else None),
        "built_at": manifest.get("built_at"),
        "universe_count": manifest.get("universe_count", len(DQ.universe())),
        "built": manifest.get("built"),
        "skipped": manifest.get("skipped"),
        "config": cfg.to_dict(),
        "config_hash": ch,
        "percentile_window": cfg.percentile_window,
        "min_display_m": cfg.percentile_min_display_m,
        "min_rank_m": cfg.percentile_min_rank_m,
        "high_confidence_m": cfg.percentile_high_confidence_m,
        "confidence_labels": list(cfgmod.CONFIDENCE_ORDER),
        "coverage": {
            "daily_confidence": conf,
            "intraday_confidence": iconf,
            "corporate_action_suspects": sum(1 for r in rows if r.get("suspect_dates")),
        },
        "views": {k: {"label": v["label"], "description": v["description"],
                      "lookbacks": [20, 60, 252] if "{lookback}" in v["metric"] else []}
                  for k, v in RK.VIEWS.items()},
        "building": _STATE["building"],
        "error": _STATE["error"],
        "note": "Standalone volatility analytics; independent of Smart Money / intraday rankings.",
    }


def state():
    return dict(_STATE)
