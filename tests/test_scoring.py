from __future__ import annotations

import math

import pytest

from squeeze.config import FallingKnifeConfig
from squeeze.scoring import (
    TickerSnapshot,
    check_hard_gates,
    coil_score_from_range_pct,
    compute_coil_range_pct,
    compute_falling_knife_pct,
    compute_relvol,
    falling_knife_penalty_from_pct,
    score_ticker,
)
from tests.conftest import make_ohlcv


def test_coil_outscores_already_ran_with_identical_fundamentals(
    default_config, coil_ohlcv, already_ran_ohlcv
):
    """Two tickers with identical float, short interest, volume, and catalyst
    count should be ranked by price action: the tight, sideways "coil" name
    must outscore the one that already spiked, because of (a) a higher coil
    score and (b) the falling-knife penalty on the extended name."""
    shared = dict(
        avg_volume=400_000,
        volume_today=800_000,
        float_shares=8_000_000,
        shares_short=2_000_000,
        catalyst_count=1,
    )

    coil_snapshot = TickerSnapshot(
        ticker="COIL", price=float(coil_ohlcv["Close"].iloc[-1]), ohlcv=coil_ohlcv, **shared
    )
    ran_snapshot = TickerSnapshot(
        ticker="RAN", price=float(already_ran_ohlcv["Close"].iloc[-1]), ohlcv=already_ran_ohlcv, **shared
    )

    coil_result = score_ticker(coil_snapshot, default_config)
    ran_result = score_ticker(ran_snapshot, default_config)

    assert not coil_result.excluded
    assert not ran_result.excluded
    assert coil_result.score > ran_result.score
    assert coil_result.component_scores["coil"] > ran_result.component_scores["coil"]
    assert ran_result.falling_knife_penalty > 0
    assert coil_result.falling_knife_penalty == 0


class TestHardGates:
    def test_price_below_min_is_excluded(self, default_config):
        snapshot = TickerSnapshot(ticker="LOW", price=0.50)
        reason = check_hard_gates(snapshot, default_config.universe)
        assert reason is not None and "price" in reason

    def test_price_above_max_is_excluded(self, default_config):
        snapshot = TickerSnapshot(ticker="HIGH", price=999.0)
        reason = check_hard_gates(snapshot, default_config.universe)
        assert reason is not None and "price" in reason

    def test_float_above_max_is_excluded(self, default_config):
        snapshot = TickerSnapshot(ticker="BIGFLOAT", price=5.0, float_shares=500_000_000)
        reason = check_hard_gates(snapshot, default_config.universe)
        assert reason is not None and "float" in reason

    def test_market_cap_above_max_is_excluded(self, default_config):
        snapshot = TickerSnapshot(ticker="BIGCAP", price=5.0, market_cap=50_000_000_000)
        reason = check_hard_gates(snapshot, default_config.universe)
        assert reason is not None and "market cap" in reason

    def test_missing_float_does_not_hard_exclude(self, default_config):
        snapshot = TickerSnapshot(ticker="NOFLOAT", price=5.0, float_shares=None)
        reason = check_hard_gates(snapshot, default_config.universe)
        assert reason is None

    def test_in_bounds_ticker_passes(self, default_config):
        snapshot = TickerSnapshot(ticker="OK", price=5.0, float_shares=10_000_000)
        reason = check_hard_gates(snapshot, default_config.universe)
        assert reason is None

    def test_score_ticker_marks_gated_ticker_excluded_with_no_score(self, default_config):
        snapshot = TickerSnapshot(ticker="LOW", price=0.10)
        result = score_ticker(snapshot, default_config)
        assert result.excluded is True
        assert result.score is None
        assert result.exclusion_reason is not None


class TestRelVolMath:
    def test_basic_ratio(self):
        assert compute_relvol(volume_today=300_000, avg_volume=100_000) == pytest.approx(3.0)

    def test_zero_baseline_is_nan(self):
        assert math.isnan(compute_relvol(volume_today=100_000, avg_volume=0))

    def test_missing_inputs_are_nan(self):
        assert math.isnan(compute_relvol(volume_today=None, avg_volume=100_000))
        assert math.isnan(compute_relvol(volume_today=100_000, avg_volume=None))


