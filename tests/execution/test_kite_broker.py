"""Tests for execution/kite_broker.py (T20) — uses FakeKite stub, no real API."""
from __future__ import annotations

import os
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
from tradingbot.core.models import Instrument, Order

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# FakeKite stub
# ---------------------------------------------------------------------------

class FakeKite:
    """Minimal stub matching the kiteconnect.KiteConnect interface used by KiteBroker."""

    def __init__(self) -> None:
        self._orders: list[dict] = []
        self._positions: dict = {"net": [], "day": []}
        self._margins_data: dict = {"equity": {"net": 100000.0, "used": 10000.0}}

    def place_order(self, **kwargs: Any) -> int:
        order_id = int(uuid.uuid4().int % 10**9)
        raw = {
            "order_id": str(order_id),
            "tradingsymbol": kwargs.get("tradingsymbol", "TEST"),
            "exchange": kwargs.get("exchange", "NSE"),
            "transaction_type": kwargs.get("transaction_type", "BUY"),
            "quantity": kwargs.get("quantity", 1),
            "product": kwargs.get("product", "CNC"),
            "order_type": kwargs.get("order_type", "MARKET"),
            "price": kwargs.get("price", 0.0),
            "trigger_price": kwargs.get("trigger_price", 0.0),
            "tag": kwargs.get("tag", ""),
            "status": "OPEN",
            "instrument_type": "EQ",
            "average_price": 0.0,
        }
        self._orders.append(raw)
        return order_id

    def modify_order(self, **kwargs: Any) -> str:
        order_id = str(kwargs.get("order_id", ""))
        for o in self._orders:
            if o["order_id"] == order_id:
                if "trigger_price" in kwargs:
                    o["trigger_price"] = kwargs["trigger_price"]
                if "price" in kwargs:
                    o["price"] = kwargs["price"]
                if "quantity" in kwargs:
                    o["quantity"] = kwargs["quantity"]
        return order_id

    def cancel_order(self, variety: str, order_id: str) -> str:
        for o in self._orders:
            if o["order_id"] == order_id:
                o["status"] = "CANCELLED"
        return order_id

    def orders(self) -> list[dict]:
        return [o for o in self._orders if o["status"] not in {"CANCELLED", "COMPLETE"}]

    def positions(self) -> dict:
        return self._positions

    def margins(self, segment: str = "equity") -> dict:
        return self._margins_data.get(segment, {})


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def set_algo_env(monkeypatch):
    monkeypatch.setenv("ALGO_REGISTRATION_CONFIRMED", "true")


def _make_kite_broker(fake_kite: FakeKite | None = None):
    from tradingbot.execution.kite_broker import KiteBroker
    return KiteBroker(fake_kite or FakeKite())


def _ts() -> datetime:
    return datetime(2025, 6, 2, 9, 15, tzinfo=IST)


def make_futures_order(
    symbol: str = "NIFTY25JUNFUT",
    side: Side = Side.BUY,
    qty: int = 75,
    order_type: OrderType = OrderType.MARKET,
    price: Decimal | None = None,
    trigger_price: Decimal | None = None,
) -> Order:
    inst = Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=75,
        tick_size=Decimal("0.05"),
    )
    return Order(
        order_id=str(uuid.uuid4()),
        strategy_name="ORB_15",
        instrument=inst,
        side=side,
        order_type=order_type,
        product=ProductType.NRML,
        qty=qty,
        price=price,
        trigger_price=trigger_price,
        risk_approval_token="test-token",
        ts_created=_ts(),
    )


# ---------------------------------------------------------------------------
# Live mode gate
# ---------------------------------------------------------------------------

class TestLiveModeGate:
    def test_raises_without_env_var(self, monkeypatch):
        monkeypatch.delenv("ALGO_REGISTRATION_CONFIRMED", raising=False)
        from tradingbot.execution.kite_broker import KiteBroker
        with pytest.raises(AssertionError, match="ALGO_REGISTRATION_CONFIRMED"):
            KiteBroker(FakeKite())

    def test_raises_wrong_value(self, monkeypatch):
        monkeypatch.setenv("ALGO_REGISTRATION_CONFIRMED", "false")
        from tradingbot.execution.kite_broker import KiteBroker
        with pytest.raises(AssertionError):
            KiteBroker(FakeKite())

    def test_passes_with_true(self):
        broker = _make_kite_broker()
        assert broker is not None


