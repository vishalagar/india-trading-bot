"""Broker abstract interface (Section 2.4, 2.5, plan T15).

All concrete implementations (BacktestBroker, PaperBroker, KiteBroker) must
inherit from this base class. The interface is intentionally minimal: it covers
the operations that the OrderManager (T20) needs and that the reconcile module
(T21) needs to query.

`OrderManager` is the ONLY module that holds a Broker reference and may call
these methods. Strategies have no access to the Broker (Section 2.5).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from tradingbot.core.models import Fill, Order, Position


class Broker(ABC):
    """Abstract broker interface — swapped at startup via settings.yaml Mode."""

    @abstractmethod
    def place(self, order: Order) -> str:
        """Submit a new order. Returns the order_id (broker-assigned or local UUID)."""

    @abstractmethod
    def modify(self, order_id: str, **kwargs: Any) -> Order:
        """Modify a resting order (price, trigger_price, qty). Returns updated Order."""

    @abstractmethod
    def cancel(self, order_id: str) -> Order:
        """Cancel a resting order. Returns the cancelled Order."""

    @abstractmethod
    def positions(self) -> list[Position]:
        """Return a snapshot of all open positions held at the broker."""

    @abstractmethod
    def margins(self) -> dict[str, Any]:
        """Return margin summary: free_margin, used_margin, total_margin (INR as float)."""

    @abstractmethod
    def orderbook(self) -> list[Order]:
        """Return all currently open or resting orders."""
