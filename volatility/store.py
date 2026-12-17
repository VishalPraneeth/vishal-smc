"""Storage for the standalone volatility layer.

Everything lives under ``data/volatility/``.  The layer never writes into the
shared bars cache or any Smart Money / Leaders / Vishal storage.
"""
import hashlib
import json
import os
import pickle
from pathlib import Path
import tempfile

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
ROOT = DATA / "volatility"


def _root(config_hash=None):
    p = ROOT / str(config_hash) if config_hash else ROOT
    p.mkdir(parents=True, exist_ok=True)
    return p


def _atomic_write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def write_json(path, obj):
    data = json.dumps(obj, default=str, separators=(",", ":"), allow_nan=False).encode("utf-8")
    _atomic_write_bytes(Path(path), data)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def fingerprint(frame):
    """Deterministic fingerprint of a frame's content and index."""
    if frame is None:
        return "none"
    h = hashlib.sha256()
    h.update(str(list(frame.columns)).encode())
    h.update(str(len(frame)).encode())
    if len(frame):
        h.update(str(frame.index[0]).encode())
        h.update(str(frame.index[-1]).encode())
        try:
            vals = pd.util.hash_pandas_object(frame, index=True).to_numpy()
            h.update(vals.tobytes())
        except Exception:
            h.update(frame.to_csv().encode())
    return h.hexdigest()[:16]


def frame_path(sym, kind, config_hash=None):
    return _root(config_hash) / kind / f"{str(sym).upper()}.pkl"


def save_frame(sym, kind, frame, config_hash=None):
    p = frame_path(sym, kind, config_hash)
    _atomic_write_bytes(p, pickle.dumps(frame, protocol=4))
    return p


def load_frame(sym, kind, config_hash=None):
    p = frame_path(sym, kind, config_hash)
    try:
        return pd.read_pickle(p) if p.exists() else None
    except Exception:
        return None


def meta_path(sym, config_hash=None):
    return _root(config_hash) / "meta" / f"{str(sym).upper()}.json"


def save_meta(sym, meta, config_hash=None):
    write_json(meta_path(sym, config_hash), meta)


def load_meta(sym, config_hash=None):
    return read_json(meta_path(sym, config_hash), default={})


def save_manifest(manifest, config_hash=None):
    write_json(_root(config_hash) / "manifest.json", manifest)


def load_manifest(config_hash=None):
    return read_json(_root(config_hash) / "manifest.json", default={})


def save_coverage(coverage, config_hash=None):
    write_json(_root(config_hash) / "coverage.json", coverage)


def load_coverage(config_hash=None):
    return read_json(_root(config_hash) / "coverage.json", default={})


def save_snapshot(asof, payload, config_hash=None):
    name = str(asof)[:10] if asof is not None else "latest"
    write_json(_root(config_hash) / "snapshots" / f"{name}.json", payload)
    if name != "latest":
        write_json(_root(config_hash) / "snapshots" / "latest.json", payload)


def load_snapshot(asof=None, config_hash=None):
    name = str(asof)[:10] if asof is not None else "latest"
    return read_json(_root(config_hash) / "snapshots" / f"{name}.json")


def config_dir(config_hash=None):
    return _root(config_hash)
