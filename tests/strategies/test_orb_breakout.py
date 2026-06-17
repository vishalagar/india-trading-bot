"""Tests for strategies/orb_breakout.py (T10, Section 1.1)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradingbot.core.clock import SimClock
from tradingbot.core.config import load_settings
from tradingbot.core.enums import (
    FiiBias,
    InstrumentType,
    ProductType,
    Side,
    SignalKind,
    TrendRegime,
    VixRegime,
)
from tradingbot.core.models import Candle, Instrument, Position, RegimeState, round_to_tick
from tradingbot.strategies import registry
from tradingbot.strategies.base import StrategyContext
from tradingbot.strategies.orb_breakout import OrbBreakoutParams, OrbBreakoutStrategy

IST = ZoneInfo("Asia/Kolkata")
SYMBOL = "NIFTY"


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _ts(hour: int, minute: int) -> datetime:
    return datetime(2025, 1, 6, hour, minute, tzinfo=IST)


def _candle(hour: int, minute: int, o, hi, lo, c, v: int, symbol: str = SYMBOL) -> Candle:
    return Candle(
        symbol=symbol,
        ts=_ts(hour, minute),
        open=Decimal(str(o)),
        high=Decimal(str(hi)),
        low=Decimal(str(lo)),
        close=Decimal(str(c)),
        volume=v,
    )


# Opening range (09:15-09:30): or_high=24050, or_low=23950 -> R=100,
# V_OR = (10000+12000+8000)/3 = 10000. P_prev=24000 -> or_pct=100/24000≈0.417%
# (within [0.15%, 0.60%]).
OR_CANDLES = [
    _candle(9, 15, 23980, 24030, 23970, 24000, 10000),
    _candle(9, 20, 24000, 24050, 23990, 24010, 12000),
    _candle(9, 25, 24010, 24020, 23950, 23980, 8000),
]


def _instrument(symbol: str = SYMBOL) -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=256265,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=50,
        tick_size=Decimal("0.05"),
        underlying=symbol,
    )


def _prev_close_df(close_value: str, symbol: str = SYMBOL) -> pd.DataFrame:
    index = pd.DatetimeIndex([datetime(2025, 1, 5, 15, 25, tzinfo=IST)], name="ts")
    return pd.DataFrame(
        {
            "open": [float(close_value)],
            "high": [float(close_value)],
            "low": [float(close_value)],
            "close": [float(close_value)],
            "volume": [100000],
        },
        index=index,
    )


def _regime(
    *,
    vix_close: Decimal = Decimal("15"),
    is_event_blackout: bool = False,
    expiry_instruments: tuple[str, ...] = (),
) -> RegimeState:
    return RegimeState(
        date=datetime(2025, 1, 5, tzinfo=IST),
        vix_regime=VixRegime.NORMAL,
        trend_regime=TrendRegime.RANGING,
        fii_bias=FiiBias.NEUTRAL,
        nifty_close=Decimal("24000"),
        nifty_sma200=Decimal("23500"),
        adx_value=Decimal("18"),
        vix_close=vix_close,
        fii_net_flow_5d=Decimal("0"),
        is_event_blackout=is_event_blackout,
        expiry_instruments=list(expiry_instruments),
    )


def _ctx(
    *,
    regime: RegimeState | None = None,
    candles: dict | None = None,
    positions: tuple = (),
    instrument_map: dict | None = None,
) -> StrategyContext:
    return StrategyContext(
        clock=SimClock(_ts(9, 30)),
        regime=regime or _regime(),
        positions=positions,
        candles=candles if candles is not None else {SYMBOL: _prev_close_df("24000")},
        params=OrbBreakoutParams(),
        instrument_map=instrument_map if instrument_map is not None else {SYMBOL: _instrument()},
    )


def _strategy() -> OrbBreakoutStrategy:
    return OrbBreakoutStrategy(params=OrbBreakoutParams(), instruments=[SYMBOL])


def _build_or(strategy: OrbBreakoutStrategy, ctx: StrategyContext, candles=OR_CANDLES) -> None:
    for candle in candles:
        assert strategy.on_candle(ctx, candle) == []


# ---------------------------------------------------------------------------
# Opening range + pre-conditions
# ---------------------------------------------------------------------------


def test_or_formation_produces_no_signals_and_enables_strategy() -> None:
    strategy = _strategy()
    ctx = _ctx()

    _build_or(strategy, ctx)

    state = strategy._day_state[SYMBOL]
    assert state.on is True
    assert state.or_high == Decimal("24050")
    assert state.or_low == Decimal("23950")
    assert state.or_range == Decimal("100")
    assert state.v_or == Decimal("10000")


def test_or_width_too_narrow_disables_strategy() -> None:
    strategy = _strategy()
    ctx = _ctx()
    narrow = [
        _candle(9, 15, 24000, 24005, 23998, 24002, 10000),
        _candle(9, 20, 24002, 24006, 23999, 24003, 12000),
        _candle(9, 25, 24003, 24007, 24000, 24001, 8000),
    ]
    _build_or(strategy, ctx, narrow)

    assert strategy._day_state[SYMBOL].on is False
    # Even a clear breakout produces no signal once the strategy is OFF.
    breakout = _candle(9, 30, 24010, 24400, 24005, 24390, 20000)
    assert strategy.on_candle(ctx, breakout) == []


def test_or_width_too_wide_disables_strategy() -> None:
    strategy = _strategy()
    ctx = _ctx()
    wide = [
        _candle(9, 15, 23900, 24080, 23850, 24000, 10000),
        _candle(9, 20, 24000, 24100, 23900, 24010, 12000),
        _candle(9, 25, 24010, 24090, 23800, 23980, 8000),
    ]
    _build_or(strategy, ctx, wide)

    assert strategy._day_state[SYMBOL].on is False


def test_vix_out_of_range_disables_strategy() -> None:
    strategy = _strategy()
    ctx = _ctx(regime=_regime(vix_close=Decimal("10")))

    _build_or(strategy, ctx)

    assert strategy._day_state[SYMBOL].on is False


def test_expiry_day_disables_strategy() -> None:
    strategy = _strategy()
    ctx = _ctx(regime=_regime(expiry_instruments=(SYMBOL,)))

    _build_or(strategy, ctx)

    assert strategy._day_state[SYMBOL].on is False


def test_event_blackout_disables_strategy() -> None:
    strategy = _strategy()
    ctx = _ctx(regime=_regime(is_event_blackout=True))

    _build_or(strategy, ctx)

    assert strategy._day_state[SYMBOL].on is False


def test_no_previous_close_disables_strategy() -> None:
    strategy = _strategy()
    ctx = _ctx(candles={})

    _build_or(strategy, ctx)

    assert strategy._day_state[SYMBOL].on is False


def test_missing_open_candle_is_data_gap_off_for_day() -> None:
    strategy = _strategy()
    ctx = _ctx()

    # First candle of the day is the 09:20 bar, not 09:15 -> data gap.
    gap_candles = [
        _candle(9, 20, 24000, 24050, 23990, 24010, 12000),
        _candle(9, 25, 24010, 24020, 23950, 23980, 8000),
    ]
    for candle in gap_candles:
        assert strategy.on_candle(ctx, candle) == []

    state = strategy._day_state[SYMBOL]
    assert state.gap is True
    assert state.on is False

    # Any later candle is a no-op for the rest of the day.
    breakout = _candle(9, 30, 24010, 24400, 24005, 24390, 20000)
    assert strategy.on_candle(ctx, breakout) == []


# ---------------------------------------------------------------------------
# Entry rules
# ---------------------------------------------------------------------------


def test_long_breakout_signal() -> None:
    strategy = _strategy()
    ctx = _ctx()
    _build_or(strategy, ctx)

    breakout = _candle(9, 30, 24050, 24090, 24040, 24080, 16000)
    signals = strategy.on_candle(ctx, breakout)

    assert len(signals) == 1
    sig = signals[0]
    instrument = _instrument()
    assert sig.kind == SignalKind.ENTRY
    assert sig.side == Side.BUY
    assert sig.strategy_name == "ORB_15"
    assert sig.ref_price == round_to_tick(Decimal("24080") * Decimal("1.0005"), instrument.tick_size)
    assert sig.stop_price == Decimal("23950")  # OR low
    assert sig.target_price == Decimal("24280")  # close + 2R
    assert sig.ts == _ts(9, 30) + pd.Timedelta(minutes=5, seconds=5)


def test_short_breakout_signal() -> None:
    strategy = _strategy()
    ctx = _ctx()
    _build_or(strategy, ctx)

    breakout = _candle(9, 30, 23950, 23960, 23890, 23900, 16000)
    signals = strategy.on_candle(ctx, breakout)

    assert len(signals) == 1
    sig = signals[0]
    instrument = _instrument()
    assert sig.kind == SignalKind.ENTRY
    assert sig.side == Side.SELL
    assert sig.ref_price == round_to_tick(Decimal("23900") * Decimal("0.9995"), instrument.tick_size)
    assert sig.stop_price == Decimal("24050")  # OR high
    assert sig.target_price == Decimal("23700")  # close - 2R


def test_insufficient_volume_no_signal() -> None:
    strategy = _strategy()
    ctx = _ctx()
    _build_or(strategy, ctx)

    # Closes above OR high but volume below 1.5 x V_OR (10000 -> 15000).
    breakout = _candle(9, 30, 24050, 24090, 24040, 24080, 14000)
    assert strategy.on_candle(ctx, breakout) == []


def test_no_breakout_no_signal() -> None:
    strategy = _strategy()
    ctx = _ctx()
    _build_or(strategy, ctx)

    inside_range = _candle(9, 30, 24000, 24040, 23960, 24010, 20000)
    assert strategy.on_candle(ctx, inside_range) == []


def test_max_one_entry_per_direction_per_day() -> None:
    strategy = _strategy()
    ctx = _ctx()
    _build_or(strategy, ctx)

    breakout = _candle(9, 30, 24050, 24090, 24040, 24080, 16000)
    first = strategy.on_candle(ctx, breakout)
    assert len(first) == 1 and first[0].side == Side.BUY

    second_breakout = _candle(9, 35, 24080, 24120, 24070, 24110, 16000)
    second = strategy.on_candle(ctx, second_breakout)
    assert second == []


def test_entry_cutoff_allows_signal_when_candle_closes_at_1300() -> None:
    strategy = _strategy()
    ctx = _ctx()
    _build_or(strategy, ctx)

    # 12:55 candle closes at 13:00 -> still allowed.
    breakout = _candle(12, 55, 24050, 24090, 24040, 24080, 16000)
    signals = strategy.on_candle(ctx, breakout)
    assert len(signals) == 1


def test_entry_cutoff_blocks_signal_after_1300() -> None:
    strategy = _strategy()
    ctx = _ctx()
    _build_or(strategy, ctx)

    # 13:00 candle closes at 13:05 -> blocked, regardless of breakout.
    breakout = _candle(13, 0, 24050, 24090, 24040, 24080, 16000)
    assert strategy.on_candle(ctx, breakout) == []


# ---------------------------------------------------------------------------
# Breakeven (+1R move-to-entry)
# ---------------------------------------------------------------------------


def _long_position(*, avg_entry: str, current_stop: str) -> Position:
    return Position(
        instrument=_instrument(),
        side=Side.BUY,
        qty=50,
        avg_entry_price=Decimal(avg_entry),
        initial_stop_price=Decimal("23950"),
        current_stop_price=Decimal(current_stop),
        target_price=Decimal("24280"),
        strategy_name="ORB_15",
        product=ProductType.MIS,
        ts_opened=_ts(9, 30),
    )


def test_breakeven_modify_signal_for_long() -> None:
    strategy = _strategy()
    position = _long_position(avg_entry="24080", current_stop="23950")
    ctx = _ctx(positions=(position,))
    _build_or(strategy, ctx)

    # +1R = entry + 100 = 24180; candle closes at/above that.
    candle = _candle(9, 30, 24150, 24200, 24140, 24190, 5000)
    signals = strategy.on_candle(ctx, candle)

    modify = [s for s in signals if s.kind == SignalKind.MODIFY]
    assert len(modify) == 1
    assert modify[0].side == Side.BUY
    assert modify[0].stop_price == Decimal("24080")  # moved to entry
    assert modify[0].target_price == position.target_price


def test_breakeven_not_retriggered_once_stop_at_entry() -> None:
    strategy = _strategy()
    position = _long_position(avg_entry="24080", current_stop="24080")
    ctx = _ctx(positions=(position,))
    _build_or(strategy, ctx)

    candle = _candle(9, 30, 24150, 24200, 24140, 24190, 5000)
    signals = strategy.on_candle(ctx, candle)

    assert [s for s in signals if s.kind == SignalKind.MODIFY] == []


def test_breakeven_not_triggered_below_threshold() -> None:
    strategy = _strategy()
    position = _long_position(avg_entry="24080", current_stop="23950")
    ctx = _ctx(positions=(position,))
    _build_or(strategy, ctx)

    # Close only +50 above entry, below the +1R (=+100) threshold.
    candle = _candle(9, 30, 24100, 24140, 24090, 24130, 5000)
    signals = strategy.on_candle(ctx, candle)

    assert [s for s in signals if s.kind == SignalKind.MODIFY] == []


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_registers_as_orb_15() -> None:
    registry.discover_strategies()
    assert registry.get_strategy_class("ORB_15") is OrbBreakoutStrategy
    assert OrbBreakoutStrategy.name == "ORB_15"


def test_strategies_yaml_orb15_params_validate() -> None:
    settings = load_settings()
    block = settings.strategies["ORB_15"]

    params = OrbBreakoutParams(**block.params)

    assert params.or_candle_count == 3
    assert params.or_pct_min == pytest.approx(0.0015)
    assert params.or_pct_max == pytest.approx(0.0060)
    assert params.volume_multiplier == pytest.approx(1.5)
    assert params.entry_cutoff_hour == 13
    assert params.take_profit_r == pytest.approx(2.0)
    assert params.breakeven_r == pytest.approx(1.0)
