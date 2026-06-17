"""Technical indicators — T07.

Pure, vectorised functions over candle DataFrames (the float64 OHLCV +
tz-aware "ts" index produced by `data/historical_store.py` — see its module
docstring for the schema). No network, no clock reads, no env vars
(Section 2.2).

Smoothing conventions (Section 7 / T07 edge cases):
  - `sma` / `ema` are the textbook simple and exponential moving averages.
    `ema` seeds its recursion with the SMA(period) of the first `period`
    values (TA-Lib convention) so both `sma` and `ema` report NaN for the
    same first `period - 1` bars — consistent warm-up handling.
  - `rsi`, `atr`, and `adx` use **Wilder's** smoothing (alpha = 1/period,
    also SMA-seeded) per the plan's "RSI (Wilder)" / "ATR (Wilder)" /
    "ADX(14) (Wilder)" parameter specs. This is a different smoothing
    constant from `ema` — do not substitute one for the other.

All functions return `pd.Series`/`pd.DataFrame` aligned to the input index,
with `NaN` for warm-up bars that don't yet have enough history.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = ["sma", "ema", "rsi", "true_range", "atr", "adx", "supertrend", "vwap"]


def sma(series: pd.Series, period: int) -> pd.Series:
    """Simple moving average over `period` bars. NaN for the first period-1 bars."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    return series.rolling(window=period, min_periods=period).mean()


def _wilder_smoothing(series: pd.Series, period: int, alpha: float) -> pd.Series:
    """Recursive smoothing seeded with SMA(period) of the first `period` valid values.

    Used by both `ema` (alpha = 2/(period+1)) and the Wilder-smoothed
    indicators (alpha = 1/period). Leading NaNs in `series` (e.g. from a
    `.diff()` or true-range calculation) are skipped when locating the seed
    window, so the result's warm-up length is `seed_position + period - 1`
    bars from the first valid input.
    """
    result = pd.Series(np.nan, index=series.index, dtype="float64")
    valid = series.dropna()
    if len(valid) < period:
        return result

    seed = valid.iloc[:period].mean()
    tail = valid.iloc[period - 1 :].copy()
    tail.iloc[0] = seed
    smoothed = tail.ewm(alpha=alpha, adjust=False).mean()
    result.loc[smoothed.index] = smoothed.to_numpy()
    return result


def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential moving average, SMA(period)-seeded (alpha = 2/(period+1))."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    return _wilder_smoothing(series, period, alpha=2.0 / (period + 1))


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Relative Strength Index, Wilder smoothing (alpha = 1/period).

    Edge case: when avg_loss == 0 the RS ratio is undefined; per convention
    RSI = 100 in that case (treated as maximally overbought), including the
    flat-price case where avg_gain is also 0.
    # PLAN GAP: RSI=100 on a fully flat warm-up window is a convention choice
    # — review if it ever causes a spurious S2 entry (RSI2 < 10 threshold
    # makes this unreachable in practice, but documenting per Section 1.2).
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)

    avg_gain = _wilder_smoothing(gain, period, alpha=1.0 / period)
    avg_loss = _wilder_smoothing(loss, period, alpha=1.0 / period)

    rs = avg_gain / avg_loss
    result = 100.0 - (100.0 / (1.0 + rs))
    result = result.where(avg_loss != 0, 100.0)
    return result


