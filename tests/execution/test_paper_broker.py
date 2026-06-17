"""Tests for execution/paper_broker.py (T19)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from tradingbot.core.config import _parse_costs
from tradingbot.core.enums import (
    InstrumentType,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
)
from tradingbot.core.models import Instrument, Order
from tradingbot.execution.paper_broker import PaperBroker, _check_sl_tick, _check_tp_tick

IST = ZoneInfo("Asia/Kolkata")

COSTS_YAML = (
    __file__
    .replace("tests/execution/test_paper_broker.py", "config/costs.yaml")
    .replace("tests\\execution\\test_paper_broker.py", "config\\costs.yaml")
)


@pytest.fixture(scope="module")
def cost_cfg():
    with open(COSTS_YAML) as f:
        raw = yaml.safe_load(f)
    return _parse_costs(raw)


@pytest.fixture
def broker(tmp_path, cost_cfg):
    return PaperBroker(tmp_path, cost_cfg)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ts(hour: int = 9, minute: int = 15, second: int = 0) -> datetime:
    return datetime(2025, 6, 2, hour, minute, second, tzinfo=IST)


def make_futures_inst(symbol: str = "NIFTY25JUNFUT") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=75,
        tick_size=Decimal("0.05"),
    )


def make_equity_inst(symbol: str = "RELIANCE") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=2,
        instrument_type=InstrumentType.EQUITY,
        exchange="NSE",
        lot_size=1,
        tick_size=Decimal("0.05"),
    )


def make_order(
    instrument: Instrument,
    side: Side,
    qty: int,
    order_type: OrderType = OrderType.MARKET,
    price: Decimal | None = None,
    trigger_price: Decimal | None = None,
    product: ProductType = ProductType.NRML,
    created_at: datetime | None = None,
) -> Order:
    return Order(
        order_id=str(uuid.uuid4()),
        strategy_name="TEST",
        instrument=instrument,
        side=side,
        order_type=order_type,
        product=product,
        qty=qty,
        price=price,
        trigger_price=trigger_price,
        status=OrderStatus.PENDING,
        risk_approval_token="test-token",
        ts_created=created_at or _ts(9, 10),
    )


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

class TestCheckSlTick:
    def test_sell_stop_triggered_at_trigger(self):
        price = _check_sl_tick(Decimal("100"), Side.SELL, Decimal("100"))
        assert price == Decimal("100")

    def test_sell_stop_triggered_below_trigger(self):
        price = _check_sl_tick(Decimal("99"), Side.SELL, Decimal("100"))
        assert price == Decimal("99")

    def test_sell_stop_not_triggered_above(self):
        assert _check_sl_tick(Decimal("101"), Side.SELL, Decimal("100")) is None

    def test_buy_stop_triggered_at_trigger(self):
        price = _check_sl_tick(Decimal("100"), Side.BUY, Decimal("100"))
        assert price == Decimal("100")

    def test_buy_stop_triggered_above_trigger(self):
        price = _check_sl_tick(Decimal("101"), Side.BUY, Decimal("100"))
        assert price == Decimal("101")

    def test_buy_stop_not_triggered_below(self):
        assert _check_sl_tick(Decimal("99"), Side.BUY, Decimal("100")) is None


class TestCheckTpTick:
    def test_sell_tp_triggered_at_limit(self):
        assert _check_tp_tick(Decimal("200"), Side.SELL, Decimal("200")) is True

    def test_sell_tp_triggered_above_limit(self):
        assert _check_tp_tick(Decimal("201"), Side.SELL, Decimal("200")) is True

    def test_sell_tp_not_triggered_below(self):
        assert _check_tp_tick(Decimal("199"), Side.SELL, Decimal("200")) is False

    def test_buy_tp_triggered_at_limit(self):
        assert _check_tp_tick(Decimal("200"), Side.BUY, Decimal("200")) is True

    def test_buy_tp_triggered_below_limit(self):
        assert _check_tp_tick(Decimal("199"), Side.BUY, Decimal("200")) is True

    def test_buy_tp_not_triggered_above(self):
        assert _check_tp_tick(Decimal("201"), Side.BUY, Decimal("200")) is False


# ---------------------------------------------------------------------------
# place / orderbook / modify / cancel
# ---------------------------------------------------------------------------

class TestOrderManagement:
    def test_market_order_in_pending(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        assert order.order_id in [o.order_id for o in broker.orderbook()]

    def test_sl_order_resting(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        assert order.order_id in [o.order_id for o in broker.orderbook()]

    def test_limit_tp_order_resting(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(order)
        assert order.order_id in [o.order_id for o in broker.orderbook()]

    def test_cancel_market_order(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        cancelled = broker.cancel(order.order_id)
        assert cancelled.status == OrderStatus.CANCELLED
        assert order.order_id not in [o.order_id for o in broker.orderbook()]

    def test_cancel_resting_order(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        cancelled = broker.cancel(order.order_id)
        assert cancelled.status == OrderStatus.CANCELLED

    def test_cancel_unknown_raises(self, broker):
        with pytest.raises(KeyError):
            broker.cancel("nonexistent-id")

    def test_modify_resting_order(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        updated = broker.modify(order.order_id, trigger_price=Decimal("24400"))
        assert updated.trigger_price == Decimal("24400")

    def test_modify_unknown_raises(self, broker):
        with pytest.raises(KeyError):
            broker.modify("nonexistent-id", trigger_price=Decimal("100"))

    def test_positions_returns_empty(self, broker):
        assert broker.positions() == []

    def test_margins_returns_empty_dict(self, broker):
        assert broker.margins() == {}


# ---------------------------------------------------------------------------
# process_tick — MARKET fills
# ---------------------------------------------------------------------------

class TestMarketFills:
    def test_market_order_fills_on_next_tick(self, broker):
        inst = make_futures_inst()
        created = _ts(9, 15, 0)
        order = make_order(inst, Side.BUY, 75, created_at=created)
        broker.place(order)
        next_tick_ts = _ts(9, 15, 5)  # 5 s after creation
        fills = broker.process_tick(inst.symbol, Decimal("25000"), next_tick_ts)
        assert len(fills) == 1
        assert fills[0].order_id == order.order_id
        assert fills[0].side == Side.BUY

    def test_market_order_not_filled_same_tick(self, broker):
        inst = make_futures_inst()
        created = _ts(9, 16, 0)
        order = make_order(inst, Side.BUY, 75, created_at=created)
        broker.place(order)
        # tick at same timestamp → ts == ts_created, not >
        fills = broker.process_tick(inst.symbol, Decimal("25000"), created)
        assert len(fills) == 0

    def test_market_buy_applies_adverse_slippage(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, created_at=_ts(9, 10))
        broker.place(order)
        tick_price = Decimal("25000")
        fills = broker.process_tick(inst.symbol, tick_price, _ts(9, 15, 5))
        # futures bucket = 2 bps → fill > tick_price
        assert fills[0].fill_price > tick_price

    def test_market_sell_applies_adverse_slippage(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, created_at=_ts(9, 10))
        broker.place(order)
        tick_price = Decimal("25000")
        fills = broker.process_tick(inst.symbol, tick_price, _ts(9, 15, 5))
        # futures bucket = 2 bps → fill < tick_price
        assert fills[0].fill_price < tick_price

    def test_market_order_removed_from_orderbook_after_fill(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, created_at=_ts(9, 10))
        broker.place(order)
        broker.process_tick(inst.symbol, Decimal("25000"), _ts(9, 15, 5))
        assert order.order_id not in [o.order_id for o in broker.orderbook()]

    def test_fill_has_cost_breakdown(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, created_at=_ts(9, 10))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("25000"), _ts(9, 15, 5))
        assert fills[0].cost_breakdown is not None


# ---------------------------------------------------------------------------
# process_tick — SL fills
# ---------------------------------------------------------------------------

class TestStopLossFills:
    def test_sell_sl_triggered(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("24490"), _ts(10, 0))
        assert len(fills) == 1
        assert fills[0].side == Side.SELL

    def test_sell_sl_not_triggered_above(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("24510"), _ts(10, 0))
        assert len(fills) == 0

    def test_buy_sl_triggered(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, OrderType.SL, trigger_price=Decimal("25500"))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("25510"), _ts(10, 0))
        assert len(fills) == 1
        assert fills[0].side == Side.BUY

    def test_sl_fill_has_adverse_slippage(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("24490"), _ts(10, 0))
        # adverse sell slippage → fill < last_price
        assert fills[0].fill_price < Decimal("24490")

    def test_sl_removed_from_orderbook_after_fill(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        broker.process_tick(inst.symbol, Decimal("24490"), _ts(10, 0))
        assert order.order_id not in [o.order_id for o in broker.orderbook()]


# ---------------------------------------------------------------------------
# process_tick — TP / LIMIT fills
# ---------------------------------------------------------------------------

class TestTakeProfitFills:
    def test_sell_tp_triggered(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("25500"), _ts(11, 0))
        assert len(fills) == 1
        assert fills[0].fill_price == Decimal("25500")  # no slippage

    def test_sell_tp_not_triggered_below(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("25490"), _ts(11, 0))
        assert len(fills) == 0

    def test_buy_tp_triggered(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, OrderType.LIMIT, price=Decimal("24000"))
        broker.place(order)
        fills = broker.process_tick(inst.symbol, Decimal("24000"), _ts(11, 0))
        assert len(fills) == 1
        assert fills[0].fill_price == Decimal("24000")


# ---------------------------------------------------------------------------
# Same-tick SL+TP — SL wins
# ---------------------------------------------------------------------------

class TestSameTickSlTpConflict:
    def test_sl_wins_when_both_trigger(self, broker):
        inst = make_futures_inst()
        sl = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        tp = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(sl)
        broker.place(tp)
        # price drops sharply — both SL (24500) and TP never triggers... wait
        # Let's use a price that triggers the SL but not TP normally.
        # Actually, for SL+TP conflict to happen simultaneously is an edge case.
        # Let's manufacture it: SELL SL at 24500 (triggers on last_price ≤ 24500)
        # and SELL TP at 24490 (triggers on last_price ≥ 24490).
        # Both trigger at last_price = 24490.
        sl2 = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        tp2 = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("24490"))
        broker.place(sl2)
        broker.place(tp2)
        fills = broker.process_tick(inst.symbol, Decimal("24490"), _ts(11, 0))
        # Only SL should fill (SL wins)
        sl_fills = [f for f in fills if f.order_id == sl2.order_id]
        tp_fills = [f for f in fills if f.order_id == tp2.order_id]
        assert len(sl_fills) == 1
        assert len(tp_fills) == 0


# ---------------------------------------------------------------------------
# Persistence — restart recovery
# ---------------------------------------------------------------------------

class TestPersistence:
    def test_state_persisted_on_place(self, tmp_path, cost_cfg):
        broker = PaperBroker(tmp_path, cost_cfg)
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        state_file = tmp_path / "paper_orders.json"
        assert state_file.exists()
        payload = json.loads(state_file.read_text())
        assert len(payload["pending"]) == 1

    def test_state_reloaded_on_restart(self, tmp_path, cost_cfg):
        broker1 = PaperBroker(tmp_path, cost_cfg)
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker1.place(order)

        # Simulate restart by creating a new broker with the same state_path
        broker2 = PaperBroker(tmp_path, cost_cfg)
        ob = broker2.orderbook()
        assert any(o.order_id == order.order_id for o in ob)

    def test_cancelled_order_removed_from_state(self, tmp_path, cost_cfg):
        broker = PaperBroker(tmp_path, cost_cfg)
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24500"))
        broker.place(order)
        broker.cancel(order.order_id)
        state_file = tmp_path / "paper_orders.json"
        payload = json.loads(state_file.read_text())
        ids = [o["order_id"] for o in payload["resting"]]
        assert order.order_id not in ids

    def test_corrupt_state_file_starts_fresh(self, tmp_path, cost_cfg):
        state_file = tmp_path / "paper_orders.json"
        state_file.write_text("NOT_JSON", encoding="utf-8")
        broker = PaperBroker(tmp_path, cost_cfg)
        assert broker.orderbook() == []

    def test_missing_state_file_starts_fresh(self, tmp_path, cost_cfg):
        broker = PaperBroker(tmp_path, cost_cfg)
        assert broker.orderbook() == []

    def test_fills_clear_persisted_pending(self, tmp_path, cost_cfg):
        broker = PaperBroker(tmp_path, cost_cfg)
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, created_at=_ts(9, 10))
        broker.place(order)
        broker.process_tick(inst.symbol, Decimal("25000"), _ts(9, 15, 5))
        state_file = tmp_path / "paper_orders.json"
        payload = json.loads(state_file.read_text())
        assert len(payload["pending"]) == 0
