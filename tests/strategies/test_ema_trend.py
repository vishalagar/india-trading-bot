"""Tests for strategies/ema_trend.py (T12, Section 1.3)."""
from __future__ import annotations

import math
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradingbot.core.clock import SimClock
from tradingbot.core.config import EventsConfig, load_settings
from tradingbot.core.enums import (
    FiiBias,
    InstrumentType,
    ProductType,
    Side,
    SignalKind,
    TrendRegime,
    VixRegime,
)
from tradingbot.core.models import Instrument, Position, RegimeState, round_to_tick
from tradingbot.indicators import ta
from tradingbot.strategies import registry
from tradingbot.strategies.base import StrategyContext
from tradingbot.strategies.ema_trend import EmaTrendParams, EmaTrendStrategy

IST = ZoneInfo("Asia/Kolkata")
AS_OF = datetime(2024, 6, 18, 16, 0, tzinfo=IST)  # EOD timestamp for on_eod (a trading day)
SYMBOL = "NIFTY"


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _df(closes: list[float], volume: int = 1_200_000) -> pd.DataFrame:
    index = pd.date_range(end=AS_OF, periods=len(closes), freq="D")
    df = pd.DataFrame(
        {
            "open": closes,
            "high": closes,
            "low": closes,
            "close": closes,
            "volume": [volume] * len(closes),
        },
        index=index,
    )
    df.index.name = "ts"
    return df


def _instrument(symbol: str = SYMBOL, kite_token: int = 256265) -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=kite_token,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=50,
        tick_size=Decimal("0.05"),
        underlying=symbol,
    )


# V-shape: 80-bar decline then 20-bar sharp rise. On bar 92 (the last of the
# first 93 bars), EMA20 crosses above EMA50: ema20=739.6561, ema50=739.1186,
# adx14=69.179, atr14=14.2761, close=865 > ema20 -- qualifying long entry.
_PHASE1 = [1000.0 - 5 * i for i in range(80)]
_PHASE2 = [_PHASE1[-1] + 20.0 * (i + 1) for i in range(20)]
_LONG_FULL = _PHASE1 + _PHASE2
LONG_ENTRY_CLOSES = _LONG_FULL[:93]

# One more bar (close=700) pulls EMA20 below EMA50 -- a fresh cross-below on
# bar 93: ema20=735.8793, ema50=737.5845, adx14=64.829, atr14=25.0421,
# close=700 < ema20 -- qualifying short entry.
PULLBACK_SHORT_ENTRY_CLOSES = LONG_ENTRY_CLOSES + [700.0]

# Same V-shape extended to 97 bars: the only EMA20/EMA50 cross (bar 92) is now
# 4 sessions in the past, outside cross_lookback_sessions=3. adx14=71.759,
# close=945 > ema20=798.326 -- correct side, ADX high, but cross too old.
CROSS_TOO_OLD_CLOSES = _LONG_FULL[:97]

# Gentle sine oscillation: EMA20 crosses above EMA50 on the last bar, but
# adx14=18.51 < 22 -- chop, no real trend.
CHOP_LOW_ADX_CLOSES = [1000 + 3 * math.sin(2 * math.pi * i / 16) for i in range(84)]

# Flat series: EMA50 (50-period) is NaN at 30 bars (no signal-exit cross
# possible) and Supertrend settles at close=100 (ATR=0) -- a neutral base for
# rollover tests.
FLAT_CLOSES = [100.0] * 30


def _regime(*, expiry_instruments: tuple[str, ...] = ()) -> RegimeState:
    return RegimeState(
        date=AS_OF,
        vix_regime=VixRegime.NORMAL,
        trend_regime=TrendRegime.RANGING,
        fii_bias=FiiBias.NEUTRAL,
        nifty_close=Decimal("24000"),
        nifty_sma200=Decimal("23000"),
        adx_value=Decimal("18"),
        vix_close=Decimal("15"),
        fii_net_flow_5d=Decimal("0"),
        expiry_instruments=list(expiry_instruments),
    )


def _ctx(
    *,
    regime: RegimeState | None = None,
    candles: dict | None = None,
    positions: tuple = (),
    instrument_map: dict | None = None,
    next_month_instrument_map: dict | None = None,
    events: EventsConfig | None = None,
) -> StrategyContext:
    return StrategyContext(
        clock=SimClock(AS_OF),
        regime=regime or _regime(),
        positions=positions,
        candles=candles or {},
        params=EmaTrendParams(),
        instrument_map=instrument_map or {SYMBOL: _instrument()},
        next_month_instrument_map=next_month_instrument_map or {},
        events=events or EventsConfig(rbi_policy_dates=[], union_budget_dates=[], election_result_dates=[]),
    )


def _strategy(**overrides) -> EmaTrendStrategy:
    return EmaTrendStrategy(params=EmaTrendParams(**overrides), instruments=[SYMBOL])


