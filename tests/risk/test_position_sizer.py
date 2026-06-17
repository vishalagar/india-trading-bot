"""Tests for risk/position_sizer.py (T13, Section 3.2)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from tradingbot.core.config import load_settings
from tradingbot.core.enums import InstrumentType, Side, SignalKind
from tradingbot.core.models import Instrument, Signal
from tradingbot.risk.position_sizer import size_position

IST = ZoneInfo("Asia/Kolkata")
AS_OF = datetime(2024, 6, 18, 16, 0, tzinfo=IST)

EQUITY = Decimal("1000000")  # matches risk.yaml's capital


def _futures_instrument(lot_size: int = 50) -> Instrument:
    return Instrument(
        symbol="NIFTY24JUNFUT",
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=lot_size,
        tick_size=Decimal("0.05"),
        underlying="NIFTY",
    )


def _equity_instrument() -> Instrument:
    return Instrument(
        symbol="RELIANCE",
        kite_token=2,
        instrument_type=InstrumentType.EQUITY,
        exchange="NSE",
        lot_size=1,
        tick_size=Decimal("0.05"),
    )


def _signal(
    *,
    instrument: Instrument,
    ref_price: Decimal,
    stop_price: Decimal | None,
    side: Side = Side.BUY,
    kind: SignalKind = SignalKind.ENTRY,
) -> Signal:
    return Signal(
        strategy_name="TEST",
        instrument=instrument,
        side=side,
        kind=kind,
        ref_price=ref_price,
        stop_price=stop_price,
        reason="test",
        ts=AS_OF,
    )


def _risk():
    return load_settings().risk


# ---------------------------------------------------------------------------
# Futures (S1/S3): lots = floor(risk_amount / (per_unit_risk * lot_size))
# ---------------------------------------------------------------------------


def test_futures_sizing_approved() -> None:
    risk = _risk()
    signal = _signal(instrument=_futures_instrument(), ref_price=Decimal("25000"), stop_price=Decimal("24950"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    # risk_amount = 10_000; per_unit_risk = 50; lots = floor(10_000/(50*50)) = 4
    assert result.approved is True
    assert result.qty == 4 * 50


def test_futures_sizing_vetoed_when_lots_floor_to_zero() -> None:
    risk = _risk()
    signal = _signal(instrument=_futures_instrument(), ref_price=Decimal("25000"), stop_price=Decimal("24700"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    # risk_amount = 10_000; per_unit_risk = 300; lots = floor(10_000/(300*50)) = 0
    assert result.approved is False
    assert result.qty == 0
    assert "lots == 0" in result.reason


# ---------------------------------------------------------------------------
# Cash equity (S2): qty = floor(risk_amount / per_unit_risk), capped at 10% notional
# ---------------------------------------------------------------------------


def test_cash_equity_sizing_approved_and_capped_by_notional() -> None:
    risk = _risk()
    signal = _signal(instrument=_equity_instrument(), ref_price=Decimal("100"), stop_price=Decimal("95"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    # risk_amount = 10_000; per_unit_risk = 5; raw qty = floor(10_000/5) = 2000
    # notional cap = 10% of 1_000_000 = 100_000 -> max qty by notional = floor(100_000/100) = 1000
    # capped qty * per_unit_risk = 1000 * 5 = 5000 >= min_risk (2500) -> approved
    assert result.approved is True
    assert result.qty == 1000


def test_cash_equity_sizing_vetoed_when_capped_size_too_small() -> None:
    risk = _risk()
    signal = _signal(instrument=_equity_instrument(), ref_price=Decimal("1000"), stop_price=Decimal("995"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    # risk_amount = 10_000; per_unit_risk = 5; raw qty = floor(10_000/5) = 2000
    # notional cap = 100_000 -> max qty by notional = floor(100_000/1000) = 100
    # capped qty * per_unit_risk = 100 * 5 = 500 < min_risk (2500) -> vetoed
    assert result.approved is False
    assert result.qty == 0
    assert "too small" in result.reason


def test_cash_equity_sizing_approved_exactly_at_min_risk_fraction_boundary() -> None:
    risk = _risk()
    signal = _signal(instrument=_equity_instrument(), ref_price=Decimal("1000"), stop_price=Decimal("975"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    # risk_amount = 10_000; per_unit_risk = 25; raw qty = floor(10_000/25) = 400
    # notional cap = 100_000 -> max qty by notional = floor(100_000/1000) = 100
    # capped qty * per_unit_risk = 100 * 25 = 2500 == min_risk (2500)
    # -- the spec's "< min_risk_fraction" veto is strict, so exactly-at the
    # boundary is approved.
    assert result.approved is True
    assert result.qty == 100


# ---------------------------------------------------------------------------
# Shared edge cases
# ---------------------------------------------------------------------------


def test_zero_per_unit_risk_is_vetoed() -> None:
    risk = _risk()
    signal = _signal(instrument=_equity_instrument(), ref_price=Decimal("100"), stop_price=Decimal("100"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    assert result.approved is False
    assert result.qty == 0
    assert "per_unit_risk" in result.reason


def test_cash_equity_sizing_vetoed_when_per_unit_risk_exceeds_risk_amount() -> None:
    risk = _risk()
    # risk_amount = 10_000; per_unit_risk = 11_000 -> floor(10_000/11_000) = 0
    signal = _signal(instrument=_equity_instrument(), ref_price=Decimal("50000"), stop_price=Decimal("39000"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    assert result.approved is False
    assert result.qty == 0
    assert "qty == 0 from risk_amount" in result.reason


def test_cash_equity_sizing_vetoed_when_share_price_exceeds_notional_cap() -> None:
    risk = _risk()
    # risk_amount = 10_000; per_unit_risk = 1_000 -> raw qty = 10
    # notional cap = 100_000; ref_price = 150_000 -> max qty by notional = floor(100_000/150_000) = 0
    signal = _signal(instrument=_equity_instrument(), ref_price=Decimal("150000"), stop_price=Decimal("149000"))

    result = size_position(signal, equity=EQUITY, risk=risk)

    assert result.approved is False
    assert result.qty == 0
    assert "notional cap" in result.reason


def test_signal_without_stop_price_is_vetoed() -> None:
    risk = _risk()
    # EXIT signals have no stop_price -- size_position should never be called
    # for these, but it must not crash if it is.
    signal = _signal(
        instrument=_equity_instrument(),
        ref_price=Decimal("100"),
        stop_price=None,
        kind=SignalKind.EXIT,
    )

    result = size_position(signal, equity=EQUITY, risk=risk)

    assert result.approved is False
    assert result.qty == 0
    assert "stop_price" in result.reason
