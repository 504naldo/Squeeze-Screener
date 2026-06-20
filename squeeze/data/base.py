"""Provider interfaces and registries.

Adding a new universe or short-interest source is meant to be "a single
class": subclass the relevant ABC, decorate it with the matching
``register_*`` decorator, and it becomes selectable by name from config or
``--universe-provider`` / ``--short-interest-provider`` CLI flags.
"""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Type

import pandas as pd

if TYPE_CHECKING:
    from squeeze.data.short_interest import ShortInterestRecord

# Columns every UniverseProvider must populate. float_shares and market_cap
# may be NaN if a given source doesn't expose them -- the universe filter and
# scoring layer both treat missing float/market-cap as "unknown", not "zero".
UNIVERSE_COLUMNS = ("ticker", "price", "volume", "market_cap", "float_shares")


class MissingAPIKeyError(RuntimeError):
    """Raised when a provider needs an API key that isn't set."""


class ProviderError(RuntimeError):
    """Raised for provider-side failures (bad response, rate limit, etc.)."""


class UniverseProvider(ABC):
    """Produces a daily candidate list of tickers with basic market data."""

    name: str

    @abstractmethod
    def fetch(self, as_of: dt.date) -> pd.DataFrame:
        """Return a DataFrame with at least the UNIVERSE_COLUMNS."""


class ShortInterestProvider(ABC):
    """Looks up short-interest metrics for a single ticker."""

    name: str

    @abstractmethod
    def fetch(self, ticker: str) -> "ShortInterestRecord":
        """Return a ShortInterestRecord. Should raise ProviderError /
        MissingAPIKeyError rather than returning a record with fabricated
        data when the lookup fails."""


_UNIVERSE_PROVIDERS: dict[str, Type[UniverseProvider]] = {}
_SHORT_INTEREST_PROVIDERS: dict[str, Type[ShortInterestProvider]] = {}


def register_universe_provider(name: str):
    def decorator(cls: Type[UniverseProvider]) -> Type[UniverseProvider]:
        cls.name = name
        _UNIVERSE_PROVIDERS[name] = cls
        return cls

    return decorator


def register_short_interest_provider(name: str):
    def decorator(cls: Type[ShortInterestProvider]) -> Type[ShortInterestProvider]:
        cls.name = name
        _SHORT_INTEREST_PROVIDERS[name] = cls
        return cls

    return decorator


def get_universe_provider_class(name: str) -> Type[UniverseProvider]:
    try:
        return _UNIVERSE_PROVIDERS[name]
    except KeyError:
        raise ValueError(
            f"Unknown universe provider '{name}'. Available: {sorted(_UNIVERSE_PROVIDERS)}"
        ) from None


def get_short_interest_provider_class(name: str) -> Type[ShortInterestProvider]:
    try:
        return _SHORT_INTEREST_PROVIDERS[name]
    except KeyError:
        raise ValueError(
            f"Unknown short-interest provider '{name}'. "
            f"Available: {sorted(_SHORT_INTEREST_PROVIDERS)}"
        ) from None


def available_universe_providers() -> list[str]:
    return sorted(_UNIVERSE_PROVIDERS)


def available_short_interest_providers() -> list[str]:
    return sorted(_SHORT_INTEREST_PROVIDERS)
