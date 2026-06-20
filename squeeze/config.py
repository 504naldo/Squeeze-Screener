"""Configuration schema and loader.

The dataclasses below are the schema *and* the defaults: a config.yaml file
only needs to specify the values it wants to override. ``load_config`` reads
the YAML, merges it onto the dataclass defaults, and returns a fully
populated, immutable ``ScreenConfig``.
"""

from __future__ import annotations

import copy
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).with_name("config.yaml")


@dataclass(frozen=True)
class UniverseFilterConfig:
    min_price: float = 1.0
    max_price: float = 20.0
    max_market_cap: float = 2_000_000_000
    max_float_shares: float = 50_000_000
    min_avg_volume: float = 200_000


@dataclass(frozen=True)
class ScoringWeights:
    float: float = 0.20
    short_interest: float = 0.25
    days_to_cover: float = 0.15
    relvol: float = 0.15
    coil: float = 0.15
    catalyst: float = 0.10


@dataclass(frozen=True)
class RelVolConfig:
    cap: float = 5.0


@dataclass(frozen=True)
class CoilConfig:
    window_days: int = 10
    max_range_pct: float = 0.30


@dataclass(frozen=True)
class FallingKnifeConfig:
    lookback_days: int = 5
    threshold_pct: float = 0.25
    max_pct: float = 1.00
    penalty_weight: float = 0.30


@dataclass(frozen=True)
class CatalystConfig:
    lookback_days: int = 10
    forms: tuple = ("8-K", "S-1", "S-3", "424B5", "13D", "13G", "4")
    score_per_filing: float = 0.5


@dataclass(frozen=True)
class ScoringConfig:
    weights: ScoringWeights = field(default_factory=ScoringWeights)
    float_cap_shares: float = 50_000_000
    short_interest_saturation_pct: float = 0.50
    days_to_cover_saturation_days: float = 10.0
    relvol: RelVolConfig = field(default_factory=RelVolConfig)
    coil: CoilConfig = field(default_factory=CoilConfig)
    falling_knife: FallingKnifeConfig = field(default_factory=FallingKnifeConfig)
    catalyst: CatalystConfig = field(default_factory=CatalystConfig)


@dataclass(frozen=True)
class DataConfig:
    cache_dir: str = ".cache/squeeze"
    cache_ttl_hours: float = 12
    sec_user_agent: str = "Squeeze-Screener research-tool (set SEC_USER_AGENT env var)"
    sec_requests_per_second: float = 4


@dataclass(frozen=True)
class ShortInterestConfig:
    provider: str = "yfinance"
    fallback_to_yfinance: bool = True


@dataclass(frozen=True)
class UniverseProviderConfig:
    provider: str = "finviz"


@dataclass(frozen=True)
class ScreenConfig:
    universe: UniverseFilterConfig = field(default_factory=UniverseFilterConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    data: DataConfig = field(default_factory=DataConfig)
    short_interest: ShortInterestConfig = field(default_factory=ShortInterestConfig)
    universe_provider: UniverseProviderConfig = field(default_factory=UniverseProviderConfig)


def _merge_dataclass(instance: Any, overrides: dict) -> Any:
    """Recursively merge a dict of overrides onto a (possibly nested) dataclass."""
    if not overrides:
        return instance
    updates = {}
    for key, value in overrides.items():
        if not hasattr(instance, key):
            raise ValueError(
                f"Unknown config key '{key}' for {type(instance).__name__}"
            )
        current = getattr(instance, key)
        if dataclasses.is_dataclass(current) and isinstance(value, dict):
            updates[key] = _merge_dataclass(current, value)
        elif isinstance(current, tuple) and isinstance(value, (list, tuple)):
            updates[key] = tuple(value)
        else:
            updates[key] = value
    return dataclasses.replace(instance, **updates)


def load_config(path: Optional[str | Path] = None) -> ScreenConfig:
    """Load ScreenConfig from a YAML file, falling back to dataclass defaults.

    A missing file (including the default path, if someone deleted it) is not
    an error -- callers get the built-in defaults. Unknown keys raise, since a
    silently-ignored typo in a threshold is worse than a startup error.
    """
    defaults = ScreenConfig()
    candidate = Path(path) if path else DEFAULT_CONFIG_PATH
    if not candidate.exists():
        if path is not None:
            raise FileNotFoundError(f"Config file not found: {candidate}")
        return defaults

    with open(candidate, "r") as fh:
        raw = yaml.safe_load(fh) or {}

    return _merge_dataclass(defaults, raw)


def config_to_dict(config: ScreenConfig) -> dict:
    """JSON/YAML-friendly dict representation, mostly for debugging/CLI output."""
    return dataclasses.asdict(copy.deepcopy(config))
