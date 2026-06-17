"""Tests for execution/backtest_broker.py (T15)."""
from __future__ import annotations

import uuid
from datetime import datetime, date
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
import yaml

from tradingbot.backtest.slippage import LiquidityRejectError
from tradingbot.core.config import _parse_costs
from tradingbot.core.enums import (
    InstrumentType,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
)
from tradingbot.core.models import Candle, Fill, Instrument, Order
from tradingbot.execution.backtest_broker import BacktestBroker

IST = ZoneInfo("Asia/Kolkata")

COSTS_YAML = (
    __file__
    .replace("tests/execution/test_backtest_broker.py", "config/costs.yaml")
    .replace("tests\\execution\\test_backtest_broker.py", "config\\costs.yaml")
)


@pytest.fixture(scope="module")
def cost_cfg():
    with open(COSTS_YAML) as f:
        raw = yaml.safe_load(f)
    return _parse_costs(raw)


@pytest.fixture
def broker(cost_cfg):
    return BacktestBroker(cost_cfg)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ts(hour: int = 9, minute: int = 15) -> datetime:
    return datetime(2025, 6, 2, hour, minute, tzinfo=IST)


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


def make_candle(
    symbol: str,
    open_: float,
    high: float,
    low: float,
    close: float,
    volume: int = 10000,
    ts: datetime | None = None,
) -> Candle:
    return Candle(
        symbol=symbol,
        ts=ts or _ts(),
        open=Decimal(str(open_)),
        high=Decimal(str(high)),
        low=Decimal(str(low)),
        close=Decimal(str(close)),
        volume=volume,
    )


def make_order(
    instrument: Instrument,
    side: Side,
    qty: int,
    order_type: OrderType = OrderType.MARKET,
    price: Decimal | None = None,
    trigger_price: Decimal | None = None,
    product: ProductType = ProductType.NRML,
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
        ts_created=_ts(9, 10),
    )


# ---------------------------------------------------------------------------
# place / orderbook
# ---------------------------------------------------------------------------

