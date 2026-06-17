"""Tests for strategies/rsi2_reversion.py (T11, Section 1.2)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from tradingbot.core.calendar import n_trading_days_before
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
from tradingbot.core.models import Instrument, Position, RegimeState, round_to_tick
from tradingbot.indicators import ta
from tradingbot.strategies import registry
from tradingbot.strategies.base import StrategyContext
from tradingbot.strategies.rsi2_reversion import Rsi2ReversionParams, Rsi2ReversionStrategy

IST = ZoneInfo("Asia/Kolkata")
AS_OF = datetime(2024, 6, 18, 16, 0, tzinfo=IST)  # EOD timestamp for on_eod (a trading day)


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


def _uptrend(drop1: float, drop2: float) -> list[float]:
    """200-bar gentle uptrend, then 3 bars: peak, -drop1, -(drop1+drop2)."""
    base = [1000 + i * 0.5 for i in range(200)]
    peak = base[-1] + 0.5
    return base + [peak, peak - drop1, peak - drop1 - drop2]


# Close=1070, RSI2~1.10, SMA200~1051.02, ATR14~2.497 -- qualifies for entry.
QUALIFYING_CLOSES = _uptrend(15.0, 15.0)
# Close=1094, RSI2~5.26, SMA200~1051.20 -- also qualifies, higher RSI2.
SHALLOW_DIP_CLOSES = _uptrend(3.0, 3.0)
# Close=570 << SMA200=1779.8 -- fails Close > SMA200.
DOWNTREND_CLOSES = [2000 - i * 2 for i in range(200)] + [600.0, 585.0, 570.0]
# Close=1101, RSI2=100 (pure uptrend, no dip) -- fails RSI2 < threshold.
NO_DIP_CLOSES = [1000 + i * 0.5 for i in range(203)]
# Close=1070.5 > SMA200, RSI2~4.76 < 10, but last close > prior close
# (1070.5 > 1070) -- fails the 2-consecutive-down-closes check.
UP_LAST_DAY_CLOSES = [1000 + i * 0.5 for i in range(200)] + [1100.0, 1070.0, 1070.5]

# Flat at 100 then a jump to 110 on the last day -> SMA5(=102) < close(=110).
EXIT_CLOSES = [100.0] * 30 + [110.0]
# Flat at 100 -> SMA5 == close, no SMA5-cross exit.
FLAT_CLOSES = [100.0] * 30


def _instrument(symbol: str) -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.EQUITY,
        exchange="NSE",
        lot_size=1,
        tick_size=Decimal("0.05"),
    )


def _regime(
    *,
    vix_close: Decimal = Decimal("15"),
    fii_bias: FiiBias = FiiBias.NEUTRAL,
    nifty_close: Decimal = Decimal("24000"),
    nifty_sma200: Decimal | None = Decimal("23000"),
) -> RegimeState:
    return RegimeState(
        date=AS_OF,
        vix_regime=VixRegime.NORMAL,
        trend_regime=TrendRegime.RANGING,
        fii_bias=fii_bias,
        nifty_close=nifty_close,
        nifty_sma200=nifty_sma200,
        adx_value=Decimal("18"),
        vix_close=vix_close,
        fii_net_flow_5d=Decimal("0"),
    )


def _ctx(
    *,
    regime: RegimeState | None = None,
    candles: dict | None = None,
    positions: tuple = (),
    instrument_map: dict | None = None,
    universe: frozenset = frozenset(),
) -> StrategyContext:
    return StrategyContext(
        clock=SimClock(AS_OF),
        regime=regime or _regime(),
        positions=positions,
        candles=candles or {},
        params=Rsi2ReversionParams(),
        instrument_map=instrument_map or {},
        universe=universe,
    )


def _strategy(**overrides) -> Rsi2ReversionStrategy:
    return Rsi2ReversionStrategy(params=Rsi2ReversionParams(**overrides), instruments=[])


def _position(symbol: str, *, ts_opened: datetime, side: Side = Side.BUY) -> Position:
    instrument = _instrument(symbol)
    return Position(
        instrument=instrument,
        side=side,
        qty=10,
        avg_entry_price=Decimal("100"),
        initial_stop_price=Decimal("90"),
        current_stop_price=Decimal("90"),
        strategy_name="RSI2_REVERSION",
        product=ProductType.CNC,
        ts_opened=ts_opened,
    )


# ---------------------------------------------------------------------------
# Entries
# ---------------------------------------------------------------------------


def test_entry_signal_for_qualifying_candidate() -> None:
    strategy = _strategy()
    df = _df(QUALIFYING_CLOSES)
    instrument = _instrument("STOCKA")
    ctx = _ctx(candles={"STOCKA": df}, instrument_map={"STOCKA": instrument}, universe=frozenset({"STOCKA"}))

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.ENTRY
    assert sig.side == Side.BUY
    assert sig.strategy_name == "RSI2_REVERSION"

    last_close = Decimal("1070.0")
    atr14 = Decimal(str(ta.atr(df, 14).iloc[-1]))
    expected_ref = round_to_tick(last_close * Decimal("1.0010"), instrument.tick_size)
    expected_stop = round_to_tick(last_close - Decimal("2.5") * atr14, instrument.tick_size)
    assert sig.ref_price == expected_ref
    assert sig.stop_price == expected_stop
    assert sig.ts == AS_OF


def test_no_entry_when_close_below_sma200() -> None:
    strategy = _strategy()
    df = _df(DOWNTREND_CLOSES)
    instrument = _instrument("STOCKA")
    ctx = _ctx(candles={"STOCKA": df}, instrument_map={"STOCKA": instrument}, universe=frozenset({"STOCKA"}))

    assert strategy.on_eod(ctx) == []


def test_no_entry_when_rsi2_not_low_enough() -> None:
    strategy = _strategy()
    df = _df(NO_DIP_CLOSES)
    instrument = _instrument("STOCKA")
    ctx = _ctx(candles={"STOCKA": df}, instrument_map={"STOCKA": instrument}, universe=frozenset({"STOCKA"}))

    assert strategy.on_eod(ctx) == []


def test_no_entry_when_not_two_consecutive_down_closes() -> None:
    strategy = _strategy()
    df = _df(UP_LAST_DAY_CLOSES)
    instrument = _instrument("STOCKA")
    ctx = _ctx(candles={"STOCKA": df}, instrument_map={"STOCKA": instrument}, universe=frozenset({"STOCKA"}))

    assert strategy.on_eod(ctx) == []


def test_regime_gate_vix_too_high_blocks_entry() -> None:
    strategy = _strategy()
    df = _df(QUALIFYING_CLOSES)
    instrument = _instrument("STOCKA")
    ctx = _ctx(
        candles={"STOCKA": df},
        instrument_map={"STOCKA": instrument},
        universe=frozenset({"STOCKA"}),
        regime=_regime(vix_close=Decimal("25")),
    )

    assert strategy.on_eod(ctx) == []


def test_regime_gate_fii_negative_and_nifty_below_sma200_blocks_entry() -> None:
    strategy = _strategy()
    df = _df(QUALIFYING_CLOSES)
    instrument = _instrument("STOCKA")
    ctx = _ctx(
        candles={"STOCKA": df},
        instrument_map={"STOCKA": instrument},
        universe=frozenset({"STOCKA"}),
        regime=_regime(fii_bias=FiiBias.NEGATIVE, nifty_close=Decimal("23000"), nifty_sma200=Decimal("24000")),
    )

    assert strategy.on_eod(ctx) == []


def test_regime_gate_fii_negative_with_no_nifty_sma200_does_not_block() -> None:
    """PLAN GAP: nifty_sma200=None (warm-up) -> bear-regime half of the gate can't fire."""
    strategy = _strategy()
    df = _df(QUALIFYING_CLOSES)
    instrument = _instrument("STOCKA")
    ctx = _ctx(
        candles={"STOCKA": df},
        instrument_map={"STOCKA": instrument},
        universe=frozenset({"STOCKA"}),
        regime=_regime(fii_bias=FiiBias.NEGATIVE, nifty_sma200=None),
    )

    signals = strategy.on_eod(ctx)
    assert len(signals) == 1
    assert signals[0].kind == SignalKind.ENTRY


