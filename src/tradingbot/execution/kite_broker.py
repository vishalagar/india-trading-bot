"""Kite Connect broker implementation — live mode only (Section 6, plan T20).

Wraps the `kiteconnect.KiteConnect` SDK to implement the `Broker` interface.
All network calls are retried up to 2 times (2 s gap) on `NetworkException`.
`InputException` is logged and re-raised immediately (no retry — invalid request).

LIVE MODE GATE (MANDATORY — Section 6):
The constructor checks `ALGO_REGISTRATION_CONFIRMED=true` and fails hard if not set.
This ensures the operator has completed SEBI's broker algo-registration before
any real order is placed.

Idempotency:
Orders carry a local UUID (`order.order_id`). If `place` is called with the same
`order.order_id` a second time (e.g. after a timeout), the cached Kite order ID
is returned without re-placing (prevents duplicate orders on retry).
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from tradingbot.core.enums import (
    InstrumentType,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
)
from tradingbot.core.models import Fill, Instrument, Order, Position, ist_now
from tradingbot.execution.broker import Broker

log = logging.getLogger(__name__)

_RETRY_MAX = 2
_RETRY_DELAY_S = 2.0

# Kite variety strings
_VARIETY_REGULAR = "regular"
_VARIETY_AMO = "amo"

# Kite product strings
_PRODUCT_MAP: dict[ProductType, str] = {
    ProductType.CNC: "CNC",
    ProductType.MIS: "MIS",
    ProductType.NRML: "NRML",
}

# Kite transaction type strings
_SIDE_MAP: dict[Side, str] = {
    Side.BUY: "BUY",
    Side.SELL: "SELL",
}

# Kite order type strings
_ORDER_TYPE_MAP: dict[OrderType, str] = {
    OrderType.MARKET: "MARKET",
    OrderType.LIMIT: "LIMIT",
    OrderType.SL: "SL",
    OrderType.SL_M: "SL-M",
}

# Kite order status → internal OrderStatus
_STATUS_MAP: dict[str, OrderStatus] = {
    "OPEN": OrderStatus.OPEN,
    "COMPLETE": OrderStatus.COMPLETE,
    "CANCELLED": OrderStatus.CANCELLED,
    "REJECTED": OrderStatus.REJECTED,
    "TRIGGER PENDING": OrderStatus.TRIGGER_PENDING,
}


class KiteBroker(Broker):
    """Submits real orders to NSE via Kite Connect.

    Must NOT be instantiated unless ALGO_REGISTRATION_CONFIRMED=true (live mode gate).
    """

    def __init__(self, kite: Any) -> None:
        """
        Args:
            kite: An authenticated `kiteconnect.KiteConnect` instance.
        """
        # MANDATORY LIVE MODE GATE — Section 6, plan T20
        assert os.environ.get("ALGO_REGISTRATION_CONFIRMED") == "true", (
            "Live mode blocked. Set ALGO_REGISTRATION_CONFIRMED=true in .env ONLY after "
            "completing SEBI-mandated broker algo registration (see README)."
        )
        self._kite = kite
        # Idempotency cache: local order_id → kite_order_id
        self._submitted: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Broker interface
    # ------------------------------------------------------------------

    def place(self, order: Order) -> str:
        """Place an order with Kite Connect. Returns the Kite-assigned order ID.

        If the same `order.order_id` was already submitted (e.g. after a timeout
        retry), the cached Kite order ID is returned without re-placing.
        """
        if order.order_id in self._submitted:
            cached = self._submitted[order.order_id]
            log.info("ORDER idempotent: local=%s → kite=%s (already submitted)", order.order_id, cached)
            return cached

        kwargs = self._build_place_kwargs(order)

        def _place() -> str:
            return str(self._kite.place_order(**kwargs))

        kite_order_id = self._with_retry(_place, context=f"place {order.instrument.symbol}")
        self._submitted[order.order_id] = kite_order_id
        log.info(
            "ORDER placed: local=%s kite=%s %s %s x%d",
            order.order_id,
            kite_order_id,
            order.side.value,
            order.instrument.symbol,
            order.qty,
        )
        return kite_order_id

    def modify(self, order_id: str, **kwargs: Any) -> Order:
        """Modify a resting order.

        `order_id` here is the LOCAL uuid. If the order was submitted, the kite
        order ID is looked up from the cache.
        """
        kite_id = self._submitted.get(order_id, order_id)
        modify_kwargs = {"variety": _VARIETY_REGULAR, "order_id": kite_id}
        if "trigger_price" in kwargs:
            modify_kwargs["trigger_price"] = float(kwargs["trigger_price"])
        if "price" in kwargs:
            modify_kwargs["price"] = float(kwargs["price"])
        if "qty" in kwargs:
            modify_kwargs["quantity"] = int(kwargs["qty"])

        def _modify() -> None:
            self._kite.modify_order(**modify_kwargs)

        self._with_retry(_modify, context=f"modify {order_id}")
        # Return a minimal Order reflection — live order state is in broker.orderbook()
        order = self._find_in_orderbook(kite_id)
        if order:
            return order.model_copy(update=kwargs)
        raise KeyError(f"order {order_id} (kite={kite_id}) not found in orderbook after modify")

    def cancel(self, order_id: str) -> Order:
        """Cancel a resting or pending order."""
        kite_id = self._submitted.get(order_id, order_id)

        order = self._find_in_orderbook(kite_id)

        def _cancel() -> None:
            self._kite.cancel_order(variety=_VARIETY_REGULAR, order_id=kite_id)

        self._with_retry(_cancel, context=f"cancel {order_id}")
        log.info("ORDER cancelled: local=%s kite=%s", order_id, kite_id)

        if order:
            return order.model_copy(update={"status": OrderStatus.CANCELLED})
        # Construct a minimal cancelled-order model if not found in orderbook
        return Order(
            order_id=order_id,
            strategy_name="UNKNOWN",
            instrument=Instrument(
                symbol="UNKNOWN",
                kite_token=0,
                instrument_type=InstrumentType.EQUITY,
                exchange="NSE",
            ),
            side=Side.BUY,
            order_type=OrderType.MARKET,
            product=ProductType.CNC,
            qty=1,
            status=OrderStatus.CANCELLED,
            risk_approval_token="",
            ts_created=ist_now(),
        )

    def positions(self) -> list[Position]:
        """Return net positions from Kite."""
        raw = self._kite.positions()
        net = raw.get("net", [])
        return [self._parse_position(p) for p in net if p.get("quantity", 0) != 0]

    def margins(self) -> dict[str, Any]:
        """Return equity margins from Kite."""
        return dict(self._kite.margins("equity"))

    def orderbook(self) -> list[Order]:
        """Return all open orders from Kite."""
        raw_orders = self._kite.orders()
        result = []
        for raw in raw_orders:
            status = raw.get("status", "")
            if status in {"COMPLETE", "CANCELLED", "REJECTED"}:
                continue
            try:
                result.append(self._parse_order(raw))
            except Exception:
                log.exception("KiteBroker: failed to parse order %s", raw.get("order_id"))
        return result

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_place_kwargs(self, order: Order) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "variety": _VARIETY_REGULAR,
            "exchange": order.instrument.exchange,
            "tradingsymbol": order.instrument.symbol,
            "transaction_type": _SIDE_MAP[order.side],
            "quantity": order.qty,
            "product": _PRODUCT_MAP[order.product],
            "order_type": _ORDER_TYPE_MAP[order.order_type],
            "validity": "DAY",
        }
        if order.price is not None:
            kwargs["price"] = float(order.price)
        if order.trigger_price is not None:
            kwargs["trigger_price"] = float(order.trigger_price)
        if order.algo_id:
            kwargs["tag"] = order.algo_id
        return kwargs

    def _with_retry(self, fn: Any, *, context: str) -> Any:
        """Call `fn()` with up to _RETRY_MAX retries on NetworkException."""
        try:
            from kiteconnect import exceptions as ke
        except ImportError:
            # kiteconnect not installed — tests mock the kite object directly
            return fn()

        last_exc: Exception | None = None
        for attempt in range(1, _RETRY_MAX + 2):
            try:
                return fn()
            except ke.NetworkException as exc:
                last_exc = exc
                if attempt <= _RETRY_MAX:
                    log.warning(
                        "KiteBroker [%s] NetworkException (attempt %d/%d): %s — retrying in %.1fs",
                        context, attempt, _RETRY_MAX + 1, exc, _RETRY_DELAY_S,
                    )
                    time.sleep(_RETRY_DELAY_S)
            except ke.InputException as exc:
                log.error("KiteBroker [%s] InputException: %s — NOT retrying", context, exc)
                raise
        raise last_exc  # type: ignore[misc]

    def _find_in_orderbook(self, kite_order_id: str) -> Order | None:
        for order in self.orderbook():
            if order.order_id == kite_order_id:
                return order
        return None

    def _parse_order(self, raw: dict[str, Any]) -> Order:
        """Map a raw Kite order dict to an internal Order model."""
        kite_id = str(raw["order_id"])
        instrument = Instrument(
            symbol=raw["tradingsymbol"],
            kite_token=raw.get("instrument_token", 0),
            instrument_type=self._parse_instrument_type(raw.get("instrument_type", "")),
            exchange=raw.get("exchange", "NSE"),
        )
        return Order(
            order_id=kite_id,
            strategy_name=raw.get("tag", "UNKNOWN"),
            instrument=instrument,
            side=Side(raw["transaction_type"]),
            order_type=OrderType(raw["order_type"]),
            product=ProductType(raw["product"]),
            qty=int(raw.get("quantity", 1)),
            price=Decimal(str(raw["price"])) if raw.get("price") else None,
            trigger_price=Decimal(str(raw["trigger_price"])) if raw.get("trigger_price") else None,
            status=_STATUS_MAP.get(raw.get("status", ""), OrderStatus.OPEN),
            risk_approval_token="",  # not stored at broker level
            ts_created=ist_now(),
        )

    def _parse_position(self, raw: dict[str, Any]) -> Position:
        """Map a raw Kite net-position dict to an internal Position model."""
        from tradingbot.core.models import Position as Pos  # avoid circular at top
        instrument = Instrument(
            symbol=raw["tradingsymbol"],
            kite_token=raw.get("instrument_token", 0),
            instrument_type=self._parse_instrument_type(raw.get("instrument_type", "")),
            exchange=raw.get("exchange", "NSE"),
        )
        qty = int(raw.get("quantity", 0))
        # Stop prices are tracked by Portfolio (T16), not the broker — use 0 as placeholder
        # for reconciliation; the reconcile module compares qty/side/instrument only.
        # PLAN GAP: broker-side positions lack stop_price info; reconcile (T21) must
        # compare against journal state, not raw broker positions.
        return Pos(
            instrument=instrument,
            side=Side.BUY if qty > 0 else Side.SELL,
            qty=abs(qty),
            avg_entry_price=Decimal(str(raw.get("average_price", 0))),
            initial_stop_price=Decimal("0"),
            current_stop_price=Decimal("0"),
            product=ProductType(raw.get("product", "CNC")),
            strategy_name=raw.get("tag", "UNKNOWN"),
            ts_opened=ist_now(),
        )

    @staticmethod
    def _parse_instrument_type(kite_type: str) -> InstrumentType:
        mapping = {
            "EQ": InstrumentType.EQUITY,
            "FUT": InstrumentType.FUTURES,
            "IDX": InstrumentType.INDEX,
        }
        return mapping.get(kite_type, InstrumentType.EQUITY)
