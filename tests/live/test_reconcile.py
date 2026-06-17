"""Tests for live/reconcile.py (T21)."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tradingbot.core.enums import (
    InstrumentType,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
)
from tradingbot.core.models import Instrument, Order, Position
from tradingbot.execution.broker import Broker
from tradingbot.live.reconcile import ReconcileError, ReconcileResult, reconcile

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeBroker(Broker):
    def __init__(self, positions=None, orders=None):
        self._positions = positions or []
        self._orders = orders or []

    def place(self, order): return order.order_id
    def modify(self, order_id, **kwargs): raise NotImplementedError
    def cancel(self, order_id): raise NotImplementedError
    def positions(self): return self._positions
    def margins(self): return {}
    def orderbook(self): return self._orders


def _ts() -> datetime:
    return datetime(2025, 6, 2, 9, 15, tzinfo=IST)


def make_inst(symbol: str = "NIFTY25JUNFUT") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=75,
    )


def make_position(symbol: str = "NIFTY25JUNFUT", side: Side = Side.BUY, qty: int = 75) -> Position:
    return Position(
        instrument=make_inst(symbol),
        side=side,
        qty=qty,
        avg_entry_price=Decimal("25000"),
        initial_stop_price=Decimal("24500"),
        current_stop_price=Decimal("24500"),
        strategy_name="ORB_15",
        product=ProductType.NRML,
        ts_opened=_ts(),
    )


def make_order(symbol: str = "NIFTY25JUNFUT", side: Side = Side.SELL, qty: int = 75) -> Order:
    return Order(
        order_id=str(uuid.uuid4()),
        strategy_name="ORB_15",
        instrument=make_inst(symbol),
        side=side,
        order_type=OrderType.SL,
        product=ProductType.NRML,
        qty=qty,
        trigger_price=Decimal("24500"),
        price=Decimal("24490"),
        risk_approval_token="tok",
        ts_created=_ts(),
    )


# ---------------------------------------------------------------------------
# Reconcile pass cases
# ---------------------------------------------------------------------------

class TestReconcilePass:
    def test_empty_state_passes(self):
        broker = FakeBroker()
        result = reconcile(broker, [], [])
        assert result.matched is True

    def test_matching_position_passes(self):
        pos = make_position()
        broker = FakeBroker(positions=[pos])
        result = reconcile(broker, [pos], [])
        assert result.matched is True

    def test_matching_order_passes(self):
        order = make_order()
        broker = FakeBroker(orders=[order])
        result = reconcile(broker, [], [order])
        assert result.matched is True

    def test_extra_broker_order_not_a_mismatch(self):
        """Broker may have extra orders from other platforms — not our concern."""
        order = make_order()
        broker = FakeBroker(orders=[order])
        # Journal has no orders — broker has one — that's OK
        result = reconcile(broker, [], [])
        assert result.matched is True


# ---------------------------------------------------------------------------
# Reconcile fail cases
# ---------------------------------------------------------------------------

class TestReconcileFail:
    def test_broker_position_not_in_journal_raises(self):
        pos = make_position()
        broker = FakeBroker(positions=[pos])
        with pytest.raises(ReconcileError, match="POSITION in broker but not in journal"):
            reconcile(broker, [], [])

    def test_journal_position_not_in_broker_raises(self):
        pos = make_position()
        broker = FakeBroker(positions=[])
        with pytest.raises(ReconcileError, match="POSITION in journal but not in broker"):
            reconcile(broker, [pos], [])

    def test_journal_order_not_in_broker_raises(self):
        order = make_order()
        broker = FakeBroker(orders=[])  # broker has no orders
        with pytest.raises(ReconcileError, match="RESTING ORDER in journal but missing from broker"):
            reconcile(broker, [], [order])

    def test_multiple_mismatches_reported(self):
        pos = make_position("NIFTY25JUNFUT")
        pos2 = make_position("BANKNIFTY25JUNFUT")
        broker = FakeBroker(positions=[pos])  # has pos but not pos2
        with pytest.raises(ReconcileError) as exc_info:
            reconcile(broker, [pos2], [])  # journal has pos2 but not pos
        # At least two mismatches
        assert "2 mismatch" in str(exc_info.value)

    def test_qty_mismatch_raises(self):
        pos_broker = make_position(qty=75)
        pos_journal = make_position(qty=150)  # different qty → different key
        broker = FakeBroker(positions=[pos_broker])
        with pytest.raises(ReconcileError):
            reconcile(broker, [pos_journal], [])
