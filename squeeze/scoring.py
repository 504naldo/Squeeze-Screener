"""Core scoring logic for the squeeze screener.

This module is a RESEARCH/SCREENING aid. The composite "score" it produces is
a relative ranking of how closely a ticker's float, short interest, volume,
and recent price action match a low-float "coiled" pattern -- it is not a
prediction of future price movement and should not be presented as one.

A ticker is scored on six components, each normalized to [0, 1]:

  * float        -- smaller float scores higher (more shares can move price)
  * short_interest -- higher short interest as a % of float scores higher
  * days_to_cover -- shares_short / avg_volume; higher scores higher
  * relvol        -- today's volume vs. its baseline average; higher scores higher
  * coil          -- tighter recent high/low range (as % of price) scores higher
  * catalyst      -- recent SEC filings (8-K, S-1, 13D, ...) within a lookback window

A separate falling-knife penalty is subtracted from the weighted composite:
names that have already moved sharply higher over a short lookback window are
penalized, because the screen is meant to surface names that are *coiling*
before a potential move, not names that are already extended.

Any missing input (float, short interest, OHLCV history) drops that
component out of the weighted average and renormalizes the remaining
weights, rather than crashing or silently zero-filling the score.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd

from squeeze.config import ScreenConfig, ScoringConfig, UniverseFilterConfig

OHLCV_COLUMNS = ("Open", "High", "Low", "Close", "Volume")


@dataclass
class TickerSnapshot:
    """Everything scoring.py needs to know about one ticker, gathered from
    whatever data providers ran upstream."""

    ticker: str
    price: Optional[float]
    avg_volume: Optional[float] = None
    volume_today: Optional[float] = None
    float_shares: Optional[float] = None
    shares_short: Optional[float] = None
    market_cap: Optional[float] = None
    ohlcv: Optional[pd.DataFrame] = None
    catalyst_count: int = 0


@dataclass
class ScoredTicker:
    ticker: str
    price: Optional[float]
    score: Optional[float]
    excluded: bool
    exclusion_reason: Optional[str] = None
    float_shares: Optional[float] = None
    short_pct_float: Optional[float] = None
    days_to_cover: Optional[float] = None
    relvol: Optional[float] = None
    coil_range_pct: Optional[float] = None
    falling_knife_pct: Optional[float] = None
    falling_knife_penalty: Optional[float] = None
    catalyst_count: int = 0
    data_completeness: float = 0.0
    component_scores: dict = field(default_factory=dict)

    def to_row(self) -> dict:
        """Flat dict for CSV/DataFrame output."""
        return {
            "ticker": self.ticker,
            "score": self.score,
            "price": self.price,
            "float_shares": self.float_shares,
            "short_pct_float": self.short_pct_float,
            "days_to_cover": self.days_to_cover,
            "relvol": self.relvol,
            "coil_range_pct": self.coil_range_pct,
            "falling_knife_pct": self.falling_knife_pct,
            "falling_knife_penalty": self.falling_knife_penalty,
            "catalyst_count": self.catalyst_count,
            "data_completeness": self.data_completeness,
            "excluded": self.excluded,
            "exclusion_reason": self.exclusion_reason,
        }


def _clip01(value: float) -> float:
    return float(np.clip(value, 0.0, 1.0))


def check_hard_gates(
    snapshot: TickerSnapshot, universe_cfg: UniverseFilterConfig
) -> Optional[str]:
    """Return a human-readable exclusion reason, or None if the ticker passes.

    Price is a required hard gate (we can't screen what we can't price).
    Float is only gated when known -- a missing float should not silently
    exclude a ticker that might otherwise be a strong candidate; it is instead
    handled as missing data in the scoring step.
    """
    if snapshot.price is None or np.isnan(snapshot.price):
        return "missing price"
    if snapshot.price < universe_cfg.min_price:
        return f"price {snapshot.price:.2f} below min_price {universe_cfg.min_price}"
    if snapshot.price > universe_cfg.max_price:
        return f"price {snapshot.price:.2f} above max_price {universe_cfg.max_price}"

    if snapshot.float_shares is not None and not np.isnan(snapshot.float_shares):
        if snapshot.float_shares > universe_cfg.max_float_shares:
            return (
                f"float {snapshot.float_shares:,.0f} above "
                f"max_float_shares {universe_cfg.max_float_shares:,.0f}"
            )

    if snapshot.market_cap is not None and not np.isnan(snapshot.market_cap):
        if snapshot.market_cap > universe_cfg.max_market_cap:
            return (
                f"market cap {snapshot.market_cap:,.0f} above "
                f"max_market_cap {universe_cfg.max_market_cap:,.0f}"
            )

    return None


def compute_relvol(volume_today: Optional[float], avg_volume: Optional[float]) -> float:
    """Relative volume: today's volume divided by its baseline average.

    Returns NaN when either input is missing or the baseline is zero, rather
    than raising -- callers must treat NaN as "unknown", not "zero".
    """
    if volume_today is None or avg_volume is None:
        return float("nan")
    if avg_volume <= 0 or np.isnan(avg_volume) or np.isnan(volume_today):
        return float("nan")
    return float(volume_today / avg_volume)


def compute_days_to_cover(
    shares_short: Optional[float], avg_volume: Optional[float]
) -> float:
    if shares_short is None or avg_volume is None:
        return float("nan")
    if avg_volume <= 0 or np.isnan(avg_volume) or np.isnan(shares_short):
        return float("nan")
    return float(shares_short / avg_volume)


def compute_short_pct_float(
    shares_short: Optional[float], float_shares: Optional[float]
) -> float:
    if shares_short is None or float_shares is None:
        return float("nan")
    if float_shares <= 0 or np.isnan(float_shares) or np.isnan(shares_short):
        return float("nan")
    return float(shares_short / float_shares)


def compute_coil_range_pct(ohlcv: Optional[pd.DataFrame], window_days: int) -> float:
    """Recent high/low trading range as a percentage of the last close.

    A small value means price has been compressed into a tight range (a
    "coil"); a large value means the name has been volatile. Returns NaN if
    there isn't enough history to evaluate the window.
    """
    if ohlcv is None or len(ohlcv) < window_days:
        return float("nan")
    window = ohlcv.tail(window_days)
    last_close = window["Close"].iloc[-1]
    if last_close is None or last_close <= 0 or np.isnan(last_close):
        return float("nan")
    high = window["High"].max()
    low = window["Low"].min()
    return float((high - low) / last_close)


def coil_score_from_range_pct(range_pct: float, max_range_pct: float) -> float:
    if np.isnan(range_pct) or max_range_pct <= 0:
        return float("nan")
    return _clip01(1.0 - (range_pct / max_range_pct))


def compute_falling_knife_pct(ohlcv: Optional[pd.DataFrame], lookback_days: int) -> float:
    """Percent price change over the lookback window (most recent close vs.
    the close `lookback_days` bars earlier). Positive means the name already
    ran up over that window."""
    if ohlcv is None or len(ohlcv) <= lookback_days:
        return float("nan")
    closes = ohlcv["Close"]
    recent = closes.iloc[-1]
    prior = closes.iloc[-1 - lookback_days]
    if prior is None or prior <= 0 or np.isnan(prior) or np.isnan(recent):
        return float("nan")
    return float((recent - prior) / prior)


def falling_knife_penalty_from_pct(pct_change: float, cfg) -> float:
    """Penalty in [0, penalty_weight], scaling linearly between threshold_pct
    and max_pct. Below the threshold there is no penalty at all -- a normal
    drift isn't an "already ran" name."""
    if np.isnan(pct_change) or pct_change <= cfg.threshold_pct:
        return 0.0
    span = cfg.max_pct - cfg.threshold_pct
    if span <= 0:
        return cfg.penalty_weight
    fraction = (pct_change - cfg.threshold_pct) / span
    return _clip01(fraction) * cfg.penalty_weight