# ---------------------------------------------------------------------------
# place
# ---------------------------------------------------------------------------

class TestPlace:
    def test_place_returns_kite_order_id(self):
        broker = _make_kite_broker()
        order = make_futures_order()
        kite_id = broker.place(order)
        assert kite_id  # non-empty string

    def test_place_calls_kite_place_order(self):
        fake = FakeKite()
        broker = _make_kite_broker(fake)
        order = make_futures_order(symbol="NIFTY25JUNFUT", side=Side.BUY, qty=75)
        broker.place(order)
        assert len(fake._orders) == 1
        raw = fake._orders[0]
        assert raw["tradingsymbol"] == "NIFTY25JUNFUT"
        assert raw["transaction_type"] == "BUY"
        assert raw["quantity"] == 75

    def test_place_idempotent_no_duplicate(self):
        fake = FakeKite()
        broker = _make_kite_broker(fake)
        order = make_futures_order()
        id1 = broker.place(order)
        id2 = broker.place(order)  # same order_id
        assert id1 == id2
        assert len(fake._orders) == 1  # only placed once

    def test_place_with_sl_includes_trigger_price(self):
        fake = FakeKite()
        broker = _make_kite_broker(fake)
        order = make_futures_order(
            order_type=OrderType.SL,
            price=Decimal("24490"),
            trigger_price=Decimal("24500"),
        )
        broker.place(order)
        raw = fake._orders[0]
        assert raw["trigger_price"] == 24500.0
        assert raw["price"] == 24490.0

    def test_place_with_algo_id_sets_tag(self):
        from tradingbot.execution.kite_broker import KiteBroker
        fake = FakeKite()
        broker = KiteBroker(fake)
        order = make_futures_order()
        order = order.model_copy(update={"algo_id": "ALGO-001"})
        broker.place(order)
        assert fake._orders[0]["tag"] == "ALGO-001"


# ---------------------------------------------------------------------------
# modify / cancel
# ---------------------------------------------------------------------------

class TestModify:
    def test_modify_updates_trigger_price(self):
        fake = FakeKite()
        broker = _make_kite_broker(fake)
        order = make_futures_order(
            order_type=OrderType.SL,
            trigger_price=Decimal("24500"),
            price=Decimal("24490"),
        )
        kite_id = broker.place(order)
        broker.modify(order.order_id, trigger_price=Decimal("25000"), price=Decimal("24995"))
        raw = next(o for o in fake._orders if o["order_id"] == kite_id)
        assert raw["trigger_price"] == 25000.0


class TestCancel:
    def test_cancel_returns_cancelled_status(self):
        fake = FakeKite()
        broker = _make_kite_broker(fake)
        order = make_futures_order()
        broker.place(order)
        cancelled = broker.cancel(order.order_id)
        assert cancelled.status == OrderStatus.CANCELLED


# ---------------------------------------------------------------------------
# orderbook / positions / margins
# ---------------------------------------------------------------------------

class TestOrderbook:
    def test_orderbook_excludes_cancelled(self):
        fake = FakeKite()
        broker = _make_kite_broker(fake)
        order = make_futures_order()
        broker.place(order)
        broker.cancel(order.order_id)
        assert broker.orderbook() == []

    def test_orderbook_returns_open_orders(self):
        broker = _make_kite_broker()
        order = make_futures_order()
        broker.place(order)
        ob = broker.orderbook()
        assert len(ob) == 1


class TestPositions:
    def test_positions_empty_when_no_holdings(self):
        broker = _make_kite_broker()
        assert broker.positions() == []

    def test_positions_parses_net_position(self):
        fake = FakeKite()
        fake._positions = {
            "net": [
                {
                    "tradingsymbol": "NIFTY25JUNFUT",
                    "exchange": "NFO",
                    "instrument_type": "FUT",
                    "instrument_token": 1,
                    "quantity": 75,
                    "average_price": 25000.0,
                    "product": "NRML",
                    "tag": "ORB_15",
                }
            ],
            "day": [],
        }
        broker = _make_kite_broker(fake)
        positions = broker.positions()
        assert len(positions) == 1
        assert positions[0].qty == 75
        assert positions[0].side == Side.BUY


class TestMargins:
    def test_margins_returns_dict(self):
        broker = _make_kite_broker()
        margins = broker.margins()
        assert isinstance(margins, dict)
