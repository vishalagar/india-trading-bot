"""Regime engine — T08 (Section 1.4).

Computed once per day after 18:30 IST from EOD data and consumed by all
strategies the next session. Pure (Section 2.2): `compute()` and
`expiring_underlyings()` take pre-loaded data and perform no network, clock,
or env-var access. The caller (live runner / backtest engine) is responsible
for loading NIFTY daily candles, the latest India VIX close, the rolling FII
flow, and the instrument-master snapshot before calling `compute()`.

ADX trend-regime hysteresis (state becomes TRENDING when ADX >= 25, reverts
to RANGING only when ADX < 20) must persist across runs. T16's SQLite journal
does not exist yet, so `compute()` takes the previous day's `TrendRegime` as
an injectable parameter (`prev_trend_regime`); the caller is responsible for
persisting `RegimeState.trend_regime` and feeding it back in.
# PLAN GAP: chose an injectable last-state parameter over a stub persistence
# layer because T16 doesn't exist yet — review once portfolio/persistence.py
# (T16) lands and wire this through the journal instead.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Sequence
from zoneinfo import ZoneInfo

import pandas as pd

from tradingbot.core.config import EventsConfig
from tradingbot.core.enums import InstrumentType, TrendRegime
from tradingbot.core.models import Instrument, RegimeState
from tradingbot.data.nse_public import fii_bias
from tradingbot.data.vix import vix_regime
from tradingbot.indicators import ta

IST = ZoneInfo("Asia/Kolkata")

# Section 1.4: ADX(14) hysteresis thresholds.
ADX_TREND_ON = 25.0
ADX_TREND_OFF = 20.0

# Section 1.4 / T08: indicator periods for the regime engine's NIFTY inputs.
SMA200_PERIOD = 200
ADX_PERIOD = 14


def _trend_regime(adx_value: Optional[float], prev: TrendRegime) -> TrendRegime:
    """ADX(14) hysteresis (Section 1.4).

    TRENDING once ADX >= 25; reverts to RANGING only once ADX < 20. In the
    20-25 band — and during the ADX warm-up, when `adx_value` is `None` —
    the previous regime is held unchanged.
    """
    if adx_value is None:
        return prev
    if adx_value >= ADX_TREND_ON:
        return TrendRegime.TRENDING
    if adx_value < ADX_TREND_OFF:
        return TrendRegime.RANGING
    return prev


def expiring_underlyings(instruments: Sequence[Instrument], as_of: date) -> list[str]:
    """Return the sorted, de-duplicated FUTURES underlyings expiring on `as_of`.

    Section 1.4: "Event flags from ... plus auto-derived expiry dates from
    the instrument master." `instruments` is the caller's already-loaded
    instrument-master snapshot (Section 2.2 I/O boundary).
    """
    return sorted(
        {
            i.underlying
            for i in instruments
            if i.instrument_type == InstrumentType.FUTURES
            and i.expiry is not None
            and i.underlying is not None
            and i.expiry.astimezone(IST).date() == as_of
        }
    )


def compute(
    as_of: date,
    nifty_daily: pd.DataFrame,
    vix_close: float,
    fii_flow_5d: Optional[float],
    events: EventsConfig,
    expiry_instruments: Sequence[str] = (),
    prev_trend_regime: TrendRegime = TrendRegime.RANGING,
) -> RegimeState:
    """Compute the `RegimeState` for `as_of` (Section 1.4).

    Args:
        as_of: the EOD date this regime applies to (consumed next session).
        nifty_daily: NIFTY 50 daily candle DataFrame (historical_store
            layout — float64 OHLCV, IST `DatetimeIndex` named "ts"),
            containing at least the bar for `as_of` and enough history for
            SMA200/ADX(14) warm-up.
        vix_close: India VIX daily close for `as_of`.
        fii_flow_5d: rolling 5-session FII net cash-equity flow (₹ crore)
            ending on or before `as_of`, or `None` if fewer than 5 sessions
            are cached (degrades to `FiiBias.NEUTRAL`, per T06).
        events: parsed `events.yaml` (RBI/Budget/election blackout dates).
        expiry_instruments: FUTURES underlyings expiring on `as_of` (see
            `expiring_underlyings`).
        prev_trend_regime: the previous session's `TrendRegime`, for ADX
            hysteresis. Defaults to RANGING (first-ever run / no journal).

    Raises:
        ValueError: if `nifty_daily` has no bar dated `as_of`.
    """
    todays_rows = nifty_daily.loc[nifty_daily.index.date == as_of]
    if todays_rows.empty:
        raise ValueError(f"No NIFTY daily candle for {as_of}")
    nifty_close = Decimal(str(todays_rows["close"].iloc[-1]))

    history = nifty_daily.loc[nifty_daily.index.date <= as_of]

    sma200_value = ta.sma(history["close"], SMA200_PERIOD).iloc[-1]
    nifty_sma200 = None if pd.isna(sma200_value) else Decimal(str(sma200_value))

    adx_raw = ta.adx(history, ADX_PERIOD)["adx"].iloc[-1]
    adx_value: Optional[float] = None if pd.isna(adx_raw) else float(adx_raw)

    return RegimeState(
        date=datetime(as_of.year, as_of.month, as_of.day, tzinfo=IST),
        vix_regime=vix_regime(vix_close),
        trend_regime=_trend_regime(adx_value, prev_trend_regime),
        fii_bias=fii_bias(fii_flow_5d),
        nifty_close=nifty_close,
        nifty_sma200=nifty_sma200,
        adx_value=None if adx_value is None else Decimal(str(adx_value)),
        vix_close=Decimal(str(vix_close)),
        # PLAN GAP: RegimeState.fii_net_flow_5d is non-Optional Decimal, but
        # T06's fii_net_flow_5d() returns None when <5 sessions are cached.
        # Chose 0 (consistent with the NEUTRAL bias fii_bias(None) already
        # returns) — review if a distinct "unavailable" marker is needed.
        fii_net_flow_5d=Decimal("0") if fii_flow_5d is None else Decimal(str(fii_flow_5d)),
        is_event_blackout=events.is_blackout(as_of),
        expiry_instruments=list(expiry_instruments),
    )
