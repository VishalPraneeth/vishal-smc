"""Source adapters for Market Pulse.

Runtime source modes:
* ``local`` (default): syncs current-session 5m bars on refresh and computes
  scanner rows from local 5m/1d bars via :mod:`market_pulse.local_engine`.
  Clearly labelled non-live local proxies.
* ``fixture``: bundled demo / observed static payloads; clearly labelled demo.
* ``reference``: manual-only TradeFinder reference/calibration fetch.  It is
  never used by the default service and is gated behind an explicit
  ``manual_reference=True`` flag.  It uses the endpoints called by TradeFinder's
  own Market Pulse frontend and the user's own configured API token; no
  scraping or undocumented endpoints are used.

The source frontend sends two credentials with its reference data request:
the user's ``Authorization: Bearer <token>`` session token and a short-lived
``accessToken`` request-integrity header derived from server time.  The
latter is not a replacement for user authentication; we send it only
alongside the user's own bearer token, matching the source frontend.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import struct
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import config as CFG

# Request-integrity key embedded in TradeFinder's public frontend bundle and
# used to derive the short-lived ``accessToken`` header the API expects.
_ACCESS_TOKEN_KEY = "5ACHPKZUZNTWYPSJXNP7IULMACAM6P6Q"
_ACCESS_TOKEN_PERIOD_MS = 30_000


class SourceError(RuntimeError):
    """Raised when the Market Pulse source cannot be loaded or is invalid."""


def load_fixture(path=None):
    p = Path(path or CFG.FIXTURE_PATH)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise SourceError(f"fixture file not found: {p}") from e
    except (OSError, ValueError) as e:
        raise SourceError(f"could not read fixture {p}: {e}") from e
    if not isinstance(raw, dict):
        raise SourceError("fixture root must be a JSON object")
    return raw


def _base32_decode(value):
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    cleaned = str(value or "").strip().upper().replace(" ", "")
    cleaned = cleaned.replace("=", "").replace("-", "")
    bits = "".join(format(alphabet.index(ch), "05b") for ch in cleaned if ch in alphabet)
    if not bits:
        return b""
    return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits) // 8 * 8, 8))


def access_token_for_time(time_ms):
    """Derive the source frontend's 6-digit accessToken for a server time."""
    key = _base32_decode(_ACCESS_TOKEN_KEY)
    if not key:
        return ""
    try:
        epoch_ms = int(float(time_ms))
    except (TypeError, ValueError):
        return ""
    step = epoch_ms // _ACCESS_TOKEN_PERIOD_MS
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return str(code).zfill(6)


def _server_time_url(api_url):
    parts = urlsplit(api_url)
    suffix = "/data/market_pulse"
    path = parts.path if parts.path.endswith(suffix) else "/api_be/data/market_pulse"
    base_path = path[:-len(suffix)]
    return urlunsplit((parts.scheme, parts.netloc, base_path + "/servertime", "", ""))


