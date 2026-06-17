"""Paper-trading broker: fills simulated from live Kite WebSocket ticks (plan T19).

No real orders are submitted to Kite. Simulates the same Broker interface as
BacktestBroker but driven by real-time ticks instead of historical bars.

Key differences from BacktestBroker:
- process_tick(symbol, last_price, ts) drives fills (not process_bar).
- Stop triggers evaluated per-tick on last_price (plan T19 edge case).
- MARKET orders fill on the first tick received after placement (1-tick delay).
- Order state persists to {state_path}/paper_orders.json on every mutation
  so simulated positions survive a restart (plan T19 edge case).

PLAN GAP: The backtest slippage model's volume constraint (order qty > 5% of
bar volume → LIQUIDITY_REJECT) cannot be applied to individual ticks — ticks
carry no volume figure. Volume checks are skipped in paper mode; the constraint
is backtest-only by necessity.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from tradingbot.backtest.costs import compute_cost
from tradingbot.backtest.slippage import (
    SlippageBucket,
    apply_slippage,
    classify_instrument,
)
from tradingbot.core.config import CostConfig
from tradingbot.core.enums import OrderStatus, OrderType, Side
from tradingbot.core.models import Fill, Instrument, Order, Position
from tradingbot.execution.broker import Broker

log = logging.getLogger(__name__)

_STATE_FILE = "paper_orders.json"


def _set_status(order: Order, status: OrderStatus) -> Order:
    return order.model_copy(update={"status": status, "ts_updated": order.ts_created})


class PaperBroker(Broker):
    """Simulates broker fills from live Kite WebSocket ticks.

    Safe for single-threaded use (the live runner processes ticks on one thread).
    """

    def __init__(
        self,
        state_path: Path,
        cost_config: CostConfig,
        *,
        top10_symbols: frozenset[str] = frozenset(),
    ) -> None:
        self._state_path = Path(state_path)
        self._cost_config = cost_config
        self._top10_symbols = top10_symbols

        # Orders waiting to fill on the next tick for their symbol (MARKET type)
        self._pending: dict[str, Order] = {}
        # Resting SL stops and TP limits
        self._resting: dict[str, Order] = {}
        # Closed orders (filled, cancelled, rejected)
        self._closed: dict[str, Order] = {}

        self._load_state()

    # ------------------------------------------------------------------
    # Broker interface
    # ------------------------------------------------------------------

    def place(self, order: Order) -> str:
        """Accept an order.

        MARKET orders → pending (fill at next tick for that symbol).
        SL / LIMIT orders → resting (fill when triggered by a tick).
        """
        if order.order_type == OrderType.MARKET:
            self._pending[order.order_id] = order
        else:
            self._resting[order.order_id] = order
        self._persist_state()
        return order.order_id

    def modify(self, order_id: str, **kwargs: Any) -> Order:
        """Modify a resting order. Returns the updated Order."""
        if order_id not in self._resting:
            raise KeyError(f"order {order_id} not in resting orders")
        updated = self._resting[order_id].model_copy(update=kwargs)
        self._resting[order_id] = updated
        self._persist_state()
        return updated

    def cancel(self, order_id: str) -> Order:
        """Cancel a resting or pending order."""
        for store in (self._resting, self._pending):
            if order_id in store:
                order = store.pop(order_id)
                cancelled = _set_status(order, OrderStatus.CANCELLED)
                self._closed[order_id] = cancelled
                self._persist_state()
                return cancelled
        raise KeyError(f"order {order_id} not found in pending/resting")

    def positions(self) -> list[Position]:
        """PaperBroker has no position ledger — Portfolio owns positions (T16)."""
        return []

    def margins(self) -> dict[str, Any]:
        """No margin simulation at broker level — Portfolio computes notional (T16)."""
        return {}

    def orderbook(self) -> list[Order]:
        """Return all pending and resting orders."""
        return list(self._pending.values()) + list(self._resting.values())

    # ------------------------------------------------------------------
    # Paper-specific
    # ------------------------------------------------------------------

    def process_tick(
        self,
        symbol: str,
        last_price: Decimal,
        ts: datetime,
    ) -> list[Fill]:
        """Evaluate a live tick and return generated fills.

        Call sequence per tick:
        1. Check resting SL and TP orders for this symbol against last_price.
           - SL+TP both triggered on the same tick → SL wins (conservative).
        2. Fill pending MARKET orders for this symbol at last_price + slippage.

        ts must be IST-aware. It becomes Fill.ts and must post-date the order's
        ts_created (enforcing the 1-tick delay for MARKET orders — checked here).
        """
        fills: list[Fill] = []
        fills.extend(self._process_resting_tick(symbol, last_price, ts))
        fills.extend(self._process_market_tick(symbol, last_price, ts))
        if fills:
            self._persist_state()
        return fills

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _process_resting_tick(
        self,
        symbol: str,
        last_price: Decimal,
        ts: datetime,
    ) -> list[Fill]:
        """Evaluate resting SL/LIMIT orders against a tick price."""
        resting_ids = [
            oid for oid, o in self._resting.items() if o.instrument.symbol == symbol
        ]

        sl_candidate: tuple[Order, Decimal] | None = None
        tp_candidate: tuple[Order, Decimal] | None = None

        for order_id in resting_ids:
            order = self._resting[order_id]
            bucket = classify_instrument(order.instrument, self._top10_symbols)

            if order.order_type == OrderType.SL:
                assert order.trigger_price is not None, (
                    f"SL order {order_id} has no trigger_price"
                )
                price = _check_sl_tick(last_price, order.side, order.trigger_price)
                if price is not None:
                    fill_price = apply_slippage(price, order.side, bucket)
                    sl_candidate = (order, fill_price)

            elif order.order_type == OrderType.LIMIT:
                assert order.price is not None, (
                    f"LIMIT order {order_id} has no price"
                )
                if _check_tp_tick(last_price, order.side, order.price):
                    tp_candidate = (order, order.price)  # no slippage for TP

        # SL wins when both trigger on the same tick (conservative — Section 4.2)
        if sl_candidate and tp_candidate:
            tp_order, _ = tp_candidate
            self._resting.pop(tp_order.order_id)
            self._closed[tp_order.order_id] = _set_status(tp_order, OrderStatus.CANCELLED)
            tp_candidate = None

        fills = []
        for candidate in filter(None, [sl_candidate, tp_candidate]):
            order, fill_price = candidate
            fill = self._make_fill(order, fill_price, ts)
            fills.append(fill)
            del self._resting[order.order_id]
            self._closed[order.order_id] = _set_status(order, OrderStatus.COMPLETE)

        return fills

    def _process_market_tick(
        self,
        symbol: str,
        last_price: Decimal,
        ts: datetime,
    ) -> list[Fill]:
        """Fill pending MARKET orders at last_price + slippage.

        Only fills orders where ts > order.ts_created — enforces the 1-tick
        delay (an order placed at this tick cannot fill on this same tick).
        """
        pending_ids = [
            oid for oid, o in self._pending.items()
            if o.instrument.symbol == symbol and ts > o.ts_created
        ]
        fills = []
        for order_id in pending_ids:
            order = self._pending[order_id]
            bucket = classify_instrument(order.instrument, self._top10_symbols)
            fill_price = apply_slippage(last_price, order.side, bucket)
            fill = self._make_fill(order, fill_price, ts)
            fills.append(fill)
            del self._pending[order_id]
            self._closed[order_id] = _set_status(order, OrderStatus.COMPLETE)
        return fills

    def _make_fill(self, order: Order, fill_price: Decimal, ts: datetime) -> Fill:
        """Construct a Fill with cost breakdown."""
        value = fill_price * Decimal(str(order.qty))
        cost = compute_cost(
            order.instrument.instrument_type,
            order.side,
            order.product,
            value,
            ts.date(),
            self._cost_config,
        )

        ref = (
            order.trigger_price
            if order.order_type == OrderType.SL and order.trigger_price is not None
            else (order.price or fill_price)
        )
        slippage_bps = (
            abs(fill_price - ref) / ref * Decimal("10000") if ref > 0 else Decimal("0")
        )

        return Fill(
            fill_id=str(uuid.uuid4()),
            order_id=order.order_id,
            instrument=order.instrument,
            side=order.side,
            qty=order.qty,
            fill_price=fill_price,
            ts=ts,
            strategy_name=order.strategy_name,
            product=order.product,
            slippage_bps=slippage_bps,
            cost_breakdown=cost,
        )

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _persist_state(self) -> None:
        """Atomically write pending + resting orders to JSON."""
        self._state_path.mkdir(parents=True, exist_ok=True)
        target = self._state_path / _STATE_FILE
        tmp = target.with_suffix(".tmp")
        payload = {
            "pending": [o.model_dump(mode="json") for o in self._pending.values()],
            "resting": [o.model_dump(mode="json") for o in self._resting.values()],
        }
        tmp.write_text(json.dumps(payload, default=str), encoding="utf-8")
        tmp.replace(target)

    def _load_state(self) -> None:
        """Reload persisted order state on startup (restart recovery)."""
        target = self._state_path / _STATE_FILE
        if not target.exists():
            return
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            for raw in payload.get("pending", []):
                order = Order.model_validate(raw)
                self._pending[order.order_id] = order
            for raw in payload.get("resting", []):
                order = Order.model_validate(raw)
                self._resting[order.order_id] = order
            log.info(
                "PaperBroker: restored %d pending + %d resting orders from %s",
                len(self._pending),
                len(self._resting),
                target,
            )
        except Exception:
            log.exception("PaperBroker: failed to load persisted state from %s — starting fresh", target)
            self._pending.clear()
            self._resting.clear()


# ------------------------------------------------------------------
# Tick-level fill helpers (pure)
# ------------------------------------------------------------------


def _check_sl_tick(
    last_price: Decimal,
    side: Side,
    trigger_price: Decimal,
) -> Decimal | None:
    """Return the reference fill price if a stop is triggered by this tick.

    For a SELL stop (protecting long): triggered when last_price ≤ trigger.
    For a BUY stop (protecting short): triggered when last_price ≥ trigger.

    Returns last_price (gap-through or at-trigger) when triggered, else None.
    Slippage is applied by the caller.
    """
    if side == Side.SELL and last_price <= trigger_price:
        return last_price
    if side == Side.BUY and last_price >= trigger_price:
        return last_price
    return None


def _check_tp_tick(last_price: Decimal, side: Side, limit_price: Decimal) -> bool:
    """Return True if a take-profit LIMIT is triggered by this tick.

    For a SELL TP (closing long): last_price ≥ limit_price.
    For a BUY TP (closing short): last_price ≤ limit_price.

    No slippage — the plan specifies "no slippage benefit" for TP fills (4.2).
    """
    if side == Side.SELL:
        return last_price >= limit_price
    return last_price <= limit_price
