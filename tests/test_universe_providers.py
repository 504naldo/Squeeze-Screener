from __future__ import annotations

import datetime as dt

import pytest

from squeeze.data.base import (
    MissingAPIKeyError,
    ProviderError,
    available_universe_providers,
    get_universe_provider_class,
)
from squeeze.data.universe_providers import (
    FIXTURES_DIR,
    FinvizUniverseProvider,
    PolygonUniverseProvider,
)


def test_registry_contains_both_providers():
    names = available_universe_providers()
    assert "finviz" in names
    assert "polygon" in names
    assert get_universe_provider_class("finviz") is FinvizUniverseProvider


class TestFinvizProvider:
    def test_reads_bundled_fixture_csv(self):
        provider = FinvizUniverseProvider(csv_path=str(FIXTURES_DIR / "finviz_sample.csv"))
        df = provider.fetch(dt.date(2026, 6, 20))
        assert list(df.columns) == ["ticker", "price", "volume", "market_cap", "float_shares"]
        assert len(df) == 15
        row = df[df["ticker"] == "DRYA"].iloc[0]
        assert row["price"] == pytest.approx(4.85)
        assert row["market_cap"] == pytest.approx(45.2e6)
        assert row["float_shares"] == pytest.approx(8_200_000)

    def test_parses_billion_suffix(self):
        provider = FinvizUniverseProvider(csv_path=str(FIXTURES_DIR / "finviz_sample.csv"))
        df = provider.fetch(dt.date(2026, 6, 20))
        row = df[df["ticker"] == "DRYN"].iloc[0]
        assert row["market_cap"] == pytest.approx(1850.0e6)

    def test_raises_without_any_source_configured(self, monkeypatch):
        monkeypatch.delenv("FINVIZ_EXPORT_URL", raising=False)
        provider = FinvizUniverseProvider()
        with pytest.raises(ProviderError):
            provider.fetch(dt.date(2026, 6, 20))

    def test_fetches_from_export_url(self, monkeypatch):
        csv_text = "Ticker,Price,Volume,Market Cap,Shs Float\nFOOX,3.20,500000,40M,9000000\n"

        class FakeResponse:
            text = csv_text

            def raise_for_status(self):
                pass

        class FakeSession:
            def get(self, url, timeout=None):
                assert url == "https://finviz.com/export.ashx?auth=tok"
                return FakeResponse()

        provider = FinvizUniverseProvider(
            export_url="https://finviz.com/export.ashx?auth=tok", session=FakeSession()
        )
        df = provider.fetch(dt.date(2026, 6, 20))
        assert df.iloc[0]["ticker"] == "FOOX"
        assert df.iloc[0]["market_cap"] == pytest.approx(40e6)


class TestPolygonProvider:
    def test_requires_api_key(self, monkeypatch):
        monkeypatch.delenv("POLYGON_API_KEY", raising=False)
        with pytest.raises(MissingAPIKeyError):
            PolygonUniverseProvider()

    def test_fetch_intersects_grouped_daily_with_movers(self, monkeypatch):
        monkeypatch.setenv("POLYGON_API_KEY", "test-key")

        class FakeSession:
            def __init__(self):
                self.calls = []

            def get(self, url, params=None, timeout=None):
                self.calls.append(url)

                class Resp:
                    def raise_for_status(self_inner):
                        pass

                    def json(self_inner):
                        if "grouped" in url:
                            return {
                                "results": [
                                    {"T": "AAA", "c": 5.0, "v": 1_000_000},
                                    {"T": "BBB", "c": 9.0, "v": 200_000},
                                    {"T": "CCC", "c": 3.0, "v": 50_000},
                                ]
                            }
                        if "gainers" in url:
                            return {"tickers": [{"ticker": "AAA"}]}
                        if "losers" in url:
                            return {"tickers": [{"ticker": "BBB"}]}
                        if "reference/tickers" in url:
                            ticker = url.rsplit("/", 1)[-1]
                            return {
                                "results": {
                                    "market_cap": {"AAA": 50_000_000, "BBB": 90_000_000}.get(ticker),
                                    "share_class_shares_outstanding": {"AAA": 9_000_000, "BBB": 14_000_000}.get(ticker),
                                }
                            }
                        raise AssertionError(url)

                return Resp()

        provider = PolygonUniverseProvider(api_key="test-key", session=FakeSession())
        df = provider.fetch(dt.date(2026, 6, 20))
        assert set(df["ticker"]) == {"AAA", "BBB"}  # CCC wasn't a mover, excluded
        aaa = df[df["ticker"] == "AAA"].iloc[0]
        assert aaa["market_cap"] == 50_000_000
        assert aaa["float_shares"] == 9_000_000

    def test_no_movers_falls_back_to_all_grouped_bars(self, monkeypatch):
        monkeypatch.setenv("POLYGON_API_KEY", "test-key")

        class FakeSession:
            def get(self, url, params=None, timeout=None):
                class Resp:
                    def raise_for_status(self_inner):
                        pass

                    def json(self_inner):
                        if "grouped" in url:
                            return {"results": [{"T": "AAA", "c": 5.0, "v": 1_000_000}]}
                        if "gainers" in url or "losers" in url:
                            return {"tickers": []}
                        if "reference/tickers" in url:
                            return {"results": {"market_cap": 10_000_000, "share_class_shares_outstanding": 5_000_000}}
                        raise AssertionError(url)

                return Resp()

        provider = PolygonUniverseProvider(api_key="test-key", session=FakeSession())
        df = provider.fetch(dt.date(2026, 6, 20))
        assert "AAA" in set(df["ticker"])
