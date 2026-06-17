"""Tests for regime/regime_engine.py (T08, Section 1.4)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradingbot.core.config import EventsConfig
from tradingbot.core.enums import FiiBias, InstrumentType, TrendRegime, VixRegime
from tradingbot.core.models import Instrument
from tradingbot.regime import regime_engine

IST = ZoneInfo("Asia/Kolkata")


def _events(blackout_dates: list[date] | None = None) -> EventsConfig:
    return EventsConfig(
        rbi_policy_dates=blackout_dates or [],
        union_budget_dates=[],
        election_result_dates=[],
    )


def _nifty_df(n: int, *, trend: bool) -> pd.DataFrame:
    """`n`-bar synthetic NIFTY daily candle DataFrame.

    `trend=True` -> monotonic uptrend (drives ADX high once warmed up).
    `trend=False` -> bounded oscillation (drives ADX low once warmed up).
    """
    index = pd.date_range("2024-01-01", periods=n, freq="D", tz=IST)
    if trend:
        close = [100.0 + i * 1.0 for i in range(n)]
    else:
        # Bar-to-bar zigzag: alternating up/down moves cancel out in the
        # Wilder +DM/-DM smoothing, keeping ADX low (RANGING).
        close = [100.0 + (0.5 if i % 2 == 0 else -0.5) for i in range(n)]
    df = pd.DataFrame(
        {
            "open": [c - 0.5 for c in close],
            "high": [c + 1.0 for c in close],
            "low": [c - 1.0 for c in close],
            "close": close,
            "volume": [1000] * n,
        },
        index=index,
    )
    df.index.name = "ts"
    return df


def _instrument(
    symbol: str,
    *,
    instrument_type: InstrumentType,
    underlying: str | None,
    expiry: datetime | None,
) -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=instrument_type,
        exchange="NFO",
        underlying=underlying,
        expiry=expiry,
    )


# ---------------------------------------------------------------------------
# _trend_regime hysteresis
# ---------------------------------------------------------------------------


class TestTrendRegimeHysteresis:
    def test_high_adx_is_trending_regardless_of_prev(self):
        assert regime_engine._trend_regime(30.0, TrendRegime.RANGING) == TrendRegime.TRENDING
        assert regime_engine._trend_regime(25.0, TrendRegime.RANGING) == TrendRegime.TRENDING

    def test_low_adx_is_ranging_regardless_of_prev(self):
        assert regime_engine._trend_regime(15.0, TrendRegime.TRENDING) == TrendRegime.RANGING
        assert regime_engine._trend_regime(19.99, TrendRegime.TRENDING) == TrendRegime.RANGING

    def test_band_holds_previous_state(self):
        assert regime_engine._trend_regime(22.0, TrendRegime.TRENDING) == TrendRegime.TRENDING
        assert regime_engine._trend_regime(22.0, TrendRegime.RANGING) == TrendRegime.RANGING

    def test_warmup_none_holds_previous_state(self):
        assert regime_engine._trend_regime(None, TrendRegime.TRENDING) == TrendRegime.TRENDING
        assert regime_engine._trend_regime(None, TrendRegime.RANGING) == TrendRegime.RANGING


# ---------------------------------------------------------------------------
# compute() — input validation
# ---------------------------------------------------------------------------


def test_compute_raises_if_no_candle_for_date():
    df = _nifty_df(10, trend=True)
    with pytest.raises(ValueError, match="No NIFTY daily candle"):
        regime_engine.compute(
            as_of=date(2099, 1, 1),
            nifty_daily=df,
            vix_close=15.0,
            fii_flow_5d=0.0,
            events=_events(),
        )


# ---------------------------------------------------------------------------
# compute() — warm-up (insufficient history for SMA200 / ADX)
# ---------------------------------------------------------------------------


def test_compute_warmup_sma200_and_adx_are_none():
    df = _nifty_df(10, trend=True)
    as_of = df.index[-1].date()
    state = regime_engine.compute(
        as_of=as_of,
        nifty_daily=df,
        vix_close=15.0,
        fii_flow_5d=1000.0,
        events=_events(),
        prev_trend_regime=TrendRegime.TRENDING,
    )
    assert state.nifty_sma200 is None
    assert state.adx_value is None
    # ADX warm-up -> hysteresis holds the injected previous state.
    assert state.trend_regime == TrendRegime.TRENDING


# ---------------------------------------------------------------------------
# compute() — full history
# ---------------------------------------------------------------------------


def test_compute_full_history_trending():
    df = _nifty_df(250, trend=True)
    as_of = df.index[-1].date()
    state = regime_engine.compute(
        as_of=as_of,
        nifty_daily=df,
        vix_close=15.0,
        fii_flow_5d=0.0,
        events=_events(),
        prev_trend_regime=TrendRegime.RANGING,
    )
    assert state.nifty_close == Decimal(str(df["close"].iloc[-1]))
    assert state.nifty_sma200 is not None
    assert state.adx_value is not None
    # A pure monotonic uptrend pushes ADX well above the TRENDING threshold.
    assert state.adx_value >= Decimal(str(regime_engine.ADX_TREND_ON))
    assert state.trend_regime == TrendRegime.TRENDING


def test_compute_full_history_ranging():
    df = _nifty_df(250, trend=False)
    as_of = df.index[-1].date()
    state = regime_engine.compute(
        as_of=as_of,
        nifty_daily=df,
        vix_close=15.0,
        fii_flow_5d=0.0,
        events=_events(),
        prev_trend_regime=TrendRegime.TRENDING,
    )
    assert state.adx_value is not None
    # An oscillating series keeps ADX low -> hysteresis reverts to RANGING.
    assert state.adx_value < Decimal(str(regime_engine.ADX_TREND_OFF))
    assert state.trend_regime == TrendRegime.RANGING


# ---------------------------------------------------------------------------
# compute() — VIX / FII / event / expiry wiring
# ---------------------------------------------------------------------------


def test_compute_vix_regime_wiring():
    df = _nifty_df(10, trend=True)
    as_of = df.index[-1].date()

    panic = regime_engine.compute(as_of=as_of, nifty_daily=df, vix_close=30.0, fii_flow_5d=None, events=_events())
    low = regime_engine.compute(as_of=as_of, nifty_daily=df, vix_close=10.0, fii_flow_5d=None, events=_events())

    assert panic.vix_regime == VixRegime.PANIC
    assert panic.vix_close == Decimal("30.0")
    assert low.vix_regime == VixRegime.LOW


def test_compute_fii_bias_wiring():
    df = _nifty_df(10, trend=True)
    as_of = df.index[-1].date()

    positive = regime_engine.compute(as_of=as_of, nifty_daily=df, vix_close=15.0, fii_flow_5d=4000.0, events=_events())
    negative = regime_engine.compute(as_of=as_of, nifty_daily=df, vix_close=15.0, fii_flow_5d=-4000.0, events=_events())
    unavailable = regime_engine.compute(as_of=as_of, nifty_daily=df, vix_close=15.0, fii_flow_5d=None, events=_events())

    assert positive.fii_bias == FiiBias.POSITIVE
    assert positive.fii_net_flow_5d == Decimal("4000.0")
    assert negative.fii_bias == FiiBias.NEGATIVE
    assert unavailable.fii_bias == FiiBias.NEUTRAL
    assert unavailable.fii_net_flow_5d == Decimal("0")


def test_compute_event_blackout_wiring():
    df = _nifty_df(10, trend=True)
    as_of = df.index[-1].date()
    events = _events(blackout_dates=[as_of])

    blackout = regime_engine.compute(as_of=as_of, nifty_daily=df, vix_close=15.0, fii_flow_5d=0.0, events=events)
    clear = regime_engine.compute(as_of=as_of, nifty_daily=df, vix_close=15.0, fii_flow_5d=0.0, events=_events())

    assert blackout.is_event_blackout is True
    assert clear.is_event_blackout is False


def test_compute_expiry_instruments_passthrough():
    df = _nifty_df(10, trend=True)
    as_of = df.index[-1].date()
    state = regime_engine.compute(
        as_of=as_of,
        nifty_daily=df,
        vix_close=15.0,
        fii_flow_5d=0.0,
        events=_events(),
        expiry_instruments=["BANKNIFTY", "NIFTY"],
    )
    assert state.expiry_instruments == ["BANKNIFTY", "NIFTY"]
    assert state.date == datetime(as_of.year, as_of.month, as_of.day, tzinfo=IST)


# ---------------------------------------------------------------------------
# expiring_underlyings
# ---------------------------------------------------------------------------


class TestExpiringUnderlyings:
    def test_filters_to_futures_expiring_on_date(self):
        target = date(2024, 1, 25)
        instruments = [
            _instrument("NIFTY24JANFUT", instrument_type=InstrumentType.FUTURES, underlying="NIFTY",
                        expiry=datetime(2024, 1, 25, tzinfo=IST)),
            _instrument("BANKNIFTY24JANFUT", instrument_type=InstrumentType.FUTURES, underlying="BANKNIFTY",
                        expiry=datetime(2024, 1, 25, tzinfo=IST)),
            # different expiry date -> excluded
            _instrument("NIFTY24FEBFUT", instrument_type=InstrumentType.FUTURES, underlying="NIFTY",
                        expiry=datetime(2024, 2, 29, tzinfo=IST)),
            # not a future -> excluded
            _instrument("RELIANCE", instrument_type=InstrumentType.EQUITY, underlying=None, expiry=None),
            # index -> excluded
            _instrument("NIFTY 50", instrument_type=InstrumentType.INDEX, underlying=None, expiry=None),
        ]
        assert regime_engine.expiring_underlyings(instruments, target) == ["BANKNIFTY", "NIFTY"]

    def test_no_matches_returns_empty_list(self):
        instruments = [
            _instrument("NIFTY24FEBFUT", instrument_type=InstrumentType.FUTURES, underlying="NIFTY",
                        expiry=datetime(2024, 2, 29, tzinfo=IST)),
        ]
        assert regime_engine.expiring_underlyings(instruments, date(2024, 1, 25)) == []

    def test_deduplicates_same_underlying(self):
        target = date(2024, 1, 25)
        instruments = [
            _instrument("NIFTY24JANFUT", instrument_type=InstrumentType.FUTURES, underlying="NIFTY",
                        expiry=datetime(2024, 1, 25, tzinfo=IST)),
            _instrument("NIFTY24JANFUT2", instrument_type=InstrumentType.FUTURES, underlying="NIFTY",
                        expiry=datetime(2024, 1, 25, tzinfo=IST)),
        ]
        assert regime_engine.expiring_underlyings(instruments, target) == ["NIFTY"]
