"""Atomic on-disk cache for the latest successful Market Pulse response."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from . import config as CFG


class PulseCache:
    def __init__(self, path=None):
        self.path = Path(path or CFG.CACHE_PATH)

    def load(self):
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        if not isinstance(data.get("categories"), dict) or not data.get("retrieved_at"):
            return None
        return data

    def save(self, snapshot):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), default=str)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass

    def clear(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