def _position(
    *,
    side: Side = Side.BUY,
    current_stop_price: Decimal = Decimal("90"),
    instrument: Instrument | None = None,
) -> Position:
    return Position(
        instrument=instrument or _instrument(),
        side=side,
        qty=50,
        avg_entry_price=Decimal("100"),
        initial_stop_price=Decimal("90"),
        current_stop_price=current_stop_price,
        strategy_name="EMA_TREND",
        product=ProductType.NRML,
        ts_opened=AS_OF,
    )


# ---------------------------------------------------------------------------
# Entries
# ---------------------------------------------------------------------------


def test_long_entry_signal() -> None:
    strategy = _strategy()
    df = _df(LONG_ENTRY_CLOSES)
    instrument = _instrument()
    ctx = _ctx(candles={SYMBOL: df}, instrument_map={SYMBOL: instrument})

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.ENTRY
    assert sig.side == Side.BUY
    assert sig.strategy_name == "EMA_TREND"

    last_close = Decimal("865.0")
    atr14 = Decimal(str(ta.atr(df, 14).iloc[-1]))
    expected_ref = round_to_tick(last_close * Decimal("1.0005"), instrument.tick_size)
    expected_stop = round_to_tick(last_close - Decimal("2.0") * atr14, instrument.tick_size)
    assert sig.ref_price == expected_ref
    assert sig.stop_price == expected_stop
    assert sig.ts == AS_OF


def test_short_entry_signal() -> None:
    strategy = _strategy()
    df = _df(PULLBACK_SHORT_ENTRY_CLOSES)
    instrument = _instrument()
    ctx = _ctx(candles={SYMBOL: df}, instrument_map={SYMBOL: instrument})

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.ENTRY
    assert sig.side == Side.SELL

    last_close = Decimal("700.0")
    atr14 = Decimal(str(ta.atr(df, 14).iloc[-1]))
    expected_ref = round_to_tick(last_close * Decimal("0.9995"), instrument.tick_size)
    expected_stop = round_to_tick(last_close + Decimal("2.0") * atr14, instrument.tick_size)
    assert sig.ref_price == expected_ref
    assert sig.stop_price == expected_stop


def test_no_entry_when_adx_below_threshold() -> None:
    strategy = _strategy()
    df = _df(CHOP_LOW_ADX_CLOSES)
    ctx = _ctx(candles={SYMBOL: df})

    assert strategy.on_eod(ctx) == []


def test_no_entry_when_cross_too_old() -> None:
    strategy = _strategy()
    df = _df(CROSS_TOO_OLD_CLOSES)
    ctx = _ctx(candles={SYMBOL: df})

    assert strategy.on_eod(ctx) == []


def test_no_entry_in_pre_event_window() -> None:
    strategy = _strategy()
    df = _df(LONG_ENTRY_CLOSES)
    # AS_OF=2024-06-18 is exactly 2 trading days before 2024-06-20 ->
    # pre_event_buffer_sessions=2 blocks this otherwise-qualifying entry.
    events = EventsConfig(
        rbi_policy_dates=[],
        union_budget_dates=[date(2024, 6, 20)],
        election_result_dates=[],
    )
    ctx = _ctx(candles={SYMBOL: df}, events=events)

    assert strategy.on_eod(ctx) == []


def test_no_entry_when_position_already_open() -> None:
    strategy = _strategy()
    df = _df(LONG_ENTRY_CLOSES)
    # Supertrend(10,3)=816.45 here; a stop already above that never loosens,
    # and today's EMA cross is "above" (not "below"), so neither the
    # trailing-stop nor the signal-exit fires -- on_eod is a clean no-op
    # despite this series otherwise qualifying for a fresh BUY entry.
    position = _position(side=Side.BUY, current_stop_price=Decimal("820"))
    ctx = _ctx(candles={SYMBOL: df}, positions=(position,))

    assert strategy.on_eod(ctx) == []


# ---------------------------------------------------------------------------
# Signal exits (opposite EMA cross)
# ---------------------------------------------------------------------------


def test_signal_exit_long_on_opposite_cross() -> None:
    strategy = _strategy()
    df = _df(PULLBACK_SHORT_ENTRY_CLOSES)
    position = _position(side=Side.BUY, current_stop_price=Decimal("600"))
    ctx = _ctx(candles={SYMBOL: df}, positions=(position,))

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.EXIT
    assert sig.side == Side.BUY
    assert "crossed below" in sig.reason.lower()

    last_close = Decimal("700.0")
    expected_ref = round_to_tick(last_close * Decimal("0.9995"), position.instrument.tick_size)
    assert sig.ref_price == expected_ref