def _open_json(url, *, headers, timeout, open_fn, label):
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            if status is not None and not (200 <= int(status) < 300):
                raise SourceError(f"Market Pulse {label} returned HTTP {status}")
            body = resp.read()
    except SourceError:
        raise
    except urllib.error.HTTPError as e:
        raise SourceError(f"Market Pulse {label} returned HTTP {e.code}: {e.reason}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SourceError(f"Market Pulse {label} request failed: {e}") from e
    try:
        raw = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (UnicodeDecodeError, ValueError) as e:
        raise SourceError(f"Market Pulse {label} returned invalid JSON") from e
    if not isinstance(raw, dict):
        raise SourceError(f"Market Pulse {label} response root must be a JSON object")
    return raw


def _fetch_server_time_ms(api_url, *, timeout, open_fn):
    raw = _open_json(
        _server_time_url(api_url),
        headers={"Accept": "application/json"},
        timeout=timeout,
        open_fn=open_fn,
        label="source time",
    )
    payload = raw.get("payload")
    value = payload.get("data") if isinstance(payload, dict) and "data" in payload else raw.get("data")
    try:
        server_ms = int(float(str(value)))
    except (TypeError, ValueError):
        server_ms = 0
    if server_ms <= 0:
        raise SourceError("Market Pulse source time response did not include a valid timestamp")
    return server_ms


def fetch_live(api_url=None, token=None, timeout=10.0, opener=None, time_ms=None):
    """Fetch one TradeFinder reference snapshot using the user's own token.

    Kept under the historical name for compatibility; callers should normally
    go through :func:`retrieve` with an explicit manual-reference gate.
    """
    url = api_url or CFG.env_api_url()
    tok = (token if token is not None else CFG.env_token()) or ""
    if not tok:
        raise SourceError("manual TradeFinder reference mode requires MARKET_PULSE_API_TOKEN; no request was made")
    open_fn = opener or urllib.request.urlopen
    server_ms = time_ms
    if server_ms is None:
        server_ms = _fetch_server_time_ms(url, timeout=timeout, open_fn=open_fn)
    access_token = access_token_for_time(server_ms)
    if not access_token:
        raise SourceError("could not build Market Pulse reference request token")
    headers = {
        "Authorization": f"Bearer {tok}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "accessToken": access_token,
        "User-Agent": "market-lab-market-pulse/1.0",
    }
    raw = _open_json(url, headers=headers, timeout=timeout, open_fn=open_fn, label="reference source")
    return raw


def fetch_reference(api_url=None, token=None, timeout=10.0, opener=None, time_ms=None):
    return fetch_live(api_url=api_url, token=token, timeout=timeout, opener=opener, time_ms=time_ms)


def _local_sync_cache_path(data_dir=None, override=None):
    if override:
        return Path(override)
    root = Path(data_dir or CFG.DATA_DIR)
    try:
        if root.resolve() == Path(CFG.DATA_DIR).resolve():
            return CFG.LOCAL_INTRADAY_SYNC_PATH
    except OSError:
        pass
    return root / "market_pulse" / "intraday_sync.pkl"


def retrieve(mode=None, *, fixture_path=None, token=None, api_url=None, timeout=10.0,
             opener=None, time_ms=None, manual_reference=False, data_dir=None, as_of=None,
             sync=False, sync_fn=None, sync_cache_path=None, sync_now=None):
    requested = mode if mode is not None else CFG.env_source_mode()
    raw_mode = str(requested or "").strip().lower()
    if raw_mode not in {"local", "fixture", "demo", "observed",
                        "reference", "live", "tradefinder"}:
        raise SourceError(f"unsupported Market Pulse source mode: {requested}")
    mode = CFG.normalize_mode(raw_mode, default="local")
    if mode == "local":
        from . import bar_sync
        from . import local_engine
        root = Path(data_dir or CFG.DATA_DIR)
        session_bars = None
        sync_summary = None
        extra_warnings = []
        if sync:
            symbols = local_engine.discover_symbols(root)
            cache_path = _local_sync_cache_path(root, sync_cache_path)
            if symbols:
                try:
                    result = bar_sync.sync_latest_5m(
                        symbols,
                        session_date=sync_now,
                        cache_path=cache_path,
                        fetch_fn=sync_fn,
                        now=sync_now,
                    )
                    session_bars = result.pop("bars", None)
                    sync_summary = result
                    if not result.get("ok"):
                        extra_warnings.append({
                            "code": "local_sync_unavailable",
                            "message": result.get("error") or "5m bar sync did not update the current session",
                        })
                    elif result.get("failed"):
                        extra_warnings.append({
                            "code": "local_sync_partial",
                            "message": (
                                f"5m sync updated {result.get('updated', 0)} symbols "
                                f"({result.get('failed', 0)} failed; cached/on-disk bars used where available)"
                            ),
                        })
                except Exception as e:
                    store = bar_sync.load_sync_cache(cache_path)
                    if store:
                        session_bars = store.get("bars")
                        sync_summary = {
                            "ok": False,
                            "error": str(e)[:240],
                            "session_date": store.get("session_date"),
                            "synced_at": store.get("synced_at"),
                            "source": "yahoo_chart_5m",
                            "requested": len(symbols),
                            "updated": 0,
                            "preserved": len(store.get("bars") or {}),
                            "failed": len(symbols),
                        }
                    else:
                        sync_summary = {
                            "ok": False,
                            "error": str(e)[:240],
                            "session_date": None,
                            "synced_at": None,
                            "source": "yahoo_chart_5m",
                            "requested": len(symbols),
                            "updated": 0,
                            "preserved": 0,
                            "failed": len(symbols),
                        }
                    extra_warnings.append({
                        "code": "local_sync_failed",
                        "message": f"5m bar sync failed: {str(e)[:200]}",
                    })
        low_req_as_of = as_of
        if low_req_as_of is None and sync_summary and sync_summary.get("session_date"):
            low_req_as_of = sync_summary.get("session_date")
        return local_engine.build_local_payload(
            as_of=low_req_as_of,
            data_dir=root,
            session_bars=session_bars,
            sync_summary=sync_summary,
            extra_warnings=extra_warnings,
        )
    if mode == "fixture":
        return load_fixture(fixture_path)
    if mode == "reference":
        if not manual_reference:
            raise SourceError(
                "TradeFinder reference mode is manual-only and disabled by default; "
                "use local mode or explicitly enable manual reference access"
            )
        return fetch_live(api_url=api_url, token=token, timeout=timeout, opener=opener, time_ms=time_ms)
    raise SourceError(f"unsupported Market Pulse source mode: {mode}")
