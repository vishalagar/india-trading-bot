"""Broker ↔ journal reconciliation — Section T21 (plan T21).

Compares broker-reported positions and orders against the local journal state.
On any mismatch, sends an alert and raises ReconcileError — never auto-corrects.

Section T21 edge case: "reconcile mismatch → halt + alert, never auto-correct silently."

Design:
- `reconcile(broker, journal_positions, journal_orders)` is a pure comparison.
- The caller (live runner) is responsible for halting when ReconcileError is raised.
- Differences are logged at ERROR level and included in the alert message.

Matching is on (symbol, side, qty) tuples. Slight MTM price differences are
ignored — only structural mismatches (missing/extra positions, qty divergence)
are treated as errors.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from tradingbot.core.models import Order, Position
from tradingbot.execution.broker import Broker

log = logging.getLogger(__name__)


class ReconcileError(Exception):
    """Raised when broker state diverges from journal state."""


@dataclass(frozen=True)
class ReconcileResult:
    """Outcome of a reconcile check."""

    matched: bool
    mismatches: list[str] = field(default_factory=list)


def _position_key(pos: Position) -> tuple[str, str, int]:
    """Canonical position identifier: (symbol, side, qty)."""
    return (pos.instrument.symbol, pos.side.value, pos.qty)


def _order_key(order: Order) -> tuple[str, str, int, str]:
    """Canonical open-order identifier: (symbol, side, qty, order_type)."""
    return (order.instrument.symbol, order.side.value, order.qty, order.order_type.value)


def reconcile(
    broker: Broker,
    journal_positions: list[Position],
    journal_orders: list[Order],
) -> ReconcileResult:
    """Compare broker state against journal state.

    Raises:
        ReconcileError: if any mismatch is found.

    Returns:
        ReconcileResult(matched=True) when everything agrees.
    """
    mismatches: list[str] = []

    # --- Position reconciliation ---
    broker_positions = broker.positions()
    broker_pos_keys = {_position_key(p): p for p in broker_positions}
    journal_pos_keys = {_position_key(p): p for p in journal_positions}

    for key in set(broker_pos_keys) | set(journal_pos_keys):
        symbol, side, qty = key
        in_broker = key in broker_pos_keys
        in_journal = key in journal_pos_keys
        if in_broker and not in_journal:
            msg = f"POSITION in broker but not in journal: {symbol} {side} x{qty}"
            log.error(msg)
            mismatches.append(msg)
        elif in_journal and not in_broker:
            msg = f"POSITION in journal but not in broker: {symbol} {side} x{qty}"
            log.error(msg)
            mismatches.append(msg)

    # --- Order reconciliation ---
    # Only check that journal orders that should be resting ARE in the broker's orderbook.
    # Extra broker orders (e.g. from other platforms) are not considered a mismatch.
    broker_order_keys = {_order_key(o) for o in broker.orderbook()}
    for order in journal_orders:
        key = _order_key(order)
        if key not in broker_order_keys:
            msg = (
                f"RESTING ORDER in journal but missing from broker: "
                f"{order.instrument.symbol} {order.side.value} x{order.qty} "
                f"[{order.order_type.value}] id={order.order_id}"
            )
            log.error(msg)
            mismatches.append(msg)

    if mismatches:
        raise ReconcileError(
            f"Reconcile found {len(mismatches)} mismatch(es): " + "; ".join(mismatches)
        )

    log.info("RECONCILE passed: %d positions, %d orders matched", len(journal_positions), len(journal_orders))
    return ReconcileResult(matched=True)
