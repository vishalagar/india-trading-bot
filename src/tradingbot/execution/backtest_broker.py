"""Backtest-mode broker: fills orders from bar data using the slippage model.

No I/O. The backtest engine (T17) drives time by calling process_bar() once
per instrument per bar. Fills are returned synchronously — no callbacks.

Order-type routing (Section 4.2):
  MARKET → fill at bar.open + adverse slippage (entries, signal-exits)
  SL     → fill when bar range crosses trigger_price (+ slippage); gap-through
            fills at open + slippage
  LIMIT  → fill at limit_price if bar trades through it by ≥ 1 tick (TP only);
            no slippage

Same-bar SL+TP rule (Section 4.2): if both SL and TP trigger on the same bar
for the same instrument, the SL fills and the TP is cancelled (conservative).

PLAN GAP: stops placed immediately after an entry fill (within the same
process_bar call) are not checked until the NEXT bar, because they are added
to _resting AFTER the resting-orders pass has already run. This creates a
1-bar window where the position has no active stop in the backtest. In live
mode the stop is placed within 5 s of fill confirmation (Section 3.5); this
gap is backtest-only and acceptable for the strategy logic tested here.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from tradingbot.backtest.costs import compute_cost
from tradingbot.backtest.slippage import (
    LiquidityRejectError,
    SlippageBucket,
    classify_instrument,
    fill_at_open,
    fill_stop,
    fill_tp_limit,
)
from tradingbot.core.config import CostConfig
from tradingbot.core.enums import OrderStatus, OrderType, Side
from tradingbot.core.models import Candle, Fill, Instrument, Order, Position
from tradingbot.execution.broker import Broker

log = logging.getLogger(__name__)


def _set_status(order: Order, status: OrderStatus) -> Order:
    return order.model_copy(update={"status": status, "ts_updated": order.ts_created})


class BacktestBroker(Broker):
    """Simulates broker fills from historical bar data.

    Not thread-safe — single-threaded backtest engine only.
    """

    def __init__(
        self,
        cost_config: CostConfig,
        *,
        top10_symbols: frozenset[str] = frozenset(),
        zero_slippage: bool = False,
        zero_cost: bool = False,
    ) -> None:
        self._cost_config = cost_config
        self._top10_symbols = top10_symbols
        self._zero_slippage = zero_slippage
        self._zero_cost = zero_cost
        # Orders waiting to fill at the next bar's open (MARKET type)
        self._pending: dict[str, Order] = {}
        # Resting orders: SL stops and TP limits
        self._resting: dict[str, Order] = {}
        # Closed orders (filled, cancelled, rejected)
        self._closed: dict[str, Order] = {}

    # ------------------------------------------------------------------
    # Broker interface
    # ------------------------------------------------------------------

    def place(self, order: Order) -> str:
        """Accept an order.

        MARKET orders → pending (fill at next bar open).
        SL/LIMIT orders → resting (fill when triggered).
        """
        if order.order_type == OrderType.MARKET:
            self._pending[order.order_id] = order
        else:
            self._resting[order.order_id] = order
        return order.order_id

    def modify(self, order_id: str, **kwargs: Any) -> Order:
        """Modify a resting order in-place (returns updated Order)."""
        if order_id not in self._resting:
            raise KeyError(f"order {order_id} not in resting orders")
        updated = self._resting[order_id].model_copy(update=kwargs)
        self._resting[order_id] = updated
        return updated

    def cancel(self, order_id: str) -> Order:
        """Cancel a resting or pending order."""
        for store in (self._resting, self._pending):
            if order_id in store:
                order = store.pop(order_id)
                cancelled = _set_status(order, OrderStatus.CANCELLED)
                self._closed[order_id] = cancelled
                return cancelled
        raise KeyError(f"order {order_id} not found in pending/resting")

    def positions(self) -> list[Position]:
        """BacktestBroker has no position ledger — Portfolio owns positions (T16)."""
        return []

    def margins(self) -> dict[str, Any]:
        """No margin simulation at broker level — Portfolio computes notional (T16)."""
        return {}

    def orderbook(self) -> list[Order]:
        """Return all pending and resting orders."""
        return list(self._pending.values()) + list(self._resting.values())

    # ------------------------------------------------------------------
    # Backtest-specific
    # ------------------------------------------------------------------

    def process_bar(self, bar: Candle, fill_ts: datetime) -> list[Fill]:
        """Process a bar for `bar.symbol` and return all generated fills.

        Call sequence (per bar, per instrument):
        1. Check resting SL and TP orders against bar range.
           - If both SL and TP trigger: fill SL, cancel TP (Section 4.2).
        2. Fill pending MARKET orders at bar.open.

        fill_ts should be the bar's open timestamp (IST-aware). It is used as
        the Fill.ts and must be > the Signal.ts that generated the order
        (lookahead sanity — checked by the backtest engine T17).
        """
        fills: list[Fill] = []
        fills.extend(self._process_resting(bar, fill_ts))
        fills.extend(self._process_market(bar, fill_ts))
        return fills

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _process_resting(self, bar: Candle, fill_ts: datetime) -> list[Fill]:
        """Evaluate SL and TP resting orders against the bar. Return fills."""
        resting_ids = [
            oid for oid, o in self._resting.items() if o.instrument.symbol == bar.symbol
        ]

        sl_result: tuple[Order, Decimal] | None = None
        tp_result: tuple[Order, Decimal] | None = None

        for order_id in resting_ids:
            order = self._resting[order_id]
            bucket = classify_instrument(order.instrument, self._top10_symbols)

            if order.order_type == OrderType.SL:
                assert order.trigger_price is not None, (
                    f"SL order {order_id} has no trigger_price"
                )
                try:
                    if self._zero_slippage:
                        price = self._fill_stop_no_slip(bar, order)
                    else:
                        price = fill_stop(bar, order.qty, order.side, order.trigger_price, bucket)
                    if price is not None:
                        sl_result = (order, price)
                except LiquidityRejectError as exc:
                    log.warning("LIQUIDITY_REJECT SL order %s: %s", order_id, exc)
                    self._reject_order(order_id, self._resting)

            elif order.order_type == OrderType.LIMIT:
                assert order.price is not None, (
                    f"LIMIT order {order_id} has no price"
                )
                try:
                    if self._zero_slippage:
                        price = self._fill_tp_no_slip(bar, order)
                    else:
                        price = fill_tp_limit(
                            bar, order.qty, order.side, order.price, order.instrument.tick_size
                        )
                    if price is not None:
                        tp_result = (order, price)
                except LiquidityRejectError as exc:
                    log.warning("LIQUIDITY_REJECT TP order %s: %s", order_id, exc)
                    self._reject_order(order_id, self._resting)

        # Section 4.2: SL wins when both trigger on the same bar
        if sl_result and tp_result:
            tp_order, _ = tp_result
            self._cancel_order_from(tp_order.order_id, self._resting)
            tp_result = None

        fills = []
        for candidate in filter(None, [sl_result, tp_result]):
            order, fill_price = candidate
            fill = self._make_fill(order, fill_price, fill_ts)
            fills.append(fill)
            del self._resting[order.order_id]
            self._closed[order.order_id] = _set_status(order, OrderStatus.COMPLETE)

        return fills

    def _process_market(self, bar: Candle, fill_ts: datetime) -> list[Fill]:
        """Fill pending MARKET orders at bar.open + slippage.

        Orders are only filled if fill_ts > order.ts_created — this enforces
        next-bar-open semantics (Section 4.2) and guarantees the engine's
        lookahead sanity check passes. An order placed mid-bar (e.g. at
        candle close + 5 s) will carry over to the following bar.
        """
        pending_ids = [
            oid for oid, o in self._pending.items()
            if o.instrument.symbol == bar.symbol and fill_ts > o.ts_created
        ]
        fills = []
        for order_id in pending_ids:
            order = self._pending[order_id]
            bucket = classify_instrument(order.instrument, self._top10_symbols)
            try:
                fill_price = bar.open if self._zero_slippage else fill_at_open(bar, order.qty, order.side, bucket)
                fill = self._make_fill(order, fill_price, fill_ts)
                fills.append(fill)
                del self._pending[order_id]
                self._closed[order_id] = _set_status(order, OrderStatus.COMPLETE)
            except LiquidityRejectError as exc:
                log.warning("LIQUIDITY_REJECT MARKET order %s: %s", order_id, exc)
                self._reject_order(order_id, self._pending)
        return fills

    def _fill_stop_no_slip(self, bar: Candle, order: Order) -> Decimal | None:
        """Zero-slippage stop fill: trigger price if bar crosses it, else None."""
        assert order.trigger_price is not None
        tp = order.trigger_price
        if order.side == Side.BUY:
            if bar.open >= tp or bar.high >= tp:
                return max(bar.open, tp)
        else:
            if bar.open <= tp or bar.low <= tp:
                return min(bar.open, tp)
        return None

    def _fill_tp_no_slip(self, bar: Candle, order: Order) -> Decimal | None:
        """Zero-slippage TP fill: limit price if bar trades through it."""
        assert order.price is not None
        lp = order.price
        tick = order.instrument.tick_size
        if order.side == Side.SELL and bar.high >= lp + tick:
            return lp
        if order.side == Side.BUY and bar.low <= lp - tick:
            return lp
        return None

    def _make_fill(self, order: Order, fill_price: Decimal, fill_ts: datetime) -> Fill:
        """Construct a Fill with cost breakdown and slippage metadata."""
        value = fill_price * Decimal(str(order.qty))

        cost = None if self._zero_cost else compute_cost(
            order.instrument.instrument_type,
            order.side,
            order.product,
            value,
            fill_ts.date(),
            self._cost_config,
        )

        # Compute actual slippage vs the "theoretical" reference price (order.price or trigger)
        ref = (
            order.trigger_price
            if order.order_type == OrderType.SL and order.trigger_price is not None
            else (order.price or fill_price)
        )
        if ref > 0:
            slippage_bps = abs(fill_price - ref) / ref * Decimal("10000")
        else:
            slippage_bps = Decimal("0")

        return Fill(
            fill_id=str(uuid.uuid4()),
            order_id=order.order_id,
            instrument=order.instrument,
            side=order.side,
            qty=order.qty,
            fill_price=fill_price,
            ts=fill_ts,
            strategy_name=order.strategy_name,
            product=order.product,
            slippage_bps=slippage_bps,
            cost_breakdown=cost,
        )

    def _reject_order(self, order_id: str, store: dict[str, Order]) -> None:
        order = store.pop(order_id)
        self._closed[order_id] = _set_status(order, OrderStatus.REJECTED)

    def _cancel_order_from(self, order_id: str, store: dict[str, Order]) -> None:
        order = store.pop(order_id)
        self._closed[order_id] = _set_status(order, OrderStatus.CANCELLED)