class TestCoilMath:
    def test_known_range_pct(self):
        ohlcv = make_ohlcv([9.5] * 5, high_pad=0.5, low_pad=0.5)
        range_pct = compute_coil_range_pct(ohlcv, window_days=5)
        assert range_pct == pytest.approx((10.0 - 9.0) / 9.5)

    def test_insufficient_history_is_nan(self):
        ohlcv = make_ohlcv([9.5] * 3, high_pad=0.5, low_pad=0.5)
        assert math.isnan(compute_coil_range_pct(ohlcv, window_days=5))

    def test_score_inverts_range(self):
        tight = coil_score_from_range_pct(0.05, max_range_pct=0.30)
        wide = coil_score_from_range_pct(0.30, max_range_pct=0.30)
        assert tight > wide
        assert wide == pytest.approx(0.0)

    def test_range_above_max_clips_to_zero(self):
        assert coil_score_from_range_pct(0.60, max_range_pct=0.30) == pytest.approx(0.0)


class TestFallingKnife:
    def test_known_pct_change(self):
        closes = [5.0, 5.0, 5.0, 5.0, 5.0, 9.0]
        ohlcv = make_ohlcv(closes)
        pct = compute_falling_knife_pct(ohlcv, lookback_days=5)
        assert pct == pytest.approx((9.0 - 5.0) / 5.0)

    def test_penalty_zero_below_threshold(self):
        cfg = FallingKnifeConfig(lookback_days=5, threshold_pct=0.25, max_pct=1.0, penalty_weight=0.3)
        assert falling_knife_penalty_from_pct(0.10, cfg) == 0.0

    def test_penalty_scales_linearly_between_threshold_and_max(self):
        cfg = FallingKnifeConfig(lookback_days=5, threshold_pct=0.25, max_pct=1.0, penalty_weight=0.3)
        penalty = falling_knife_penalty_from_pct(0.80, cfg)
        expected = ((0.80 - 0.25) / (1.0 - 0.25)) * 0.3
        assert penalty == pytest.approx(expected)

    def test_penalty_saturates_at_max(self):
        cfg = FallingKnifeConfig(lookback_days=5, threshold_pct=0.25, max_pct=1.0, penalty_weight=0.3)
        assert falling_knife_penalty_from_pct(5.0, cfg) == pytest.approx(0.3)

    def test_nan_pct_change_yields_no_penalty(self):
        cfg = FallingKnifeConfig()
        assert falling_knife_penalty_from_pct(float("nan"), cfg) == 0.0


class TestMissingFieldsHandledGracefully:
    def test_missing_float_and_short_interest_does_not_crash(self, default_config, coil_ohlcv):
        snapshot = TickerSnapshot(
            ticker="PARTIAL",
            price=5.0,
            avg_volume=400_000,
            volume_today=600_000,
            float_shares=None,
            shares_short=None,
            ohlcv=coil_ohlcv,
            catalyst_count=1,
        )
        result = score_ticker(snapshot, default_config)
        assert result.excluded is False
        assert result.score is not None
        assert 0 <= result.score <= 100
        # float, short_interest, and days_to_cover all depend on the missing
        # fields, leaving 3 of 6 components available.
        assert result.data_completeness == pytest.approx(0.5)
        assert result.component_scores["float"] is None
        assert result.component_scores["short_interest"] is None
        assert result.component_scores["days_to_cover"] is None

    def test_nan_float_behaves_like_none(self, default_config, coil_ohlcv):
        snapshot = TickerSnapshot(
            ticker="NANFLOAT",
            price=5.0,
            avg_volume=400_000,
            volume_today=600_000,
            float_shares=float("nan"),
            shares_short=float("nan"),
            ohlcv=coil_ohlcv,
        )
        result = score_ticker(snapshot, default_config)
        assert result.excluded is False
        assert result.score is not None

    def test_missing_ohlcv_skips_coil_and_knife_without_crashing(self, default_config):
        snapshot = TickerSnapshot(
            ticker="NOHISTORY",
            price=5.0,
            avg_volume=400_000,
            volume_today=600_000,
            float_shares=8_000_000,
            shares_short=2_000_000,
            ohlcv=None,
        )
        result = score_ticker(snapshot, default_config)
        assert result.excluded is False
        assert result.score is not None
        assert result.falling_knife_penalty == 0
        assert result.coil_range_pct is None

    def test_all_missing_optional_fields_yields_zero_score_not_crash(self, default_config):
        snapshot = TickerSnapshot(ticker="EMPTY", price=5.0)
        result = score_ticker(snapshot, default_config)
        assert result.excluded is False
        assert result.score == 0.0
        # catalyst_count=0 is a real (known) measurement -- "no catalysts" --
        # so it's the one component that stays available even with no other
        # data at all.
        assert result.data_completeness == pytest.approx(1 / 6, abs=0.01)
