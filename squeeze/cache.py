"""Thin disk cache for network calls (SEC filings, short interest, universe pulls).

Entries are plain JSON files keyed by an explicit string (callers are expected
to bake the date and provider name into the key, e.g. ``"finviz:2026-06-20"``)
so reruns on the same day reuse the previous pull instead of re-hitting an
API. Values must be JSON-serializable; callers that fetch DataFrames should
convert with ``.to_dict(orient="records")`` before storing and rebuild the
DataFrame after reading.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

_SAFE_KEY_RE = re.compile(r"[^A-Za-z0-9_.:-]+")


def _safe_filename(key: str) -> str:
    return _SAFE_KEY_RE.sub("_", key) + ".json"


class DiskCache:
    """A small JSON-on-disk cache with per-entry TTL."""

    def __init__(self, cache_dir: str | Path, default_ttl_seconds: float = 12 * 3600):
        self.cache_dir = Path(cache_dir)
        self.default_ttl_seconds = default_ttl_seconds

    def _path(self, key: str) -> Path:
        return self.cache_dir / _safe_filename(key)

    def get(self, key: str, ttl_seconds: Optional[float] = None) -> Optional[Any]:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            with open(path, "r") as fh:
                payload = json.load(fh)
        except (json.JSONDecodeError, OSError):
            return None

        ttl = self.default_ttl_seconds if ttl_seconds is None else ttl_seconds
        age = time.time() - payload.get("cached_at", 0)
        if ttl is not None and age > ttl:
            return None
        return payload.get("value")

    def set(self, key: str, value: Any) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        payload = {"cached_at": time.time(), "key": key, "value": value}
        tmp_path = path.with_suffix(".tmp")
        with open(tmp_path, "w") as fh:
            json.dump(payload, fh)
        tmp_path.replace(path)

    def get_or_fetch(
        self,
        key: str,
        fetch_fn: Callable[[], Any],
        ttl_seconds: Optional[float] = None,
    ) -> Any:
        cached = self.get(key, ttl_seconds=ttl_seconds)
        if cached is not None:
            return cached
        value = fetch_fn()
        self.set(key, value)
        return value