def test_already_held_symbol_excluded_from_new_entries() -> None:
    strategy = _strategy()
    df = _df(QUALIFYING_CLOSES)
    instrument = _instrument("STOCKA")
    position = _position("STOCKA", ts_opened=AS_OF)
    ctx = _ctx(
        candles={"STOCKA": _df(FLAT_CLOSES), "STOCKB": df},
        instrument_map={"STOCKA": instrument, "STOCKB": _instrument("STOCKB")},
        universe=frozenset({"STOCKA"}),
        positions=(position,),
    )

    signals = strategy.on_eod(ctx)
    assert all(s.instrument.symbol != "STOCKA" or s.kind != SignalKind.ENTRY for s in signals)


def test_ranking_orders_by_lowest_rsi2() -> None:
    strategy = _strategy(max_concurrent_positions=1)
    df_a = _df(QUALIFYING_CLOSES)  # RSI2 ~ 1.10
    df_b = _df(SHALLOW_DIP_CLOSES)  # RSI2 ~ 5.26
    ctx = _ctx(
        candles={"STOCKA": df_a, "STOCKB": df_b},
        instrument_map={"STOCKA": _instrument("STOCKA"), "STOCKB": _instrument("STOCKB")},
        universe=frozenset({"STOCKA", "STOCKB"}),
    )

    signals = strategy.on_eod(ctx)
    assert len(signals) == 1
    assert signals[0].instrument.symbol == "STOCKA"


