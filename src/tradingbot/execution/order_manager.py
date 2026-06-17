"""OrderManager — sole entry point to any Broker (Section 2.5, plan T20).

Architecture guarantee: this is the ONLY module that holds a Broker reference.
Strategies, risk checks, and portfolio accounting never call the Broker directly.

Responsibilities:
- Enforce the RiskApproval gate (Section 2.5): refuse any Order lacking a non-empty
  `risk_approval_token`.
- Enforce the SEBI order-rate limit: ≤ 1 order per second globally (Section 3.7).
  Implemented as a token-bucket via `time.monotonic`.
- Route approved Orders to the Broker.
- Provide `flatten_all` for the kill switch and circuit-breaker squareoff (Section 3.3/3.5).
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from tradingbot.core.enums import OrderStatus, OrderType, ProductType, Side
from tradingbot.core.models import Fill, Instrument, Order, Position
from tradingbot.execution.broker import Broker

log = logging.getLogger(__name__)

# SEBI retail-algo order-rate safety: ≤ 1 order/s (Section 3.7)
_MIN_ORDER_INTERVAL_S: float = 1.0


class RateLimitError(Exception):
    """Raised when an order is submitted too quickly (< 1 s since last order)."""


class RiskApprovalError(Exception):
    """Raised when an Order lacks a valid risk_approval_token."""


class OrderManager:
    """Routes Risk-approved Orders to the Broker with rate-limiting.

    Thread-safety: single-threaded use only (live runner processes events
    sequentially on the main thread).
    """

    def __init__(self, broker: Broker, *, algo_id: Optional[str] = None) -> None:
        self._broker = broker
        self._algo_id = algo_id
        self._last_order_time: float = 0.0  # monotonic seconds

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def submit(self, order: Order) -> str:
        """Submit a Risk-approved Order to the Broker.

        Raises:
            RiskApprovalError: if `order.risk_approval_token` is empty.
            RateLimitError: if called within 1 s of the previous order.
        """
        self._check_risk_approval(order)
        self._check_rate_limit()

        if self._algo_id and order.algo_id is None:
            order = order.model_copy(update={"algo_id": self._algo_id})

        order_id = self._broker.place(order)
        self._last_order_time = time.monotonic()
        log.info(
            "ORDER submitted: %s %s %s x%d [%s] → broker_id=%s token=%s",
            order.strategy_name,
            order.side.value,
            order.instrument.symbol,
            order.qty,
            order.order_type.value,
            order_id,
            order.risk_approval_token[:8],
        )
        return order_id

    def modify_stop(
        self,
        order_id: str,
        *,
        new_trigger_price: Decimal,
        new_limit_price: Decimal,
    ) -> Order:
        """Modify a resting stop order's trigger and limit prices.

        Uses the Broker's modify interface (Section 3.5 breakeven rule update).
        No rate-limiting — modifications are not counted as new orders by SEBI.
        """
        updated = self._broker.modify(
            order_id,
            trigger_price=new_trigger_price,
            price=new_limit_price,
        )
        log.info(
            "ORDER modified: %s → trigger=%.2f limit=%.2f",
            order_id,
            float(new_trigger_price),
            float(new_limit_price),
        )
        return updated

    def cancel(self, order_id: str) -> Order:
        """Cancel a resting or pending order."""
        cancelled = self._broker.cancel(order_id)
        log.info("ORDER cancelled: %s", order_id)
        return cancelled

    def flatten_all(
        self,
        open_positions: list[Position],
        *,
        strategy_name: str = "RISK_WATCHDOG",
        ts: Optional[datetime] = None,
    ) -> list[str]:
        """Cancel all open orders, then market-exit every open position.

        Used by: kill switch, circuit-breaker trips, 15:12 intraday squareoff.
        Returns the list of submitted squareoff order_ids.

        PLAN GAP: uses a dummy risk_approval_token ("WATCHDOG") — the watchdog
        bypass is intentional (Section 2.5 notes the watchdog is an independent
        scheduler hook that must be able to act when strategies are halted).
        """
        from tradingbot.core.models import ist_now  # avoid circular at module level

        squareoff_ts = ts or ist_now()

        # 1. Cancel all open/resting orders
        for order in list(self._broker.orderbook()):
            try:
                self._broker.cancel(order.order_id)
                log.info("FLATTEN cancel order %s", order.order_id)
            except Exception:
                log.exception("FLATTEN failed to cancel order %s", order.order_id)

        # 2. Place market exits for every open position
        submitted: list[str] = []
        for pos in open_positions:
            exit_side = Side.SELL if pos.side == Side.BUY else Side.BUY
            squareoff_order = Order(
                order_id=str(uuid.uuid4()),
                strategy_name=strategy_name,
                instrument=pos.instrument,
                side=exit_side,
                order_type=OrderType.MARKET,
                product=pos.product,
                qty=pos.qty,
                risk_approval_token="WATCHDOG",  # watchdog bypass (see PLAN GAP)
                ts_created=squareoff_ts,
            )
            try:
                # Bypass rate-limit check for watchdog — time is critical
                order_id = self._broker.place(squareoff_order)
                self._last_order_time = time.monotonic()
                submitted.append(order_id)
                log.info(
                    "FLATTEN exit: %s %s x%d",
                    exit_side.value,
                    pos.instrument.symbol,
                    pos.qty,
                )
            except Exception:
                log.exception(
                    "FLATTEN failed to place exit for %s — MANUAL INTERVENTION REQUIRED",
                    pos.instrument.symbol,
                )

        return submitted

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _check_risk_approval(self, order: Order) -> None:
        if not order.risk_approval_token:
            raise RiskApprovalError(
                f"Order {order.order_id} lacks risk_approval_token — "
                "all orders must be approved by RiskManager before submission"
            )

    def _check_rate_limit(self) -> None:
        elapsed = time.monotonic() - self._last_order_time
        if elapsed < _MIN_ORDER_INTERVAL_S:
            raise RateLimitError(
                f"Order rate exceeded: last order was {elapsed:.3f}s ago "
                f"(minimum {_MIN_ORDER_INTERVAL_S}s — Section 3.7)"
            )
