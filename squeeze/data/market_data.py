"""Per-ticker market data: OHLCV history, float, market cap, average volume.

yfinance is the live data source. ``fetch_market_data`` is meant to be called
inside a per-ticker try/except by its caller (universe/builder.py and
cli.py both do this) so one bad symbol -- delisted, rate-limited, typo'd --
never aborts a whole run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from squeeze.data.base import ProviderError

HISTORY_PERIOD = "3mo"


@dataclass
class MarketData:
    ticker: str
    price: Optional[float]
    avg_volume: Optional[float]
    volume_today: Optional[float]
    float_shares: Optional[float]
    market_cap: Optional[float]
    ohlcv: Optional[pd.DataFrame]


def fetch_market_data(ticker: str, avg_volume_window: int = 20) -> MarketData:
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover
        raise ProviderError("yfinance is not installed") from exc

    try:
        yf_ticker = yf.Ticker(ticker)
        history = yf_ticker.history(period=HISTORY_PERIOD)
        info = yf_ticker.get_info()
    except Exception as exc:
        raise ProviderError(f"yfinance market data fetch failed for {ticker}: {exc}") from exc

    if history is None or history.empty:
        return MarketData(
            ticker=ticker,
            price=info.get("currentPrice") or info.get("regularMarketPrice"),
            avg_volume=None,
            volume_today=None,
            float_shares=info.get("floatShares"),
            market_cap=info.get("marketCap"),
            ohlcv=None,
        )

    ohlcv = history[["Open", "High", "Low", "Close", "Volume"]]
    price = float(ohlcv["Close"].iloc[-1])
    volume_today = float(ohlcv["Volume"].iloc[-1])
    baseline = ohlcv["Volume"].iloc[:-1].tail(avg_volume_window)
    avg_volume = float(baseline.mean()) if len(baseline) else None

    return MarketData(
        ticker=ticker,
        price=price,
        avg_volume=avg_volume,
        volume_today=volume_today,
        float_shares=info.get("floatShares"),
        market_cap=info.get("marketCap"),
        ohlcv=ohlcv,
    )


def make_synthetic_ohlcv(
    ticker: str,
    *,
    base_price: float = 5.0,
    days: int = 30,
    pattern: str = "coil",
    seed: Optional[int] = None,
) -> pd.DataFrame:
    """Deterministic synthetic OHLCV used by --dry-run and tests when no
    network/API keys are available. ``pattern`` controls the recent price
    action shape:

      * "coil"        -- tight, sideways range (low realized range)
      * "already_ran"  -- a sharp recent spike (falling-knife candidate)
      * "random"       -- small daily-seeded random walk, for variety
    """
    rng = np.random.default_rng(seed if seed is not None else abs(hash(ticker)) % (2**32))
    dates = pd.date_range(end=pd.Timestamp.today().normalize(), periods=days, freq="D")

    if pattern == "coil":
        noise = rng.uniform(-0.02, 0.02, size=days)
        closes = base_price * (1 + noise)
        pad = base_price * 0.02
    elif pattern == "already_ran":
        lead_in_days = max(days - 5, 1)
        lead_in = base_price * (1 + rng.uniform(-0.02, 0.02, size=lead_in_days))
        spike_days = days - lead_in_days
        spike = base_price * np.linspace(1.05, 1.8, spike_days)
        closes = np.concatenate([lead_in, spike])
        pad = base_price * 0.05
    else:
        steps = rng.normal(0, 0.015, size=days)
        closes = base_price * np.cumprod(1 + steps)
        pad = base_price * 0.02

    closes = np.maximum(closes, 0.01)
    volume = rng.uniform(150_000, 900_000, size=days)

    return pd.DataFrame(
        {
            "Open": closes,
            "High": closes + pad,
            "Low": np.maximum(closes - pad, 0.01),
            "Close": closes,
            "Volume": volume,
        },
        index=dates,
    )