def test_ranking_tie_break_by_higher_traded_value() -> None:
    strategy = _strategy(max_concurrent_positions=1)
    df_a = _df(QUALIFYING_CLOSES, volume=1_200_000)
    df_b = _df(QUALIFYING_CLOSES, volume=2_000_000)
    ctx = _ctx(
        candles={"STOCKA": df_a, "STOCKB": df_b},
        instrument_map={"STOCKA": _instrument("STOCKA"), "STOCKB": _instrument("STOCKB")},
        universe=frozenset({"STOCKA", "STOCKB"}),
    )

    signals = strategy.on_eod(ctx)
    assert len(signals) == 1
    assert signals[0].instrument.symbol == "STOCKB"


def test_no_entries_when_concurrent_cap_full() -> None:
    strategy = _strategy(max_concurrent_positions=1)
    df_a = _df(QUALIFYING_CLOSES)
    held_position = _position("STOCKHELD", ts_opened=AS_OF)
    ctx = _ctx(
        candles={"STOCKA": df_a, "STOCKHELD": _df(FLAT_CLOSES)},
        instrument_map={"STOCKA": _instrument("STOCKA"), "STOCKHELD": _instrument("STOCKHELD")},
        universe=frozenset({"STOCKA"}),
        positions=(held_position,),
    )

    signals = strategy.on_eod(ctx)
    assert all(s.kind != SignalKind.ENTRY for s in signals)


# ---------------------------------------------------------------------------
# Exits
# ---------------------------------------------------------------------------


def test_exit_signal_on_sma5_cross_above() -> None:
    strategy = _strategy()
    df = _df(EXIT_CLOSES)
    position = _position("STOCKA", ts_opened=AS_OF)
    ctx = _ctx(candles={"STOCKA": df}, positions=(position,))

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    sig = signals[0]
    assert sig.kind == SignalKind.EXIT
    assert sig.side == position.side
    last_close = Decimal("110.0")
    expected_ref = round_to_tick(last_close * Decimal("0.9990"), position.instrument.tick_size)
    assert sig.ref_price == expected_ref
    assert sig.ts == AS_OF


def test_exit_signal_on_time_stop() -> None:
    strategy = _strategy()
    df = _df(FLAT_CLOSES)
    opened = datetime.combine(n_trading_days_before(AS_OF.date(), 7), datetime.min.time(), tzinfo=IST)
    position = _position("STOCKA", ts_opened=opened)
    ctx = _ctx(candles={"STOCKA": df}, positions=(position,))

    signals = strategy.on_eod(ctx)

    assert len(signals) == 1
    assert signals[0].kind == SignalKind.EXIT
    assert "time stop" in signals[0].reason.lower()


def test_no_exit_when_neither_condition_met() -> None:
    strategy = _strategy()
    df = _df(FLAT_CLOSES)
    opened = datetime.combine(n_trading_days_before(AS_OF.date(), 2), datetime.min.time(), tzinfo=IST)
    position = _position("STOCKA", ts_opened=opened)
    ctx = _ctx(candles={"STOCKA": df}, positions=(position,))

    assert strategy.on_eod(ctx) == []


def test_exit_and_entry_same_day_cap_uses_post_exit_count() -> None:
    strategy = _strategy(max_concurrent_positions=1)
    exiting_position = _position("STOCKB", ts_opened=AS_OF)
    entry_df = _df(QUALIFYING_CLOSES)
    ctx = _ctx(
        candles={"STOCKB": _df(EXIT_CLOSES), "STOCKA": entry_df},
        instrument_map={"STOCKA": _instrument("STOCKA")},
        universe=frozenset({"STOCKA"}),
        positions=(exiting_position,),
    )

    signals = strategy.on_eod(ctx)

    kinds = {(s.instrument.symbol, s.kind) for s in signals}
    assert ("STOCKB", SignalKind.EXIT) in kinds
    assert ("STOCKA", SignalKind.ENTRY) in kinds


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def test_registers_as_rsi2_reversion() -> None:
    registry.discover_strategies()
    assert registry.get_strategy_class("RSI2_REVERSION") is Rsi2ReversionStrategy
    assert Rsi2ReversionStrategy.name == "RSI2_REVERSION"


def test_strategies_yaml_rsi2_params_validate() -> None:
    settings = load_settings()
    block = settings.strategies["RSI2_REVERSION"]

    params = Rsi2ReversionParams(**block.params)

    assert params.rsi_period == 2
    assert params.rsi_entry_threshold == pytest.approx(10)
    assert params.sma_trend == 200
    assert params.sma_exit == 5
    assert params.atr_stop_multiplier == pytest.approx(2.5)
    assert params.consecutive_down_closes == 2
    assert params.vix_max == pytest.approx(24)
    assert params.max_concurrent_positions == 5
    assert params.holding_days_max == 7
