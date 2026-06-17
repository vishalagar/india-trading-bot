"""Unit tests for core/models.py.

Golden-file style: hand-computed fixtures verify every validator, property,
and edge case called out in the spec (T01 edge cases: IST timestamps, Decimal
prices, tick rounding helper, OHLC consistency, stop-required-for-ENTRY).
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from zoneinfo import ZoneInfo

from tradingbot.core.enums import (
    ExitReason,
    FiiBias,
    InstrumentType,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
    SignalKind,
    TrendRegime,
    VixRegime,
)
from tradingbot.core.models import (
    Candle,
    CostBreakdown,
    Fill,
    Instrument,
    Order,
    Position,
    RegimeState,
    Signal,
    Trade,
    round_to_tick,
)

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def make_ts(hour: int = 9, minute: int = 15, second: int = 0) -> datetime:
    return datetime(2024, 1, 15, hour, minute, second, tzinfo=IST)


def make_instrument(
    symbol: str = "NIFTY24JANFUT",
    instrument_type: InstrumentType = InstrumentType.FUTURES,
) -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=12345,
        instrument_type=instrument_type,
        exchange="NFO",
        lot_size=50,
        tick_size=Decimal("0.05"),
    )


def make_candle(
    close: Decimal = Decimal("22000.00"),
    volume: int = 10000,
) -> Candle:
    return Candle(
        symbol="NIFTY24JANFUT",
        ts=make_ts(),
        open=Decimal("21950.00"),
        high=Decimal("22050.00"),
        low=Decimal("21900.00"),
        close=close,
        volume=volume,
    )


# ---------------------------------------------------------------------------
# round_to_tick
# ---------------------------------------------------------------------------


class TestRoundToTick:
    def test_exact_tick(self):
        assert round_to_tick(Decimal("22000.05"), Decimal("0.05")) == Decimal("22000.05")

    def test_rounds_up(self):
        # 22000.08 / 0.05 = 440001.6 → ROUND_HALF_UP → 440002 → 22000.10
        assert round_to_tick(Decimal("22000.08"), Decimal("0.05")) == Decimal("22000.10")

    def test_rounds_down(self):
        # 22000.02 → nearest 0.05 tick is 22000.00
        assert round_to_tick(Decimal("22000.02"), Decimal("0.05")) == Decimal("22000.00")

    def test_zero_tick_raises(self):
        with pytest.raises(ValueError, match="tick_size must be positive"):
            round_to_tick(Decimal("22000"), Decimal("0"))

    def test_negative_tick_raises(self):
        with pytest.raises(ValueError):
            round_to_tick(Decimal("22000"), Decimal("-0.05"))

    def test_integer_tick(self):
        assert round_to_tick(Decimal("103"), Decimal("5")) == Decimal("105")

    def test_result_is_decimal(self):
        result = round_to_tick(Decimal("100.00"), Decimal("0.05"))
        assert isinstance(result, Decimal)


# ---------------------------------------------------------------------------
# Candle
# ---------------------------------------------------------------------------


class TestCandle:
    def test_valid_candle(self):
        c = make_candle()
        assert c.close == Decimal("22000.00")
        assert c.volume == 10000

    def test_naive_ts_rejected(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            Candle(
                symbol="X",
                ts=datetime(2024, 1, 15, 9, 15),  # naive
                open=Decimal("100"),
                high=Decimal("110"),
                low=Decimal("90"),
                close=Decimal("105"),
                volume=1000,
            )

    def test_open_below_low_rejected(self):
        with pytest.raises(ValueError, match="OHLC inconsistency"):
            Candle(
                symbol="X",
                ts=make_ts(),
                open=Decimal("80"),  # < low
                high=Decimal("110"),
                low=Decimal("90"),
                close=Decimal("100"),
                volume=1000,
            )

    def test_close_above_high_rejected(self):
        with pytest.raises(ValueError, match="OHLC inconsistency"):
            Candle(
                symbol="X",
                ts=make_ts(),
                open=Decimal("100"),
                high=Decimal("110"),
                low=Decimal("90"),
                close=Decimal("120"),  # > high
                volume=1000,
            )

    def test_low_above_high_rejected(self):
        with pytest.raises(ValueError, match="low="):
            Candle(
                symbol="X",
                ts=make_ts(),
                open=Decimal("110"),
                high=Decimal("100"),  # high < low
                low=Decimal("110"),
                close=Decimal("110"),
                volume=1000,
            )

    def test_negative_volume_rejected(self):
        with pytest.raises(ValueError, match="volume"):
            Candle(
                symbol="X",
                ts=make_ts(),
                open=Decimal("100"),
                high=Decimal("110"),
                low=Decimal("90"),
                close=Decimal("100"),
                volume=-1,
            )

    def test_frozen(self):
        c = make_candle()
        with pytest.raises(Exception):
            c.volume = 999  # type: ignore[misc]

    def test_utc_ts_accepted(self):
        # Non-IST but still aware timestamps should be accepted
        ts_utc = datetime(2024, 1, 15, 3, 45, tzinfo=UTC)  # 09:15 IST
        c = Candle(
            symbol="X",
            ts=ts_utc,
            open=Decimal("100"),
            high=Decimal("110"),
            low=Decimal("90"),
            close=Decimal("100"),
            volume=1000,
        )
        assert c.ts == ts_utc


# ---------------------------------------------------------------------------
# Instrument
# ---------------------------------------------------------------------------


class TestInstrument:
    def test_valid_futures_instrument(self):
        instr = make_instrument()
        assert instr.lot_size == 50
        assert instr.tick_size == Decimal("0.05")

    def test_lot_size_zero_rejected(self):
        with pytest.raises(ValueError, match="lot_size"):
            Instrument(
                symbol="X",
                kite_token=1,
                instrument_type=InstrumentType.EQUITY,
                exchange="NSE",
                lot_size=0,
            )

    def test_tick_size_zero_rejected(self):
        with pytest.raises(ValueError, match="tick_size"):
            Instrument(
                symbol="X",
                kite_token=1,
                instrument_type=InstrumentType.EQUITY,
                exchange="NSE",
                tick_size=Decimal("0"),
            )

    def test_expiry_naive_rejected(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            Instrument(
                symbol="X",
                kite_token=1,
                instrument_type=InstrumentType.FUTURES,
                exchange="NFO",
                expiry=datetime(2024, 1, 25, 15, 30),  # naive
            )

    def test_expiry_ist_aware_accepted(self):
        expiry = datetime(2024, 1, 25, 15, 30, tzinfo=IST)
        instr = Instrument(
            symbol="NIFTY24JANFUT",
            kite_token=1,
            instrument_type=InstrumentType.FUTURES,
            exchange="NFO",
            expiry=expiry,
        )
        assert instr.expiry == expiry

    def test_frozen(self):
        instr = make_instrument()
        with pytest.raises(Exception):
            instr.lot_size = 100  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Signal
# ---------------------------------------------------------------------------


class TestSignal:
    def test_valid_entry_signal(self):
        instr = make_instrument()
        sig = Signal(
            strategy_name="ORB_15",
            instrument=instr,
            side=Side.BUY,
            kind=SignalKind.ENTRY,
            ref_price=Decimal("22010.00"),
            stop_price=Decimal("21900.00"),
            target_price=Decimal("22230.00"),
            reason="OR break long",
            ts=make_ts(9, 35),
        )
        assert sig.kind == SignalKind.ENTRY
        assert sig.stop_price == Decimal("21900.00")

    def test_entry_without_stop_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="stop_price"):
            Signal(
                strategy_name="ORB_15",
                instrument=instr,
                side=Side.BUY,
                kind=SignalKind.ENTRY,
                ref_price=Decimal("22010.00"),
                ts=make_ts(9, 35),
                # stop_price deliberately omitted
            )

    def test_exit_signal_no_stop_required(self):
        instr = make_instrument()
        sig = Signal(
            strategy_name="ORB_15",
            instrument=instr,
            side=Side.SELL,
            kind=SignalKind.EXIT,
            ref_price=Decimal("22230.00"),
            ts=make_ts(13, 0),
            reason="TP hit",
        )
        assert sig.stop_price is None

    def test_naive_ts_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="timezone-aware"):
            Signal(
                strategy_name="ORB_15",
                instrument=instr,
                side=Side.BUY,
                kind=SignalKind.EXIT,
                ref_price=Decimal("22000"),
                ts=datetime(2024, 1, 15, 9, 35),  # naive
            )

    def test_frozen(self):
        instr = make_instrument()
        sig = Signal(
            strategy_name="ORB_15",
            instrument=instr,
            side=Side.BUY,
            kind=SignalKind.EXIT,
            ref_price=Decimal("22000"),
            ts=make_ts(9, 35),
        )
        with pytest.raises(Exception):
            sig.reason = "mutated"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------


class TestOrder:
    def test_valid_order(self):
        instr = make_instrument()
        order = Order(
            order_id="ord-001",
            strategy_name="ORB_15",
            instrument=instr,
            side=Side.BUY,
            order_type=OrderType.LIMIT,
            product=ProductType.NRML,
            qty=50,
            price=Decimal("22010.00"),
            risk_approval_token="tok-abc",
            ts_created=make_ts(9, 35, 5),
        )
        assert order.status == OrderStatus.PENDING
        assert order.qty == 50

    def test_qty_zero_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="qty"):
            Order(
                order_id="ord-001",
                strategy_name="S1",
                instrument=instr,
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                product=ProductType.NRML,
                qty=0,
                risk_approval_token="tok",
                ts_created=make_ts(),
            )

    def test_naive_ts_created_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="timezone-aware"):
            Order(
                order_id="ord-001",
                strategy_name="S1",
                instrument=instr,
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                product=ProductType.NRML,
                qty=50,
                risk_approval_token="tok",
                ts_created=datetime(2024, 1, 15, 9, 35),  # naive
            )


# ---------------------------------------------------------------------------
# CostBreakdown
# ---------------------------------------------------------------------------


class TestCostBreakdown:
    def test_total_sums_components(self):
        cb = CostBreakdown(
            brokerage=Decimal("20"),
            stt=Decimal("27.60"),
            exchange_txn=Decimal("3.80"),
            sebi_charges=Decimal("0.13"),
            stamp_duty=Decimal("0.44"),
            gst=Decimal("4.28"),
            dp_charge=Decimal("0"),
        )
        assert cb.total == Decimal("56.25")

    def test_defaults_zero(self):
        cb = CostBreakdown()
        assert cb.total == Decimal("0")

    def test_frozen(self):
        cb = CostBreakdown(brokerage=Decimal("20"))
        with pytest.raises(Exception):
            cb.brokerage = Decimal("0")  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Fill
# ---------------------------------------------------------------------------


class TestFill:
    def test_valid_fill(self):
        instr = make_instrument()
        fill = Fill(
            fill_id="fill-001",
            order_id="ord-001",
            instrument=instr,
            side=Side.BUY,
            qty=50,
            fill_price=Decimal("22010.00"),
            ts=make_ts(9, 35, 10),
            strategy_name="ORB_15",
            product=ProductType.NRML,
        )
        assert fill.fill_price == Decimal("22010.00")

    def test_qty_zero_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="qty"):
            Fill(
                fill_id="fill-001",
                order_id="ord-001",
                instrument=instr,
                side=Side.BUY,
                qty=0,
                fill_price=Decimal("22010"),
                ts=make_ts(),
                strategy_name="S1",
                product=ProductType.NRML,
            )

    def test_naive_ts_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="timezone-aware"):
            Fill(
                fill_id="fill-001",
                order_id="ord-001",
                instrument=instr,
                side=Side.BUY,
                qty=50,
                fill_price=Decimal("22010"),
                ts=datetime(2024, 1, 15, 9, 35),  # naive
                strategy_name="S1",
                product=ProductType.NRML,
            )


# ---------------------------------------------------------------------------
# Position
# ---------------------------------------------------------------------------


class TestPosition:
    def _make_position(self) -> Position:
        instr = make_instrument()
        return Position(
            instrument=instr,
            side=Side.BUY,
            qty=50,
            avg_entry_price=Decimal("22010.00"),
            initial_stop_price=Decimal("21900.00"),
            current_stop_price=Decimal("21900.00"),
            target_price=Decimal("22230.00"),
            strategy_name="ORB_15",
            product=ProductType.NRML,
            ts_opened=make_ts(9, 35, 10),
        )

    def test_unrealized_pnl_long(self):
        pos = self._make_position()
        pos = pos.model_copy(update={"last_mtm_price": Decimal("22110.00")})
        assert pos.unrealized_pnl == Decimal("100.00") * 50  # (22110 - 22010) * 50

    def test_unrealized_pnl_short(self):
        instr = make_instrument()
        pos = Position(
            instrument=instr,
            side=Side.SELL,
            qty=50,
            avg_entry_price=Decimal("22000.00"),
            initial_stop_price=Decimal("22110.00"),
            current_stop_price=Decimal("22110.00"),
            strategy_name="ORB_15",
            product=ProductType.NRML,
            ts_opened=make_ts(9, 35),
            last_mtm_price=Decimal("21900.00"),
        )
        # short: (entry - current) * qty → positive when price drops
        assert pos.unrealized_pnl == Decimal("100.00") * 50

    def test_unrealized_pnl_none_when_no_mtm(self):
        pos = self._make_position()
        assert pos.unrealized_pnl is None

    def test_frozen(self):
        pos = self._make_position()
        with pytest.raises(Exception):
            pos.qty = 100  # type: ignore[misc]

    def test_naive_ts_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="timezone-aware"):
            Position(
                instrument=instr,
                side=Side.BUY,
                qty=50,
                avg_entry_price=Decimal("22010"),
                initial_stop_price=Decimal("21900"),
                current_stop_price=Decimal("21900"),
                strategy_name="S1",
                product=ProductType.NRML,
                ts_opened=datetime(2024, 1, 15, 9, 35),  # naive
            )


# ---------------------------------------------------------------------------
# Trade
# ---------------------------------------------------------------------------


class TestTrade:
    def test_valid_trade(self):
        instr = make_instrument()
        trade = Trade(
            trade_id="trade-001",
            strategy_name="ORB_15",
            instrument=instr,
            side=Side.BUY,
            product=ProductType.NRML,
            qty=50,
            entry_price=Decimal("22010.00"),
            exit_price=Decimal("22230.00"),
            entry_ts=make_ts(9, 35),
            exit_ts=make_ts(11, 0),
            exit_reason=ExitReason.TAKE_PROFIT,
            gross_pnl=Decimal("11000.00"),  # (22230-22010)*50
            total_cost=Decimal("150.00"),
            net_pnl=Decimal("10850.00"),
            initial_stop_price=Decimal("21900.00"),
        )
        assert trade.net_pnl == Decimal("10850.00")

    def test_exit_before_entry_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="exit_ts"):
            Trade(
                trade_id="trade-001",
                strategy_name="S1",
                instrument=instr,
                side=Side.BUY,
                product=ProductType.NRML,
                qty=50,
                entry_price=Decimal("22010"),
                exit_price=Decimal("21900"),
                entry_ts=make_ts(11, 0),
                exit_ts=make_ts(9, 35),  # exit before entry
                exit_reason=ExitReason.STOP_LOSS,
                gross_pnl=Decimal("-5500"),
                total_cost=Decimal("150"),
                net_pnl=Decimal("-5650"),
                initial_stop_price=Decimal("21900"),
            )

    def test_naive_timestamps_rejected(self):
        instr = make_instrument()
        with pytest.raises(ValueError, match="timezone-aware"):
            Trade(
                trade_id="trade-001",
                strategy_name="S1",
                instrument=instr,
                side=Side.BUY,
                product=ProductType.NRML,
                qty=50,
                entry_price=Decimal("22010"),
                exit_price=Decimal("22100"),
                entry_ts=datetime(2024, 1, 15, 9, 35),  # naive
                exit_ts=datetime(2024, 1, 15, 11, 0),   # naive
                exit_reason=ExitReason.TAKE_PROFIT,
                gross_pnl=Decimal("4500"),
                total_cost=Decimal("150"),
                net_pnl=Decimal("4350"),
                initial_stop_price=Decimal("21900"),
            )


# ---------------------------------------------------------------------------
# RegimeState
# ---------------------------------------------------------------------------


class TestRegimeState:
    def test_valid_regime(self):
        rs = RegimeState(
            date=datetime(2024, 1, 15, 0, 0, tzinfo=IST),
            vix_regime=VixRegime.NORMAL,
            trend_regime=TrendRegime.TRENDING,
            fii_bias=FiiBias.POSITIVE,
            nifty_close=Decimal("22000.00"),
            nifty_sma200=Decimal("19500.00"),
            adx_value=Decimal("27.50"),
            vix_close=Decimal("14.50"),
            fii_net_flow_5d=Decimal("5200.00"),
            is_event_blackout=False,
            expiry_instruments=[],
        )
        assert rs.vix_regime == VixRegime.NORMAL
        assert rs.fii_bias == FiiBias.POSITIVE

    def test_naive_date_rejected(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            RegimeState(
                date=datetime(2024, 1, 15),  # naive
                vix_regime=VixRegime.NORMAL,
                trend_regime=TrendRegime.RANGING,
                fii_bias=FiiBias.NEUTRAL,
                nifty_close=Decimal("22000"),
                nifty_sma200=None,
                adx_value=None,
                vix_close=Decimal("14"),
                fii_net_flow_5d=Decimal("0"),
            )

    def test_warmup_nones_accepted(self):
        # During the first 200 days, sma200 and adx are None
        rs = RegimeState(
            date=datetime(2019, 1, 15, tzinfo=IST),
            vix_regime=VixRegime.LOW,
            trend_regime=TrendRegime.RANGING,
            fii_bias=FiiBias.NEUTRAL,
            nifty_close=Decimal("10800"),
            nifty_sma200=None,
            adx_value=None,
            vix_close=Decimal("11.5"),
            fii_net_flow_5d=Decimal("0"),
        )
        assert rs.nifty_sma200 is None
        assert rs.adx_value is None

    def test_frozen(self):
        rs = RegimeState(
            date=datetime(2024, 1, 15, tzinfo=IST),
            vix_regime=VixRegime.NORMAL,
            trend_regime=TrendRegime.TRENDING,
            fii_bias=FiiBias.NEUTRAL,
            nifty_close=Decimal("22000"),
            nifty_sma200=Decimal("19500"),
            adx_value=Decimal("27"),
            vix_close=Decimal("14"),
            fii_net_flow_5d=Decimal("1000"),
        )
        with pytest.raises(Exception):
            rs.vix_regime = VixRegime.HIGH  # type: ignore[misc]