def compute_float_score(float_shares: Optional[float], float_cap_shares: float) -> float:
    if float_shares is None or np.isnan(float_shares) or float_cap_shares <= 0:
        return float("nan")
    return _clip01(1.0 - (float_shares / float_cap_shares))


def compute_short_interest_score(short_pct_float: float, saturation_pct: float) -> float:
    if np.isnan(short_pct_float) or saturation_pct <= 0:
        return float("nan")
    return _clip01(short_pct_float / saturation_pct)


def compute_days_to_cover_score(days_to_cover: float, saturation_days: float) -> float:
    if np.isnan(days_to_cover) or saturation_days <= 0:
        return float("nan")
    return _clip01(days_to_cover / saturation_days)


def compute_relvol_score(relvol: float, cap: float) -> float:
    if np.isnan(relvol) or cap <= 0:
        return float("nan")
    return _clip01(relvol / cap)


def compute_catalyst_score(catalyst_count: int, score_per_filing: float) -> float:
    if catalyst_count <= 0:
        return 0.0
    return _clip01(catalyst_count * score_per_filing)


def score_ticker(snapshot: TickerSnapshot, config: ScreenConfig) -> ScoredTicker:
    """Score a single ticker. Never raises for a single bad/missing field --
    callers should still wrap this in a try/except per-ticker so a provider
    bug or unexpected data shape can't kill the whole run."""

    gate_reason = check_hard_gates(snapshot, config.universe)
    if gate_reason:
        return ScoredTicker(
            ticker=snapshot.ticker,
            price=snapshot.price,
            score=None,
            excluded=True,
            exclusion_reason=gate_reason,
            float_shares=snapshot.float_shares,
            catalyst_count=snapshot.catalyst_count,
        )

    scfg: ScoringConfig = config.scoring

    relvol = compute_relvol(snapshot.volume_today, snapshot.avg_volume)
    days_to_cover = compute_days_to_cover(snapshot.shares_short, snapshot.avg_volume)
    short_pct_float = compute_short_pct_float(snapshot.shares_short, snapshot.float_shares)
    coil_range_pct = compute_coil_range_pct(snapshot.ohlcv, scfg.coil.window_days)
    falling_knife_pct = compute_falling_knife_pct(
        snapshot.ohlcv, scfg.falling_knife.lookback_days
    )

    component_scores = {
        "float": compute_float_score(snapshot.float_shares, scfg.float_cap_shares),
        "short_interest": compute_short_interest_score(
            short_pct_float, scfg.short_interest_saturation_pct
        ),
        "days_to_cover": compute_days_to_cover_score(
            days_to_cover, scfg.days_to_cover_saturation_days
        ),
        "relvol": compute_relvol_score(relvol, scfg.relvol.cap),
        "coil": coil_score_from_range_pct(coil_range_pct, scfg.coil.max_range_pct),
        "catalyst": compute_catalyst_score(
            snapshot.catalyst_count, scfg.catalyst.score_per_filing
        ),
    }

    weights = scfg.weights
    weight_map = {
        "float": weights.float,
        "short_interest": weights.short_interest,
        "days_to_cover": weights.days_to_cover,
        "relvol": weights.relvol,
        "coil": weights.coil,
        "catalyst": weights.catalyst,
    }

    available = {
        name: value
        for name, value in component_scores.items()
        if not np.isnan(value)
    }
    total_weight = sum(weight_map[name] for name in available)
    if total_weight > 0:
        weighted_avg = sum(value * weight_map[name] for name, value in available.items())
        weighted_avg /= total_weight
    else:
        weighted_avg = 0.0

    penalty = falling_knife_penalty_from_pct(falling_knife_pct, scfg.falling_knife)

    composite = _clip01(weighted_avg - penalty)
    data_completeness = len(available) / len(component_scores)

    return ScoredTicker(
        ticker=snapshot.ticker,
        price=snapshot.price,
        score=round(composite * 100, 2),
        excluded=False,
        exclusion_reason=None,
        float_shares=snapshot.float_shares,
        short_pct_float=short_pct_float if not np.isnan(short_pct_float) else None,
        days_to_cover=days_to_cover if not np.isnan(days_to_cover) else None,
        relvol=relvol if not np.isnan(relvol) else None,
        coil_range_pct=coil_range_pct if not np.isnan(coil_range_pct) else None,
        falling_knife_pct=falling_knife_pct if not np.isnan(falling_knife_pct) else None,
        falling_knife_penalty=round(penalty * 100, 2),
        catalyst_count=snapshot.catalyst_count,
        data_completeness=round(data_completeness, 2),
        component_scores={k: (None if np.isnan(v) else round(v, 4)) for k, v in component_scores.items()},
    )


def score_tickers(
    snapshots: list[TickerSnapshot], config: ScreenConfig
) -> list[ScoredTicker]:
    """Score every snapshot, isolating failures so one bad ticker can't kill
    the run. Results are sorted by score descending; excluded tickers sort
    last."""
    results = []
    for snapshot in snapshots:
        try:
            results.append(score_ticker(snapshot, config))
        except Exception as exc:  # noqa: BLE001 - intentional, see module docstring
            results.append(
                ScoredTicker(
                    ticker=snapshot.ticker,
                    price=snapshot.price,
                    score=None,
                    excluded=True,
                    exclusion_reason=f"scoring error: {exc}",
                )
            )

    results.sort(key=lambda r: (r.score is None, -(r.score or 0)))
    return results
