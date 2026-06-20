from __future__ import annotations

import pandas as pd
import pytest

from squeeze.data.base import ProviderError
from squeeze.data.market_data import fetch_market_data, make_synthetic_ohlcv


class FakeYfTicker:
    def __init__(self, history_df, info):
        self._history_df = history_df
        self._info = info

    def history(self, period=None):
        return self._history_df

    def get_info(self):
        return self._info


def _sample_history(n=25):
    dates = pd.date_range(end=pd.Timestamp.today().normalize(), periods=n, freq="D")
    return pd.DataFrame(
        {
            "Open": [5.0] * n,
            "High": [5.2] * n,
            "Low": [4.8] * n,
            "Close": [5.0] * n,
            "Volume": [100_000] * (n - 1) + [400_000],
        },
        index=dates,
    )


def test_fetch_market_data_parses_history_and_info(monkeypatch):
    history = _sample_history()
    info = {"floatShares": 9_000_000, "marketCap": 45_000_000}
    monkeypatch.setattr("yfinance.Ticker", lambda t: FakeYfTicker(history, info))

    data = fetch_market_data("ABCD", avg_volume_window=20)
    assert data.price == 5.0
    assert data.volume_today == 400_000
    assert data.avg_volume == pytest.approx(100_000)
    assert data.float_shares == 9_000_000
    assert data.market_cap == 45_000_000
    assert list(data.ohlcv.columns) == ["Open", "High", "Low", "Close", "Volume"]


def test_fetch_market_data_handles_empty_history(monkeypatch):
    empty = pd.DataFrame()
    info = {"currentPrice": 3.5, "floatShares": 1_000_000, "marketCap": 10_000_000}
    monkeypatch.setattr("yfinance.Ticker", lambda t: FakeYfTicker(empty, info))

    data = fetch_market_data("NOHIST")
    assert data.price == 3.5
    assert data.avg_volume is None
    assert data.ohlcv is None


def test_fetch_market_data_wraps_exceptions(monkeypatch):
    def boom(ticker):
        raise RuntimeError("rate limited")

    monkeypatch.setattr("yfinance.Ticker", boom)
    with pytest.raises(ProviderError):
        fetch_market_data("BOOM")


class TestSyntheticOHLCV:
    def test_coil_has_tight_range(self):
        df = make_synthetic_ohlcv("AAA", base_price=5.0, days=20, pattern="coil", seed=1)
        recent = df.tail(10)
        range_pct = (recent["High"].max() - recent["Low"].min()) / recent["Close"].iloc[-1]
        assert range_pct < 0.15

    def test_already_ran_has_large_recent_gain(self):
        df = make_synthetic_ohlcv("BBB", base_price=5.0, days=20, pattern="already_ran", seed=1)
        pct_change = (df["Close"].iloc[-1] - df["Close"].iloc[-6]) / df["Close"].iloc[-6]
        assert pct_change > 0.25

    def test_deterministic_for_same_seed(self):
        df1 = make_synthetic_ohlcv("CCC", days=15, seed=42)
        df2 = make_synthetic_ohlcv("CCC", days=15, seed=42)
        pd.testing.assert_frame_equal(df1, df2)

    def test_prices_never_negative(self):
        df = make_synthetic_ohlcv("DDD", base_price=1.0, days=30, pattern="random", seed=7)
        assert (df["Low"] > 0).all()
        assert (df["Close"] > 0).all()
