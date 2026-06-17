"""Golden-file tests for indicators/ta.py (T07).

Fixtures are hand-computed (or, for ADX, cross-checked against an
independent sum-based Wilder reimplementation written directly in this
file) so a silent smoothing-formula bug is caught here rather than
propagating into every strategy.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from zoneinfo import ZoneInfo

from tradingbot.indicators import ta

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# SMA / EMA
# ---------------------------------------------------------------------------


def test_sma_warmup_and_values():
    s = pd.Series([1, 2, 3, 4, 5, 6, 7], dtype="float64")
    result = ta.sma(s, 3)
    assert result.iloc[:2].isna().all()
    assert result.iloc[2:].tolist() == [2.0, 3.0, 4.0, 5.0, 6.0]


def test_ema_seeded_with_sma_then_recurses():
    # alpha = 2/(3+1) = 0.5: seed = mean(1,2,3) = 2, then 0.5/0.5 blend.
    s = pd.Series([1, 2, 3, 4, 5, 6, 7], dtype="float64")
    result = ta.ema(s, 3)
    assert result.iloc[:2].isna().all()
    assert result.iloc[2:].tolist() == pytest.approx([2.0, 3.0, 4.0, 5.0, 6.0])


def test_sma_ema_nan_for_insufficient_data():
    s = pd.Series([1.0, 2.0])
    assert ta.sma(s, 3).isna().all()
    assert ta.ema(s, 3).isna().all()


# ---------------------------------------------------------------------------
# RSI (Wilder)
# ---------------------------------------------------------------------------


def test_rsi_wilder_hand_computed():
    closes = pd.Series([10, 12, 11, 13, 12, 14, 13, 15], dtype="float64")
    result = ta.rsi(closes, period=2)

    assert result.iloc[:2].isna().all()
    expected = [66.66667, 85.71429, 54.54545, 81.48148, 51.16279, 80.37383]
    assert result.iloc[2:].tolist() == pytest.approx(expected, abs=1e-5)


def test_rsi_flat_series_is_100():
    # No losses anywhere -> avg_loss == 0 -> RSI = 100 by convention.
    closes = pd.Series([10, 11, 12, 13, 14, 15], dtype="float64")
    result = ta.rsi(closes, period=2)
    assert (result.iloc[2:] == 100.0).all()


# ---------------------------------------------------------------------------
# True range / ATR (Wilder)
# ---------------------------------------------------------------------------


def _atr_fixture_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": [9, 10, 11.5, 10, 12, 11.5],
            "high": [10, 11, 12, 11, 13, 12],
            "low": [8, 9, 10, 9.5, 10, 11],
            "close": [9, 10, 11.5, 10, 12, 11.5],
            "volume": [100] * 6,
        }
    )


def test_true_range_hand_computed():
    df = _atr_fixture_df()
    result = ta.true_range(df)
    assert pd.isna(result.iloc[0])
    assert result.iloc[1:].tolist() == pytest.approx([2.0, 2.0, 2.0, 3.0, 1.0])


def test_atr_wilder_hand_computed():
    df = _atr_fixture_df()
    result = ta.atr(df, period=2)
    assert result.iloc[:2].isna().all()
    assert result.iloc[2:].tolist() == pytest.approx([2.0, 2.0, 2.5, 1.75])


# ---------------------------------------------------------------------------
# ADX (Wilder) — cross-checked against an independent sum-based reference
# ---------------------------------------------------------------------------


def _adx_fixture_df() -> pd.DataFrame:
    high = [10, 10.5, 11.2, 11.0, 11.8, 12.5, 12.2, 12.0, 11.5, 11.8, 12.3, 12.6]
    low = [9, 9.6, 10.3, 10.2, 10.9, 11.4, 11.5, 11.0, 10.8, 11.0, 11.5, 11.9]
    close = [9.5, 10.2, 10.8, 10.5, 11.6, 12.0, 11.7, 11.3, 11.2, 11.6, 12.0, 12.4]
    return pd.DataFrame(
        {"open": close, "high": high, "low": low, "close": close, "volume": [100] * len(close)}
    )


def _naive_wilder_adx(df: pd.DataFrame, period: int) -> pd.DataFrame:
    """Independent sum-based Wilder ADX (Wilder's original recursion, scaled
    by `period` relative to ta._wilder_smoothing's mean-based recursion —
    the period factor cancels out of the +DI/-DI ratio)."""
    high = df["high"].tolist()
    low = df["low"].tolist()
    close = df["close"].tolist()
    n = len(df)

    tr = [None] * n
    plus_dm = [None] * n
    minus_dm = [None] * n
    for i in range(1, n):
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
        up = high[i] - high[i - 1]
        down = low[i - 1] - low[i]
        plus_dm[i] = up if (up > down and up > 0) else 0.0
        minus_dm[i] = down if (down > up and down > 0) else 0.0

    tr_sum = sum(tr[1 : period + 1])
    plus_sum = sum(plus_dm[1 : period + 1])
    minus_sum = sum(minus_dm[1 : period + 1])

    plus_di = [np.nan] * n
    minus_di = [np.nan] * n
    dx = [np.nan] * n

    seed_idx = period
    plus_di[seed_idx] = 100 * plus_sum / tr_sum
    minus_di[seed_idx] = 100 * minus_sum / tr_sum
    dx[seed_idx] = 100 * abs(plus_di[seed_idx] - minus_di[seed_idx]) / (
        plus_di[seed_idx] + minus_di[seed_idx]
    )

    for i in range(period + 1, n):
        tr_sum = tr_sum - tr_sum / period + tr[i]
        plus_sum = plus_sum - plus_sum / period + plus_dm[i]
        minus_sum = minus_sum - minus_sum / period + minus_dm[i]
        plus_di[i] = 100 * plus_sum / tr_sum
        minus_di[i] = 100 * minus_sum / tr_sum
        di_sum = plus_di[i] + minus_di[i]
        dx[i] = 100 * abs(plus_di[i] - minus_di[i]) / di_sum if di_sum != 0 else 0.0

    adx = [np.nan] * n
    first_adx_idx = seed_idx + period - 1
    adx[first_adx_idx] = sum(dx[seed_idx : seed_idx + period]) / period
    for i in range(first_adx_idx + 1, n):
        adx[i] = (adx[i - 1] * (period - 1) + dx[i]) / period

    return pd.DataFrame({"plus_di": plus_di, "minus_di": minus_di, "adx": adx}, index=df.index)


def test_adx_matches_independent_reference():
    df = _adx_fixture_df()
    period = 3
    result = ta.adx(df, period)
    expected = _naive_wilder_adx(df, period)

    for col in ("plus_di", "minus_di", "adx"):
        np.testing.assert_allclose(
            result[col].to_numpy(dtype="float64"),
            expected[col].to_numpy(dtype="float64"),
            equal_nan=True,
            rtol=1e-9,
        )


def test_adx_warmup_nan_length():
    df = _adx_fixture_df()
    result = ta.adx(df, period=3)
    # plus_di/minus_di first valid at index 3 (period), adx first valid at
    # index period + period - 1 = 5.
    assert result["plus_di"].iloc[:3].isna().all()
    assert result["plus_di"].iloc[3:].notna().all()
    assert result["adx"].iloc[:5].isna().all()
    assert result["adx"].iloc[5:].notna().all()


# ---------------------------------------------------------------------------
# Supertrend
# ---------------------------------------------------------------------------


def test_supertrend_hand_computed_with_flip():
    high = [10, 11, 9, 8.5, 12, 12.5]
    low = [9, 10, 8, 7.5, 11, 11.8]
    close = [9.5, 10.5, 8.5, 8, 11.8, 12.2]
    df = pd.DataFrame({"open": close, "high": high, "low": low, "close": close, "volume": [100] * 6})

    result = ta.supertrend(df, period=2, multiplier=1.0)

    assert result["supertrend"].iloc[:2].isna().all()
    assert result["supertrend"].iloc[2:].tolist() == pytest.approx([10.5, 9.5, 8.75, 10.425])
    assert result["direction"].iloc[2:].tolist() == [-1.0, -1.0, 1.0, 1.0]


def test_supertrend_never_loosens_band_while_trend_holds():
    # While direction stays -1, final_upper must be monotonically non-increasing
    # only when basic_upper tightens or price breaks through — i.e. it never
    # *increases* back toward a looser (higher) band on its own.
    high = [10, 11, 9, 8.5, 12, 12.5]
    low = [9, 10, 8, 7.5, 11, 11.8]
    close = [9.5, 10.5, 8.5, 8, 11.8, 12.2]
    df = pd.DataFrame({"open": close, "high": high, "low": low, "close": close, "volume": [100] * 6})

    result = ta.supertrend(df, period=2, multiplier=1.0)
    downtrend = result["supertrend"].iloc[2:4]
    assert downtrend.iloc[1] <= downtrend.iloc[0]


# ---------------------------------------------------------------------------
# VWAP
# ---------------------------------------------------------------------------


def test_vwap_resets_per_session():
    idx = pd.DatetimeIndex(
        [
            "2024-01-01 09:15",
            "2024-01-01 09:20",
            "2024-01-01 09:25",
            "2024-01-02 09:15",
            "2024-01-02 09:20",
            "2024-01-02 09:25",
        ],
        tz=IST,
    )
    df = pd.DataFrame(
        {
            "open": [10, 11, 12, 20, 21, 22],
            "high": [11, 12, 13, 21, 22, 23],
            "low": [9, 10, 11, 19, 20, 21],
            "close": [10, 11, 12, 20, 21, 22],
            "volume": [100, 200, 100, 50, 50, 100],
        },
        index=idx,
    )

    result = ta.vwap(df)
    assert result.tolist() == pytest.approx([10.0, 10.666667, 11.0, 20.0, 20.5, 21.25])


# ---------------------------------------------------------------------------
# Invalid period
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("func_name", ["sma", "ema", "rsi", "atr", "adx", "supertrend"])
def test_invalid_period_raises(func_name):
    func = getattr(ta, func_name)
    if func_name in ("sma", "ema"):
        with pytest.raises(ValueError):
            func(pd.Series([1.0, 2.0]), 0)
    else:
        with pytest.raises(ValueError):
            func(_atr_fixture_df(), 0)