def test_signal_exit_short_on_opposite_cross() -> None:
    strategy = _strategy()
    df = _df(LONG_ENTRY_CLOSES)
    position = _position(side=Side.SELL, current_stop_price=Decimal("950"))
    ctx = _ctx(candles={SYMBOL: df}, positions=(position,))

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.EXIT
    assert sig.side == Side.SELL
    assert "crossed above" in sig.reason.lower()

    last_close = Decimal("865.0")
    expected_ref = round_to_tick(last_close * Decimal("1.0005"), position.instrument.tick_size)
    assert sig.ref_price == expected_ref


# ---------------------------------------------------------------------------
# Trailing stop (Supertrend, never loosens)
# ---------------------------------------------------------------------------


def test_trailing_stop_tightens_for_long_position() -> None:
    strategy = _strategy()
    df = _df(LONG_ENTRY_CLOSES)
    # Supertrend(10,3)=816.45 here; a current stop below that tightens up to it.
    position = _position(side=Side.BUY, current_stop_price=Decimal("800"))
    ctx = _ctx(candles={SYMBOL: df}, positions=(position,))

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.MODIFY
    assert sig.stop_price == Decimal("816.45")
    assert sig.target_price == position.target_price


def test_trailing_stop_does_not_loosen_for_long_position() -> None:
    strategy = _strategy()
    df = _df(LONG_ENTRY_CLOSES)
    # Supertrend(10,3)=816.45 here; a current stop already above that must not
    # be loosened back down to it.
    position = _position(side=Side.BUY, current_stop_price=Decimal("820"))
    ctx = _ctx(candles={SYMBOL: df}, positions=(position,))

    assert strategy.on_eod(ctx) == []


def test_trailing_stop_tightens_for_short_position() -> None:
    strategy = _strategy()
    df = _df(PULLBACK_SHORT_ENTRY_CLOSES)
    # Supertrend(10,3)=793.20 here; a current stop above that tightens down to it.
    position = _position(side=Side.SELL, current_stop_price=Decimal("800"))
    ctx = _ctx(candles={SYMBOL: df}, positions=(position,))

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.MODIFY
    assert sig.stop_price == Decimal("793.20")


def test_trailing_stop_does_not_loosen_for_short_position() -> None:
    strategy = _strategy()
    df = _df(PULLBACK_SHORT_ENTRY_CLOSES)
    # Supertrend(10,3)=793.20 here; a current stop already below that must not
    # be loosened back up to it.
    position = _position(side=Side.SELL, current_stop_price=Decimal("790"))
    ctx = _ctx(candles={SYMBOL: df}, positions=(position,))

    assert strategy.on_eod(ctx) == []


# ---------------------------------------------------------------------------
# Rollover (Section 1.3: expiry day - 1 -> close current month, open next month)
# ---------------------------------------------------------------------------


def test_rollover_emits_exit_and_entry_for_next_month() -> None:
    strategy = _strategy()
    df = _df(FLAT_CLOSES)
    current = _instrument(kite_token=111)
    next_month = _instrument(kite_token=222)
    position = _position(side=Side.BUY, current_stop_price=Decimal("100"), instrument=current)
    ctx = _ctx(
        candles={SYMBOL: df},
        positions=(position,),
        regime=_regime(expiry_instruments=(SYMBOL,)),
        next_month_instrument_map={SYMBOL: next_month},
    )

    signals = strategy.on_eod(ctx)

    assert len(signals) == 2
    exit_sig, entry_sig = signals
    assert exit_sig.kind == SignalKind.EXIT
    assert exit_sig.instrument == current
    assert exit_sig.side == Side.BUY

    assert entry_sig.kind == SignalKind.ENTRY
    assert entry_sig.instrument == next_month
    assert entry_sig.side == Side.BUY
    assert entry_sig.stop_price == position.current_stop_price


def test_rollover_skipped_without_next_month_instrument() -> None:
    strategy = _strategy()
    df = _df(FLAT_CLOSES)
    position = _position(side=Side.BUY, current_stop_price=Decimal("100"))
    ctx = _ctx(
        candles={SYMBOL: df},
        positions=(position,),
        regime=_regime(expiry_instruments=(SYMBOL,)),
    )

    assert strategy.on_eod(ctx) == []


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_registers_as_ema_trend() -> None:
    registry.discover_strategies()
    assert registry.get_strategy_class("EMA_TREND") is EmaTrendStrategy
    assert EmaTrendStrategy.name == "EMA_TREND"


def test_strategies_yaml_ema_trend_params_validate() -> None:
    settings = load_settings()
    block = settings.strategies["EMA_TREND"]

    params = EmaTrendParams(**block.params)

    assert params.ema_fast == 20
    assert params.ema_slow == 50
    assert params.adx_period == 14
    assert params.adx_min_threshold == pytest.approx(22)
    assert params.atr_period == 14
    assert params.atr_stop_multiplier == pytest.approx(2.0)
    assert params.supertrend_period == 10
    assert params.supertrend_multiplier == pytest.approx(3.0)
    assert params.cross_lookback_sessions == 3
