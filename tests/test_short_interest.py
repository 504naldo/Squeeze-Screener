from __future__ import annotations

import pytest

from squeeze.data.base import MissingAPIKeyError, ProviderError
from squeeze.data.short_interest import (
    FintelShortInterestProvider,
    OrtexShortInterestProvider,
    YFinanceShortInterestProvider,
    fetch_short_data,
)


class FakeTicker:
    def __init__(self, info: dict):
        self._info = info

    def get_info(self):
        return self._info


def test_yfinance_provider_parses_info(monkeypatch):
    monkeypatch.setattr(
        "yfinance.Ticker",
        lambda ticker: FakeTicker(
            {
                "sharesShort": 1_200_000,
                "shortPercentOfFloat": 0.18,
                "shortRatio": 3.4,
                "dateShortInterest": 1750000000,
            }
        ),
    )
    record = YFinanceShortInterestProvider().fetch("GMEX")
    assert record.ticker == "GMEX"
    assert record.shares_short == 1_200_000
    assert record.short_pct_float == 0.18
    assert record.days_to_cover == 3.4
    assert record.source == "yfinance"


def test_yfinance_provider_wraps_errors(monkeypatch):
    def boom(ticker):
        raise RuntimeError("network down")

    monkeypatch.setattr("yfinance.Ticker", boom)
    with pytest.raises(ProviderError):
        YFinanceShortInterestProvider().fetch("GMEX")


def test_ortex_requires_api_key(monkeypatch):
    monkeypatch.delenv("ORTEX_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError):
        OrtexShortInterestProvider()


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"status {self.status_code}")

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.payload, self.status)


def test_ortex_provider_parses_response(monkeypatch):
    monkeypatch.setenv("ORTEX_API_KEY", "test-key")
    session = FakeSession(
        {
            "data": {
                "sharesShort": 2_000_000,
                "shortInterestPctFloat": 0.32,
                "daysToCover": 5.1,
                "date": "2026-06-18",
            }
        }
    )
    record = OrtexShortInterestProvider(session=session).fetch("AAA")
    assert record.shares_short == 2_000_000
    assert record.short_pct_float == 0.32
    assert record.days_to_cover == 5.1
    assert record.source == "ortex"
    # API key must travel as a header, never as a query string / logged URL.
    _, kwargs = session.calls[0]
    assert kwargs["headers"]["Ortex-Api-Key"] == "test-key"


def test_ortex_provider_raises_provider_error_on_http_failure(monkeypatch):
    monkeypatch.setenv("ORTEX_API_KEY", "test-key")
    session = FakeSession({}, status=500)
    with pytest.raises(ProviderError):
        OrtexShortInterestProvider(session=session).fetch("AAA")


def test_fintel_requires_api_key(monkeypatch):
    monkeypatch.delenv("FINTEL_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError):
        FintelShortInterestProvider()


def test_fintel_provider_parses_response(monkeypatch):
    monkeypatch.setenv("FINTEL_API_KEY", "test-key")
    session = FakeSession(
        {
            "data": {
                "shortInterest": 900_000,
                "shortInterestRatio": 0.12,
                "daysToCover": 2.0,
                "settlementDate": "2026-06-15",
            }
        }
    )
    record = FintelShortInterestProvider(session=session).fetch("BBB")
    assert record.shares_short == 900_000
    assert record.source == "fintel"


def test_fetch_short_data_falls_back_to_yfinance_on_missing_key(monkeypatch):
    monkeypatch.delenv("ORTEX_API_KEY", raising=False)
    monkeypatch.setattr(
        "yfinance.Ticker",
        lambda ticker: FakeTicker(
            {"sharesShort": 500_000, "shortPercentOfFloat": 0.05, "shortRatio": 1.5}
        ),
    )
    record = fetch_short_data("CCC", provider_name="ortex", fallback_to_yfinance=True)
    assert record.shares_short == 500_000
    assert "fallback" in record.source


def test_fetch_short_data_raises_without_fallback(monkeypatch):
    monkeypatch.delenv("ORTEX_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError):
        fetch_short_data("CCC", provider_name="ortex", fallback_to_yfinance=False)