def true_range(df: pd.DataFrame) -> pd.Series:
    """True range: max(H-L, |H-Cprev|, |L-Cprev|). NaN for the first bar."""
    prev_close = df["close"].shift(1)
    ranges = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    )
    return ranges.max(axis=1, skipna=False)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range, Wilder smoothing (alpha = 1/period)."""
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")
    return _wilder_smoothing(true_range(df), period, alpha=1.0 / period)


def adx(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Average Directional Index, Wilder smoothing (alpha = 1/period).

    Returns a DataFrame with columns `plus_di`, `minus_di`, `adx`, aligned
    to `df.index`. +DM/-DM/TR are each Wilder-smoothed before forming the
    DI ratios; ADX is the Wilder-smoothed DX (the period factor in Wilder's
    original sum-based recursion cancels out of the +DI/-DI ratio, so
    mean-based smoothing here is equivalent).
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")

    up_move = df["high"].diff()
    down_move = -df["low"].diff()

    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    # Preserve the leading NaN (no prev bar) so _wilder_smoothing's seed
    # window starts at the same first-valid position as true_range.
    plus_dm = plus_dm.where(up_move.notna())
    minus_dm = minus_dm.where(down_move.notna())

    tr = true_range(df)

    smoothed_tr = _wilder_smoothing(tr, period, alpha=1.0 / period)
    smoothed_plus_dm = _wilder_smoothing(plus_dm, period, alpha=1.0 / period)
    smoothed_minus_dm = _wilder_smoothing(minus_dm, period, alpha=1.0 / period)

    plus_di = 100.0 * smoothed_plus_dm / smoothed_tr
    minus_di = 100.0 * smoothed_minus_dm / smoothed_tr

    di_sum = plus_di + minus_di
    dx = (100.0 * (plus_di - minus_di).abs() / di_sum).where(di_sum != 0, 0.0)

    adx_series = _wilder_smoothing(dx, period, alpha=1.0 / period)

    return pd.DataFrame(
        {"plus_di": plus_di, "minus_di": minus_di, "adx": adx_series}
    )


def supertrend(df: pd.DataFrame, period: int = 10, multiplier: float = 3.0) -> pd.DataFrame:
    """Supertrend(period, multiplier). Returns columns `supertrend`, `direction`.

    `direction` is +1 (uptrend, line acts as support below price) or -1
    (downtrend, line acts as resistance above price). The recursive
    band/flip logic (each bar depends on the previous bar's final bands and
    direction) cannot be vectorised; ATR is computed vectorised first and
    only the band/flip recursion runs as a Python loop.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")

    atr_series = atr(df, period)
    hl2 = (df["high"] + df["low"]) / 2.0
    basic_upper = hl2 + multiplier * atr_series
    basic_lower = hl2 - multiplier * atr_series

    index = df.index
    n = len(index)
    final_upper = np.full(n, np.nan)
    final_lower = np.full(n, np.nan)
    line = np.full(n, np.nan)
    direction = np.full(n, np.nan)

    first_valid = atr_series.first_valid_index()
    if first_valid is None:
        return pd.DataFrame({"supertrend": line, "direction": direction}, index=index)

    start = index.get_loc(first_valid)
    close = df["close"].to_numpy()
    bu = basic_upper.to_numpy()
    bl = basic_lower.to_numpy()

    final_upper[start] = bu[start]
    final_lower[start] = bl[start]
    if close[start] <= final_upper[start]:
        line[start] = final_upper[start]
        direction[start] = -1.0
    else:
        line[start] = final_lower[start]
        direction[start] = 1.0

    for i in range(start + 1, n):
        prev_close = close[i - 1]

        if bu[i] < final_upper[i - 1] or prev_close > final_upper[i - 1]:
            final_upper[i] = bu[i]
        else:
            final_upper[i] = final_upper[i - 1]

        if bl[i] > final_lower[i - 1] or prev_close < final_lower[i - 1]:
            final_lower[i] = bl[i]
        else:
            final_lower[i] = final_lower[i - 1]

        if direction[i - 1] == -1.0 and close[i] <= final_upper[i]:
            line[i] = final_upper[i]
            direction[i] = -1.0
        elif direction[i - 1] == -1.0 and close[i] > final_upper[i]:
            line[i] = final_lower[i]
            direction[i] = 1.0
        elif direction[i - 1] == 1.0 and close[i] >= final_lower[i]:
            line[i] = final_lower[i]
            direction[i] = 1.0
        else:
            line[i] = final_upper[i]
            direction[i] = -1.0

    return pd.DataFrame({"supertrend": line, "direction": direction}, index=index)


def vwap(df: pd.DataFrame) -> pd.Series:
    """Session-anchored VWAP: cumulative (typical price * volume) / cumulative volume.

    Resets at the start of each trading session, grouped by the IST
    calendar date of `df.index` (a tz-aware DatetimeIndex per
    `data/historical_store.py`).
    """
    typical_price = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = typical_price * df["volume"]
    session = df.index.normalize()
    cum_pv = pv.groupby(session).cumsum()
    cum_vol = df["volume"].groupby(session).cumsum()
    return cum_pv / cum_vol
