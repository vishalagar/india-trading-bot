"""Tests for execution/order_manager.py (T20)."""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock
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
from tradingbot.execution.order_manager import (
    OrderManager,
    RateLimitError,
    RiskApprovalError,
)

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# Fake broker for testing
# ---------------------------------------------------------------------------

class FakeBroker(Broker):
    def __init__(self) -> None:
        self._orders: dict[str, Order] = {}
        self._cancelled: list[str] = []

    def place(self, order: Order) -> str:
        self._orders[order.order_id] = order
        return order.order_id

    def modify(self, order_id: str, **kwargs: Any) -> Order:
        order = self._orders[order_id]
        updated = order.model_copy(update=kwargs)
        self._orders[order_id] = updated
        return updated

    def cancel(self, order_id: str) -> Order:
        order = self._orders.pop(order_id)
        self._cancelled.append(order_id)
        return order.model_copy(update={"status": OrderStatus.CANCELLED})

    def positions(self) -> list[Position]:
        return []

    def margins(self) -> dict[str, Any]:
        return {}

    def orderbook(self) -> list[Order]:
        return list(self._orders.values())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ts() -> datetime:
    return datetime(2025, 6, 2, 9, 15, tzinfo=IST)


def make_futures_inst(symbol: str = "NIFTY25JUNFUT") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=75,
        tick_size=Decimal("0.05"),
    )


def make_order(
    instrument: Instrument | None = None,
    side: Side = Side.BUY,
    qty: int = 75,
    token: str = "valid-token",
) -> Order:
    inst = instrument or make_futures_inst()
    return Order(
        order_id=str(uuid.uuid4()),
        strategy_name="ORB_15",
        instrument=inst,
        side=side,
        order_type=OrderType.MARKET,
        product=ProductType.MIS,
        qty=qty,
        risk_approval_token=token,
        ts_created=_ts(),
    )


def make_position(instrument: Instrument | None = None, side: Side = Side.BUY, qty: int = 75) -> Position:
    inst = instrument or make_futures_inst()
    return Position(
        instrument=inst,
        side=side,
        qty=qty,
        avg_entry_price=Decimal("25000"),
        initial_stop_price=Decimal("24500"),
        current_stop_price=Decimal("24500"),
        strategy_name="ORB_15",
        product=ProductType.MIS,
        ts_opened=_ts(),
    )


@pytest.fixture
def broker():
    return FakeBroker()


@pytest.fixture
def manager(broker):
    om = OrderManager(broker)
    # Pre-warm so first test isn't rate-limited
    om._last_order_time = 0.0
    return om


# ---------------------------------------------------------------------------
# Risk approval gate
# ---------------------------------------------------------------------------

class TestRiskApprovalGate:
    def test_empty_token_raises(self, manager):
        order = make_order(token="")
        with pytest.raises(RiskApprovalError, match="risk_approval_token"):
            manager.submit(order)

    def test_valid_token_passes(self, manager):
        order = make_order(token="non-empty-token")
        order_id = manager.submit(order)
        assert order_id == order.order_id


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------

class TestRateLimit:
    def test_second_immediate_order_raises(self, broker):
        # Create fresh manager and submit first order
        manager = OrderManager(broker)
        manager._last_order_time = 0.0
        order1 = make_order(token="tok1")
        manager.submit(order1)
        # Second order immediately after — should raise
        order2 = make_order(token="tok2")
        with pytest.raises(RateLimitError):
            manager.submit(order2)

    def test_order_after_delay_passes(self, broker):
        manager = OrderManager(broker)
        manager._last_order_time = time.monotonic() - 1.1  # 1.1 s ago
        order = make_order(token="tok")
        order_id = manager.submit(order)
        assert order_id == order.order_id


# ---------------------------------------------------------------------------
# submit / cancel / modify_stop
# ---------------------------------------------------------------------------

class TestSubmit:
    def test_order_routed_to_broker(self, manager, broker):
        order = make_order()
        manager.submit(order)
        assert order.order_id in [o.order_id for o in broker.orderbook()]

    def test_submit_returns_order_id(self, manager):
        order = make_order()
        result = manager.submit(order)
        assert result == order.order_id


class TestCancel:
    def test_cancel_removes_order(self, manager, broker):
        order = make_order()
        manager.submit(order)
        manager.cancel(order.order_id)
        assert order.order_id not in [o.order_id for o in broker.orderbook()]

    def test_cancel_returns_cancelled_order(self, manager):
        order = make_order()
        manager.submit(order)
        cancelled = manager.cancel(order.order_id)
        assert cancelled.status == OrderStatus.CANCELLED


class TestModifyStop:
    def test_modify_stop_updates_trigger(self, manager, broker):
        inst = make_futures_inst()
        order = Order(
            order_id=str(uuid.uuid4()),
            strategy_name="ORB_15",
            instrument=inst,
            side=Side.SELL,
            order_type=OrderType.SL,
            product=ProductType.MIS,
            qty=75,
            trigger_price=Decimal("24500"),
            price=Decimal("24490"),
            risk_approval_token="tok",
            ts_created=_ts(),
        )
        broker.place(order)  # place directly (bypasses rate limit for setup)
        updated = manager.modify_stop(
            order.order_id,
            new_trigger_price=Decimal("25000"),
            new_limit_price=Decimal("24995"),
        )
        assert updated.trigger_price == Decimal("25000")
        assert updated.price == Decimal("24995")


# ---------------------------------------------------------------------------
# flatten_all
# ---------------------------------------------------------------------------

class TestFlattenAll:
    def test_cancels_all_open_orders(self, broker):
        manager = OrderManager(broker)
        manager._last_order_time = 0.0
        order1 = make_order(token="t1")
        order2 = make_order(token="t2")
        manager.submit(order1)
        manager._last_order_time = 0.0  # reset rate limit for second order
        manager.submit(order2)
        manager.flatten_all([], ts=_ts())
        assert broker.orderbook() == []

    def test_places_market_exits_for_positions(self, broker):
        manager = OrderManager(broker)
        pos = make_position(side=Side.BUY, qty=75)
        submitted = manager.flatten_all([pos], ts=_ts())
        assert len(submitted) == 1
        # The exit should be a SELL order
        ob = broker.orderbook()
        exits = [o for o in ob if o.side == Side.SELL]
        assert len(exits) == 1

    def test_flatten_places_opposite_side(self, broker):
        manager = OrderManager(broker)
        pos = make_position(side=Side.SELL, qty=75)
        manager.flatten_all([pos], ts=_ts())
        ob = broker.orderbook()
        assert ob[0].side == Side.BUY

    def test_flatten_continues_on_cancel_error(self, broker):
        manager = OrderManager(broker)
        order = make_order(token="tok")
        broker.place(order)
        # Make cancel raise for the first call
        original_cancel = broker.cancel
        calls = [0]

        def bad_cancel(oid: str) -> Order:
            calls[0] += 1
            if calls[0] == 1:
                raise RuntimeError("network error")
            return original_cancel(oid)

        broker.cancel = bad_cancel
        # Should not raise — error is logged and loop continues
        manager.flatten_all([], ts=_ts())
