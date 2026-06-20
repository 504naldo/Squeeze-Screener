from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from squeeze.cache import DiskCache
from squeeze.config import ScreenConfig, UniverseFilterConfig
from squeeze.universe.builder import (
    build_universe,
    filter_small_caps,
    read_universe_file,
    write_universe_file,
)


class FakeProvider:
    name = "fake"

    def __init__(self, df: pd.DataFrame):
        self.df = df
        self.calls = 0

    def fetch(self, as_of):
        self.calls += 1
        return self.df


def sample_df():
    return pd.DataFrame(
        [
            {"ticker": "OK1", "price": 5.0, "volume": 500_000, "market_cap": 40_000_000, "float_shares": 8_000_000},
            {"ticker": "TOOCHEAP", "price": 0.50, "volume": 500_000, "market_cap": 10_000_000, "float_shares": 5_000_000},
            {"ticker": "TOOEXPENSIVE", "price": 50.0, "volume": 500_000, "market_cap": 10_000_000, "float_shares": 5_000_000},
            {"ticker": "BIGFLOAT", "price": 5.0, "volume": 500_000, "market_cap": 40_000_000, "float_shares": 90_000_000},
            {"ticker": "BIGCAP", "price": 5.0, "volume": 500_000, "market_cap": 5_000_000_000, "float_shares": 8_000_000},
            {"ticker": "LOWVOL", "price": 5.0, "volume": 1_000, "market_cap": 40_000_000, "float_shares": 8_000_000},
            {"ticker": "NOFLOAT", "price": 5.0, "volume": 500_000, "market_cap": 40_000_000, "float_shares": None},
            {"ticker": "OK1", "price": 5.0, "volume": 500_000, "market_cap": 40_000_000, "float_shares": 8_000_000},  # dup
        ]
    )


def test_filter_small_caps_applies_all_bounds():
    cfg = UniverseFilterConfig()
    filtered = filter_small_caps(sample_df(), cfg)
    tickers = set(filtered["ticker"])
    assert tickers == {"OK1", "NOFLOAT"}


def test_filter_keeps_missing_float_or_market_cap():
    cfg = UniverseFilterConfig()
    df = pd.DataFrame(
        [{"ticker": "UNKNOWNFLOAT", "price": 5.0, "volume": 500_000, "market_cap": None, "float_shares": None}]
    )
    filtered = filter_small_caps(df, cfg)
    assert "UNKNOWNFLOAT" in set(filtered["ticker"])


def test_filter_drops_duplicates():
    cfg = UniverseFilterConfig()
    filtered = filter_small_caps(sample_df(), cfg)
    assert len(filtered[filtered["ticker"] == "OK1"]) == 1


def test_build_universe_caches_provider_pull(tmp_path):
    config = ScreenConfig()
    cache = DiskCache(tmp_path)
    provider = FakeProvider(sample_df())

    df1 = build_universe(provider, config, as_of=dt.date(2026, 6, 20), cache=cache)
    df2 = build_universe(provider, config, as_of=dt.date(2026, 6, 20), cache=cache)

    assert provider.calls == 1  # second call reused the cache
    assert set(df1["ticker"]) == set(df2["ticker"])


def test_build_universe_refetches_for_a_new_date(tmp_path):
    config = ScreenConfig()
    cache = DiskCache(tmp_path)
    provider = FakeProvider(sample_df())

    build_universe(provider, config, as_of=dt.date(2026, 6, 19), cache=cache)
    build_universe(provider, config, as_of=dt.date(2026, 6, 20), cache=cache)

    assert provider.calls == 2


def test_write_and_read_universe_file_round_trip(tmp_path):
    df = pd.DataFrame({"ticker": ["BBB", "AAA", "AAA"]})
    path = write_universe_file(df, tmp_path / "out" / "universe.txt")
    tickers = read_universe_file(path)
    assert tickers == ["AAA", "BBB"]


def test_read_universe_file_missing_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_universe_file(tmp_path / "missing.txt")


def test_read_universe_file_skips_blank_lines_and_comments(tmp_path):
    path = tmp_path / "universe.txt"
    path.write_text("AAA\n\n# a comment\nBBB\n")
    assert read_universe_file(path) == ["AAA", "BBB"]
