"""Builds the daily candidate universe: provider pull -> cache -> filter ->
write universe.txt.

This replaces a hand-maintained tickers.txt. The provider's raw pull is
cached to disk keyed by provider name + date, so re-running build-universe
multiple times on the same day reuses the cached pull instead of re-hitting
the API.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Optional

import pandas as pd

from squeeze.cache import DiskCache
from squeeze.config import ScreenConfig, UniverseFilterConfig
from squeeze.data.base import UniverseProvider, get_universe_provider_class


def get_universe_provider(name: str, **kwargs) -> UniverseProvider:
    provider_cls = get_universe_provider_class(name)
    return provider_cls(**kwargs)


def filter_small_caps(df: pd.DataFrame, cfg: UniverseFilterConfig) -> pd.DataFrame:
    """Apply the price / market-cap / float / volume bounds from config.
    Rows with missing market_cap or float_shares are kept -- we don't have
    enough information to exclude them here, the scoring layer treats that
    missingness explicitly instead of silently dropping candidates."""
    if df.empty:
        return df

    mask = df["price"].notna() & df["price"].between(cfg.min_price, cfg.max_price)
    mask &= df["volume"].fillna(0) >= cfg.min_avg_volume
    mask &= df["market_cap"].isna() | (df["market_cap"] <= cfg.max_market_cap)
    mask &= df["float_shares"].isna() | (df["float_shares"] <= cfg.max_float_shares)

    filtered = df[mask].drop_duplicates(subset="ticker").reset_index(drop=True)
    return filtered


def build_universe(
    provider: UniverseProvider,
    config: ScreenConfig,
    as_of: Optional[dt.date] = None,
    cache: Optional[DiskCache] = None,
) -> pd.DataFrame:
    """Fetch (or reuse a cached pull of) the provider's raw candidates, then
    apply the small-cap filter bounds from config."""
    as_of = as_of or dt.date.today()
    cache = cache or DiskCache(config.data.cache_dir, config.data.cache_ttl_hours * 3600)

    cache_key = f"universe:{provider.name}:{as_of.isoformat()}"

    def _fetch():
        return provider.fetch(as_of).to_dict(orient="records")

    records = cache.get_or_fetch(cache_key, _fetch)
    df = pd.DataFrame.from_records(
        records, columns=["ticker", "price", "volume", "market_cap", "float_shares"]
    )
    return filter_small_caps(df, config.universe)


def write_universe_file(df: pd.DataFrame, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tickers = sorted(df["ticker"].dropna().unique().tolist())
    path.write_text("\n".join(tickers) + ("\n" if tickers else ""))
    return path


def read_universe_file(path: str | Path) -> list[str]:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"Universe file not found: {path}. Run 'build-universe' first, or "
            f"pass --universe pointing at an existing ticker list."
        )
    lines = path.read_text().splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]
