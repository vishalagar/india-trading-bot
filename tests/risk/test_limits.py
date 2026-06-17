"""Tests for risk/limits.py (T13, Section 3.2-3.4)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from tradingbot.core.config import load_settings
from tradingbot.core.enums import InstrumentType, ProductType, Side, SignalKind
from tradingbot.core.models import Instrument, Position, Signal
from tradingbot.risk.limits import (
    CircuitBreakerState,
    check_exposure_caps,
    check_margin,
    evaluate_circuit_breakers,
    is_trading_halted,
    reset_daily_halt,
    reset_monthly_halt,
    reset_weekly_halt,
)

IST = ZoneInfo("Asia/Kolkata")
AS_OF = datetime(2024, 6, 18, 16, 0, tzinfo=IST)

EQUITY = Decimal("1000000")


def _risk():
    return load_settings().risk


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _futures_instrument(underlying: str, kite_token: int) -> Instrument:
    return Instrument(
        symbol=f"{underlying}24JUNFUT",
        kite_token=kite_token,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=50,
        tick_size=Decimal("0.05"),
        underlying=underlying,
    )


def _equity_instrument(symbol: str, kite_token: int) -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=kite_token,
        instrument_type=InstrumentType.EQUITY,
        exchange="NSE",
        lot_size=1,
        tick_size=Decimal("0.05"),
    )


def _signal(*, strategy_name: str, instrument: Instrument) -> Signal:
    return Signal(
        strategy_name=strategy_name,
        instrument=instrument,
        side=Side.BUY,
        kind=SignalKind.ENTRY,
        ref_price=Decimal("100"),
        stop_price=Decimal("95"),
        reason="test",
        ts=AS_OF,
    )


def _position(*, strategy_name: str, instrument: Instrument) -> Position:
    return Position(
        instrument=instrument,
        side=Side.BUY,
        qty=instrument.lot_size,
        avg_entry_price=Decimal("100"),
        initial_stop_price=Decimal("95"),
        current_stop_price=Decimal("95"),
        strategy_name=strategy_name,
        product=ProductType.NRML,
        ts_opened=AS_OF,
    )


# ---------------------------------------------------------------------------
# Margin checks (Section 3.2)
# ---------------------------------------------------------------------------


def test_check_margin_approved_when_all_within_limits() -> None:
    risk = _risk()

    result = check_margin(
        order_margin_required=Decimal("50000"),
        free_margin=Decimal("400000"),
        projected_margin_used=Decimal("500000"),
        total_margin_available=Decimal("1000000"),
        projected_gross_futures_notional=Decimal("1500000"),
        equity=EQUITY,
        risk=risk,
    )

    assert result.approved is True


def test_check_margin_vetoes_when_order_margin_exceeds_per_order_cap() -> None:
    risk = _risk()

    result = check_margin(
        order_margin_required=Decimal("150000"),  # > 25% of 400_000 = 100_000
        free_margin=Decimal("400000"),
        projected_margin_used=Decimal("500000"),
        total_margin_available=Decimal("1000000"),
        projected_gross_futures_notional=Decimal("1500000"),
        equity=EQUITY,
        risk=risk,
    )

    assert result.approved is False
    assert "order margin" in result.reason


def test_check_margin_vetoes_when_post_trade_utilisation_too_high() -> None:
    risk = _risk()

    result = check_margin(
        order_margin_required=Decimal("50000"),
        free_margin=Decimal("400000"),
        projected_margin_used=Decimal("700000"),  # > 60% of 1_000_000 = 600_000
        total_margin_available=Decimal("1000000"),
        projected_gross_futures_notional=Decimal("1500000"),
        equity=EQUITY,
        risk=risk,
    )

    assert result.approved is False
    assert "utilisation" in result.reason


def test_check_margin_vetoes_when_gross_futures_notional_too_high() -> None:
    risk = _risk()

    result = check_margin(
        order_margin_required=Decimal("50000"),
        free_margin=Decimal("400000"),
        projected_margin_used=Decimal("500000"),
        total_margin_available=Decimal("1000000"),
        projected_gross_futures_notional=Decimal("2500000"),  # > 2x equity = 2_000_000
        equity=EQUITY,
        risk=risk,
    )

    assert result.approved is False
    assert "notional" in result.reason


# ---------------------------------------------------------------------------
# Concurrency and exposure caps (Section 3.4)
# ---------------------------------------------------------------------------


def test_exposure_approved_with_no_open_positions() -> None:
    risk = _risk()
    signal = _signal(strategy_name="ORB_15", instrument=_futures_instrument("NIFTY", 1))

    result = check_exposure_caps(signal, open_positions=(), risk=risk)

    assert result.approved is True


def test_exposure_vetoes_at_max_positions_total() -> None:
    risk = _risk()
    # 8 unrelated open positions (max_positions_total == 8)
    open_positions = tuple(
        _position(strategy_name="RSI2_REVERSION", instrument=_equity_instrument(f"STOCK{i}", i)) for i in range(8)
    )
    signal = _signal(strategy_name="ORB_15", instrument=_futures_instrument("NIFTY", 100))

    result = check_exposure_caps(signal, open_positions=open_positions, risk=risk)

    assert result.approved is False
    assert "max_positions_total" in result.reason


def test_exposure_vetoes_conflict_same_instrument() -> None:
    risk = _risk()
    instrument = _futures_instrument("NIFTY", 1)
    open_positions = (_position(strategy_name="EMA_TREND", instrument=instrument),)
    signal = _signal(strategy_name="ORB_15", instrument=_futures_instrument("NIFTY", 2))

    result = check_exposure_caps(signal, open_positions=open_positions, risk=risk)

    assert result.approved is False
    assert "CONFLICT" in result.reason


def test_exposure_vetoes_at_s1_sub_cap() -> None:
    risk = _risk()
    open_positions = (
        _position(strategy_name="ORB_15", instrument=_futures_instrument("NIFTY", 1)),
        _position(strategy_name="ORB_15", instrument=_futures_instrument("BANKNIFTY", 2)),
    )
    signal = _signal(strategy_name="ORB_15", instrument=_futures_instrument("FINNIFTY", 3))

    result = check_exposure_caps(signal, open_positions=open_positions, risk=risk)

    assert result.approved is False
    assert "max_positions_s1" in result.reason


def test_exposure_vetoes_at_s2_sub_cap() -> None:
    risk = _risk()
    open_positions = tuple(
        _position(strategy_name="RSI2_REVERSION", instrument=_equity_instrument(f"STOCK{i}", i)) for i in range(5)
    )
    signal = _signal(strategy_name="RSI2_REVERSION", instrument=_equity_instrument("STOCK5", 50))

    result = check_exposure_caps(signal, open_positions=open_positions, risk=risk)

    assert result.approved is False
    assert "max_positions_s2" in result.reason


def test_exposure_vetoes_at_s3_sub_cap() -> None:
    risk = _risk()
    open_positions = (
        _position(strategy_name="EMA_TREND", instrument=_futures_instrument("NIFTY", 1)),
        _position(strategy_name="EMA_TREND", instrument=_futures_instrument("BANKNIFTY", 2)),
    )
    signal = _signal(strategy_name="EMA_TREND", instrument=_futures_instrument("FINNIFTY", 3))

    result = check_exposure_caps(signal, open_positions=open_positions, risk=risk)

    assert result.approved is False
    assert "max_positions_s3" in result.reason


def test_exposure_vetoes_at_s2_sector_cap() -> None:
    risk = _risk()
    open_positions = (
        _position(strategy_name="RSI2_REVERSION", instrument=_equity_instrument("HDFCBANK", 1)),
        _position(strategy_name="RSI2_REVERSION", instrument=_equity_instrument("ICICIBANK", 2)),
    )
    signal = _signal(strategy_name="RSI2_REVERSION", instrument=_equity_instrument("AXISBANK", 3))
    sector_map = {"HDFCBANK": "BANKING", "ICICIBANK": "BANKING", "AXISBANK": "BANKING"}

    result = check_exposure_caps(signal, open_positions=open_positions, risk=risk, sector_map=sector_map)

    assert result.approved is False
    assert "max_sector_positions_s2" in result.reason


def test_exposure_allows_different_sectors_under_s2_sector_cap() -> None:
    risk = _risk()
    open_positions = (
        _position(strategy_name="RSI2_REVERSION", instrument=_equity_instrument("HDFCBANK", 1)),
        _position(strategy_name="RSI2_REVERSION", instrument=_equity_instrument("ICICIBANK", 2)),
    )
    signal = _signal(strategy_name="RSI2_REVERSION", instrument=_equity_instrument("RELIANCE", 3))
    sector_map = {"HDFCBANK": "BANKING", "ICICIBANK": "BANKING", "RELIANCE": "ENERGY"}

    result = check_exposure_caps(signal, open_positions=open_positions, risk=risk, sector_map=sector_map)

    assert result.approved is True


def test_exposure_unknown_strategy_raises() -> None:
    risk = _risk()
    signal = _signal(strategy_name="UNKNOWN_STRATEGY", instrument=_equity_instrument("RELIANCE", 1))

    with pytest.raises(ValueError, match="UNKNOWN_STRATEGY"):
        check_exposure_caps(signal, open_positions=(), risk=risk)


# ---------------------------------------------------------------------------
# Circuit-breaker state machine (Section 3.3)
# ---------------------------------------------------------------------------


def test_circuit_breaker_trips_daily_on_threshold_breach() -> None:
    risk = _risk()
    state = CircuitBreakerState()

    state = evaluate_circuit_breakers(
        state,
        day_pnl_pct=Decimal("-0.03"),  # exactly circuit_breaker_daily_pct
        week_pnl_pct=Decimal("0"),
        month_pnl_pct=Decimal("0"),
        risk=risk,
    )

    assert state.daily_halted is True
    assert state.weekly_halted is False
    assert state.monthly_halted is False
    assert is_trading_halted(state) is True


def test_circuit_breaker_trips_weekly_and_monthly() -> None:
    risk = _risk()
    state = CircuitBreakerState()

    state = evaluate_circuit_breakers(
        state,
        day_pnl_pct=Decimal("-0.01"),
        week_pnl_pct=Decimal("-0.07"),
        month_pnl_pct=Decimal("-0.11"),
        risk=risk,
    )

    assert state.daily_halted is False
    assert state.weekly_halted is True
    assert state.monthly_halted is True


def test_circuit_breaker_trips_weekly_and_monthly_exactly_at_threshold() -> None:
    risk = _risk()
    state = CircuitBreakerState()

    state = evaluate_circuit_breakers(
        state,
        day_pnl_pct=Decimal("0"),
        week_pnl_pct=Decimal("-0.06"),  # exactly circuit_breaker_weekly_pct
        month_pnl_pct=Decimal("-0.10"),  # exactly circuit_breaker_monthly_pct
        risk=risk,
    )

    assert state.daily_halted is False
    assert state.weekly_halted is True
    assert state.monthly_halted is True


def test_circuit_breaker_does_not_trip_when_within_limits() -> None:
    risk = _risk()
    state = CircuitBreakerState()

    state = evaluate_circuit_breakers(
        state,
        day_pnl_pct=Decimal("-0.01"),
        week_pnl_pct=Decimal("-0.02"),
        month_pnl_pct=Decimal("-0.03"),
        risk=risk,
    )

    assert is_trading_halted(state) is False


def test_circuit_breaker_latches_daily_halt_even_if_pnl_recovers() -> None:
    risk = _risk()
    state = CircuitBreakerState(daily_halted=True)

    # P&L recovered to +1% intraday -- daily halt must NOT auto-clear.
    state = evaluate_circuit_breakers(
        state,
        day_pnl_pct=Decimal("0.01"),
        week_pnl_pct=Decimal("0"),
        month_pnl_pct=Decimal("0"),
        risk=risk,
    )

    assert state.daily_halted is True


def test_reset_daily_halt_clears_only_daily() -> None:
    state = CircuitBreakerState(daily_halted=True, weekly_halted=True, monthly_halted=True)

    state = reset_daily_halt(state)

    assert state.daily_halted is False
    assert state.weekly_halted is True
    assert state.monthly_halted is True


def test_reset_weekly_halt_clears_only_weekly() -> None:
    state = CircuitBreakerState(daily_halted=True, weekly_halted=True, monthly_halted=True)

    state = reset_weekly_halt(state)

    assert state.weekly_halted is False
    assert state.daily_halted is True
    assert state.monthly_halted is True


def test_reset_monthly_halt_clears_only_monthly() -> None:
    state = CircuitBreakerState(daily_halted=True, weekly_halted=True, monthly_halted=True)

    state = reset_monthly_halt(state)

    assert state.monthly_halted is False
    assert state.daily_halted is True
    assert state.weekly_halted is True
