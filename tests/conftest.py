"""Shared fixtures: synthetic OHLCV data and a default config.

Nothing in this file touches the network -- all "providers" used across the
test suite are fakes or monkeypatched.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from squeeze.config import ScreenConfig


@pytest.fixture
def default_config() -> ScreenConfig:
    return ScreenConfig()


def make_ohlcv(closes: list[float], *, high_pad: float = 0.0, low_pad: float = 0.0, volume: float = 500_000) -> pd.DataFrame:
    """Build a minimal OHLCV frame from a list of closing prices.

    High/low are the close plus/minus a small pad so callers can control the
    daily trading range precisely (used to build "tight coil" vs. "wide
    range" fixtures).
    """
    closes = np.asarray(closes, dtype=float)
    dates = pd.date_range(end=pd.Timestamp.today().normalize(), periods=len(closes), freq="D")
    return pd.DataFrame(
        {
            "Open": closes,
            "High": closes + high_pad,
            "Low": closes - low_pad,
            "Close": closes,
            "Volume": volume,
        },
        index=dates,
    )


@pytest.fixture
def coil_ohlcv() -> pd.DataFrame:
    """A tight, sideways range: high/low band is ~2% of price for 15 days."""
    base = 5.00
    closes = [base + (0.02 * base if i % 2 == 0 else -0.02 * base) for i in range(15)]
    return make_ohlcv(closes, high_pad=0.03, low_pad=0.03)


@pytest.fixture
def already_ran_ohlcv() -> pd.DataFrame:
    """A name that already spiked ~80% over the last 5 days then went flat --
    classic "already ran" / falling-knife-risk shape, not a coil."""
    lead_in = [5.00, 5.05, 4.95, 5.00, 5.02, 5.00, 5.05, 5.00, 5.05, 5.00]
    spike = [5.40, 6.20, 7.50, 8.40, 9.00]
    closes = lead_in + spike
    return make_ohlcv(closes, high_pad=0.20, low_pad=0.20)
