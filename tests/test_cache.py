from __future__ import annotations

import time

from squeeze.cache import DiskCache


def test_set_then_get_round_trips(tmp_path):
    cache = DiskCache(tmp_path)
    cache.set("finviz:2026-06-20", {"tickers": ["AAA", "BBB"]})
    assert cache.get("finviz:2026-06-20") == {"tickers": ["AAA", "BBB"]}


def test_get_missing_key_returns_none(tmp_path):
    cache = DiskCache(tmp_path)
    assert cache.get("nope") is None


def test_ttl_expiry_returns_none(tmp_path):
    cache = DiskCache(tmp_path, default_ttl_seconds=0.05)
    cache.set("k", "v")
    assert cache.get("k") == "v"
    time.sleep(0.1)
    assert cache.get("k") is None


def test_get_or_fetch_only_calls_fetch_once(tmp_path):
    cache = DiskCache(tmp_path)
    calls = []

    def fetch():
        calls.append(1)
        return {"n": 42}

    first = cache.get_or_fetch("key", fetch)
    second = cache.get_or_fetch("key", fetch)
    assert first == second == {"n": 42}
    assert len(calls) == 1


def test_keys_are_date_scoped(tmp_path):
    cache = DiskCache(tmp_path)
    cache.set("polygon:2026-06-19", "yesterday")
    cache.set("polygon:2026-06-20", "today")
    assert cache.get("polygon:2026-06-19") == "yesterday"
    assert cache.get("polygon:2026-06-20") == "today"


def test_per_call_ttl_overrides_default(tmp_path):
    cache = DiskCache(tmp_path, default_ttl_seconds=3600)
    cache.set("k", "v")
    assert cache.get("k", ttl_seconds=0.01) is not None
    time.sleep(0.05)
    assert cache.get("k", ttl_seconds=0.01) is None
    # default TTL is untouched and still considers it fresh
    assert cache.get("k") == "v"