class TestPlace:
    def test_market_order_goes_to_pending(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        ob = broker.orderbook()
        assert len(ob) == 1
        assert ob[0].order_id == order.order_id

    def test_sl_order_goes_to_resting(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        broker.place(order)
        ob = broker.orderbook()
        assert len(ob) == 1

    def test_limit_order_goes_to_resting(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(order)
        ob = broker.orderbook()
        assert len(ob) == 1


# ---------------------------------------------------------------------------
# cancel / modify
# ---------------------------------------------------------------------------

class TestCancelModify:
    def test_cancel_resting_order(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        broker.place(order)
        cancelled = broker.cancel(order.order_id)
        assert cancelled.status == OrderStatus.CANCELLED
        assert broker.orderbook() == []

    def test_cancel_pending_order(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        cancelled = broker.cancel(order.order_id)
        assert cancelled.status == OrderStatus.CANCELLED

    def test_cancel_unknown_raises(self, broker):
        with pytest.raises(KeyError):
            broker.cancel("non-existent-id")

    def test_modify_trigger_price(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        broker.place(order)
        updated = broker.modify(order.order_id, trigger_price=Decimal("25000"))
        assert updated.trigger_price == Decimal("25000")


# ---------------------------------------------------------------------------
# process_bar — MARKET fills
# ---------------------------------------------------------------------------

class TestMarketFills:
    def test_market_buy_fills_at_open(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100)
        fills = broker.process_bar(bar, bar.ts)
        assert len(fills) == 1
        fill = fills[0]
        # BUY at open=25000 + 2 bps slippage = 25005
        assert abs(fill.fill_price - Decimal("25005")) <= Decimal("0.01")
        assert fill.side == Side.BUY
        assert fill.qty == 75

    def test_market_sell_fills_at_open(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75)
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100)
        fills = broker.process_bar(bar, bar.ts)
        assert len(fills) == 1
        # SELL at open=25000 - 2 bps = 24995
        assert abs(fills[0].fill_price - Decimal("24995")) <= Decimal("0.01")

    def test_market_order_removed_after_fill(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100)
        broker.process_bar(bar, bar.ts)
        assert broker.orderbook() == []

    def test_market_order_different_symbol_not_filled(self, broker):
        """Market order for BANKNIFTY is not filled when processing NIFTY bar."""
        inst = Instrument(
            symbol="BANKNIFTY25JUNFUT",
            kite_token=3,
            instrument_type=InstrumentType.FUTURES,
            exchange="NFO",
            lot_size=35,
            tick_size=Decimal("0.05"),
        )
        order = make_order(inst, Side.BUY, 35)
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100)
        fills = broker.process_bar(bar, bar.ts)
        assert fills == []
        assert len(broker.orderbook()) == 1

    def test_market_fill_has_cost_breakdown(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75)
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100)
        fills = broker.process_bar(bar, bar.ts)
        assert fills[0].cost_breakdown is not None
        assert fills[0].cost_breakdown.total > 0

    def test_market_fill_has_slippage_bps(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 75, price=Decimal("25000"))
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100)
        fills = broker.process_bar(bar, bar.ts)
        # slippage = (25005 - 25000) / 25000 × 10000 = 2 bps
        assert abs(fills[0].slippage_bps - Decimal("2")) <= Decimal("0.01")

    def test_market_liquidity_reject(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.BUY, 600)  # > 5% of volume=10000
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100, volume=10000)
        fills = broker.process_bar(bar, bar.ts)
        assert fills == []  # LIQUIDITY_REJECT
        assert broker.orderbook() == []  # rejected order removed


# ---------------------------------------------------------------------------
# process_bar — SL fills
# ---------------------------------------------------------------------------

class TestSlFills:
    def test_sl_fill_on_normal_trigger(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        broker.place(order)
        # Bar.low crosses below 24900
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25100, low=24800, close=24850)
        fills = broker.process_bar(bar, bar.ts)
        assert len(fills) == 1
        # trigger × (1 - 2 bps) = 24900 × 0.9998 ≈ 24895.02
        assert abs(fills[0].fill_price - Decimal("24895.02")) <= Decimal("0.01")

    def test_sl_fill_on_gap_through(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        broker.place(order)
        # Bar opens below trigger — gap-through
        bar = make_candle("NIFTY25JUNFUT", open_=24800, high=24900, low=24750, close=24850)
        fills = broker.process_bar(bar, bar.ts)
        assert len(fills) == 1
        # Gap fill at open×(1 - 2 bps) = 24800 × 0.9998 ≈ 24795.04
        assert abs(fills[0].fill_price - Decimal("24795.04")) <= Decimal("0.01")

    def test_sl_not_triggered(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        broker.place(order)
        # Bar.low stays above trigger
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25100, low=24950, close=25000)
        fills = broker.process_bar(bar, bar.ts)
        assert fills == []
        assert len(broker.orderbook()) == 1  # still resting


# ---------------------------------------------------------------------------
# process_bar — TP LIMIT fills
# ---------------------------------------------------------------------------

class TestTpFills:
    def test_tp_fill_on_bar_through_limit(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(order)
        # Bar.high ≥ 25500 + 0.05 = 25500.05
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25600, low=24950, close=25500)
        fills = broker.process_bar(bar, bar.ts)
        assert len(fills) == 1
        assert fills[0].fill_price == Decimal("25500")  # no slippage

    def test_tp_not_triggered_exactly_at_limit(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(order)
        # Bar.high exactly at limit (not 1 tick through)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25500, low=24950, close=25400)
        fills = broker.process_bar(bar, bar.ts)
        assert fills == []

    def test_tp_fill_has_zero_slippage_bps(self, broker):
        inst = make_futures_inst()
        order = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(order)
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25600, low=24950, close=25500)
        fills = broker.process_bar(bar, bar.ts)
        assert fills[0].slippage_bps == Decimal("0")


# ---------------------------------------------------------------------------
# Same-bar SL+TP conflict — SL wins (Section 4.2)
# ---------------------------------------------------------------------------

class TestSameBarSlTpConflict:
    def test_sl_wins_over_tp(self, broker):
        inst = make_futures_inst()
        sl = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        tp = make_order(inst, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        broker.place(sl)
        broker.place(tp)

        # Bar that triggers both
        bar = make_candle(
            "NIFTY25JUNFUT",
            open_=25000,
            high=25600,   # ≥ 25500 + 0.05 → TP would trigger
            low=24800,    # ≤ 24900 → SL would trigger
            close=25000,
        )
        fills = broker.process_bar(bar, bar.ts)
        assert len(fills) == 1
        fill = fills[0]
        # SL fill at stop trigger (normal cross), not at limit price
        assert fill.order_id == sl.order_id
        assert broker.orderbook() == []  # TP was cancelled

    def test_two_instruments_independent(self, broker):
        """SL+TP conflict resolution is per-instrument, not global."""
        nifty = make_futures_inst("NIFTY25JUNFUT")
        banknifty = Instrument(
            symbol="BANKNIFTY25JUNFUT",
            kite_token=3,
            instrument_type=InstrumentType.FUTURES,
            exchange="NFO",
            lot_size=35,
            tick_size=Decimal("0.05"),
        )

        nifty_sl = make_order(nifty, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        nifty_tp = make_order(nifty, Side.SELL, 75, OrderType.LIMIT, price=Decimal("25500"))
        bank_tp = make_order(banknifty, Side.SELL, 35, OrderType.LIMIT, price=Decimal("53000"))

        broker.place(nifty_sl)
        broker.place(nifty_tp)
        broker.place(bank_tp)

        # NIFTY bar triggers both SL and TP → SL wins
        nifty_bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25600, low=24800, close=25000)
        nifty_fills = broker.process_bar(nifty_bar, nifty_bar.ts)
        assert len(nifty_fills) == 1

        # BANKNIFTY TP still resting
        assert len(broker.orderbook()) == 1
        assert broker.orderbook()[0].instrument.symbol == "BANKNIFTY25JUNFUT"


# ---------------------------------------------------------------------------
# Broker interface stubs
# ---------------------------------------------------------------------------

class TestBrokerStubs:
    def test_positions_returns_empty_list(self, broker):
        assert broker.positions() == []

    def test_margins_returns_dict(self, broker):
        assert isinstance(broker.margins(), dict)

    def test_orderbook_includes_pending_and_resting(self, broker):
        inst = make_futures_inst()
        m = make_order(inst, Side.BUY, 75, OrderType.MARKET)
        sl = make_order(inst, Side.SELL, 75, OrderType.SL, trigger_price=Decimal("24900"))
        broker.place(m)
        broker.place(sl)
        assert len(broker.orderbook()) == 2
