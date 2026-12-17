"""Source adapters for Market Pulse.

Fixture mode is the default and is clearly labelled as demo data.  Live mode
uses the endpoint called by TradeFinder's own Market Pulse frontend and only
when an explicit API token is configured; no scraping or undocumented
endpoints are used.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

from . import config as CFG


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


def fetch_live(api_url=None, token=None, timeout=10.0, opener=None):
    url = api_url or CFG.env_api_url()
    tok = (token if token is not None else CFG.env_token()) or ""
    if not tok:
        raise SourceError("live Market Pulse source requires MARKET_PULSE_API_TOKEN; staying in fixture/demo mode unless configured")
    headers = {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/json",
        "User-Agent": "market-lab-market-pulse/1.0",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None and hasattr(resp, "getcode"):
                status = resp.getcode()
            if status is not None and not (200 <= int(status) < 300):
                raise SourceError(f"Market Pulse source returned HTTP {status}")
            body = resp.read()
    except SourceError:
        raise
    except urllib.error.HTTPError as e:
        raise SourceError(f"Market Pulse source returned HTTP {e.code}: {e.reason}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SourceError(f"Market Pulse source request failed: {e}") from e
    try:
        raw = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (UnicodeDecodeError, ValueError) as e:
        raise SourceError("Market Pulse source returned invalid JSON") from e
    if not isinstance(raw, dict):
        raise SourceError("Market Pulse source response root must be a JSON object")
    return raw


def retrieve(mode=None, *, fixture_path=None, token=None, api_url=None, timeout=10.0, opener=None):
    mode = (mode or CFG.env_source_mode()).strip().lower()
    if mode == "fixture":
        return load_fixture(fixture_path)
    if mode == "live":
        return fetch_live(api_url=api_url, token=token, timeout=timeout, opener=opener)
    raise SourceError(f"unsupported Market Pulse source mode: {mode}")
