"""Short-interest data providers.

yfinance's short-interest fields (``shortPercentOfFloat``, ``sharesShort``,
etc.) are sourced from FINRA's twice-monthly settlement report and are
frequently 2-4 weeks stale, occasionally missing entirely for small caps, and
not refreshed intraday. It is kept here ONLY as a documented fallback.

Ortex and Fintel both sell near-real-time short-interest / days-to-cover /
utilization data and are the recommended providers for anything other than
casual/offline use. Both require a paid API subscription; this module talks
to their REST APIs using an API key from the environment (``ORTEX_API_KEY`` /
``FINTEL_API_KEY``) and never hardcodes or logs the key. Endpoint paths and
response shapes below follow each vendor's published API docs as of this
writing -- if your subscription tier or their API version differs, adjust
``_parse_response`` accordingly; the rest of the provider (auth, caching,
fallback) does not need to change.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

import requests

from squeeze.data.base import (
    MissingAPIKeyError,
    ProviderError,
    ShortInterestProvider,
    register_short_interest_provider,
)

DEFAULT_TIMEOUT = 10


@dataclass
class ShortInterestRecord:
    ticker: str
    shares_short: Optional[float]
    short_pct_float: Optional[float]
    days_to_cover: Optional[float]
    as_of: Optional[str]
    source: str


@register_short_interest_provider("yfinance")
class YFinanceShortInterestProvider(ShortInterestProvider):
    """Fallback provider. See module docstring for staleness caveats."""

    def __init__(self, session=None):
        self._session = session  # unused; yfinance manages its own session

    def fetch(self, ticker: str) -> ShortInterestRecord:
        try:
            import yfinance as yf
        except ImportError as exc:  # pragma: no cover - dependency always installed
            raise ProviderError("yfinance is not installed") from exc

        try:
            info = yf.Ticker(ticker).get_info()
        except Exception as exc:
            raise ProviderError(f"yfinance lookup failed for {ticker}: {exc}") from exc

        shares_short = info.get("sharesShort")
        short_pct_float = info.get("shortPercentOfFloat")
        days_to_cover = info.get("shortRatio")
        as_of = info.get("dateShortInterest")
        if as_of:
            import datetime as dt

            as_of = dt.datetime.fromtimestamp(as_of).date().isoformat()

        return ShortInterestRecord(
            ticker=ticker,
            shares_short=shares_short,
            short_pct_float=short_pct_float,
            days_to_cover=days_to_cover,
            as_of=as_of,
            source="yfinance",
        )


@register_short_interest_provider("ortex")
class OrtexShortInterestProvider(ShortInterestProvider):
    """Ortex REST API. Requires ORTEX_API_KEY (free or paid tier)."""

    BASE_URL = "https://api.ortex.com/api/v1"

    def __init__(self, api_key: Optional[str] = None, session: Optional[requests.Session] = None):
        self.api_key = api_key or os.environ.get("ORTEX_API_KEY")
        if not self.api_key:
            raise MissingAPIKeyError(
                "ORTEX_API_KEY is not set. Add it to your environment or .env file, "
                "or use short_interest.provider: yfinance in config.yaml."
            )
        self.session = session or requests.Session()

    def fetch(self, ticker: str) -> ShortInterestRecord:
        url = f"{self.BASE_URL}/stock/us/{ticker}/short_interest"
        try:
            response = self.session.get(
                url,
                headers={"Ortex-Api-Key": self.api_key},
                timeout=DEFAULT_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise ProviderError(f"Ortex lookup failed for {ticker}: {exc}") from exc

        return self._parse_response(ticker, payload)

    @staticmethod
    def _parse_response(ticker: str, payload: dict) -> ShortInterestRecord:
        data = payload.get("data", payload)
        return ShortInterestRecord(
            ticker=ticker,
            shares_short=data.get("sharesShort") or data.get("shares_short"),
            short_pct_float=data.get("shortInterestPctFloat") or data.get("short_pct_float"),
            days_to_cover=data.get("daysToCover") or data.get("days_to_cover"),
            as_of=data.get("date") or data.get("as_of"),
            source="ortex",
        )


@register_short_interest_provider("fintel")
class FintelShortInterestProvider(ShortInterestProvider):
    """Fintel REST API. Requires FINTEL_API_KEY."""

    BASE_URL = "https://fintel.io/api/v1"

    def __init__(self, api_key: Optional[str] = None, session: Optional[requests.Session] = None):
        self.api_key = api_key or os.environ.get("FINTEL_API_KEY")
        if not self.api_key:
            raise MissingAPIKeyError(
                "FINTEL_API_KEY is not set. Add it to your environment or .env file, "
                "or use short_interest.provider: yfinance in config.yaml."
            )
        self.session = session or requests.Session()

    def fetch(self, ticker: str) -> ShortInterestRecord:
        url = f"{self.BASE_URL}/short-interest/{ticker}"
        try:
            response = self.session.get(
                url,
                params={"apikey": self.api_key},
                timeout=DEFAULT_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            raise ProviderError(f"Fintel lookup failed for {ticker}: {exc}") from exc

        return self._parse_response(ticker, payload)

    @staticmethod
    def _parse_response(ticker: str, payload: dict) -> ShortInterestRecord:
        data = payload.get("data", payload)
        return ShortInterestRecord(
            ticker=ticker,
            shares_short=data.get("shortInterest") or data.get("shares_short"),
            short_pct_float=data.get("shortInterestRatio") or data.get("short_pct_float"),
            days_to_cover=data.get("daysToCover") or data.get("days_to_cover"),
            as_of=data.get("settlementDate") or data.get("as_of"),
            source="fintel",
        )


def fetch_short_data(
    ticker: str,
    provider_name: str = "yfinance",
    fallback_to_yfinance: bool = True,
    **provider_kwargs,
) -> ShortInterestRecord:
    """Look up short interest for one ticker, trying ``provider_name`` first
    and optionally falling back to yfinance if it fails (missing key,
    network error, etc.). This is the function that replaces the old
    fetch_short_data() stub."""
    from squeeze.data.base import get_short_interest_provider_class

    provider_cls = get_short_interest_provider_class(provider_name)
    try:
        provider = provider_cls(**provider_kwargs)
        return provider.fetch(ticker)
    except (MissingAPIKeyError, ProviderError) as exc:
        if provider_name == "yfinance" or not fallback_to_yfinance:
            raise
        fallback = YFinanceShortInterestProvider()
        record = fallback.fetch(ticker)
        record.source = f"yfinance (fallback after {provider_name} failed: {exc})"
        return record
