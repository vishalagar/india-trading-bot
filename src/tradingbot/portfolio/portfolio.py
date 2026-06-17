"""Portfolio — positions, cash, equity, P&L tracking (plan T16).

Pure: no I/O, no network. The backtest engine (T17) and live runner (T21)
drive state changes by calling open_position / close_position / update_mtm /
update_stop.

Cash model (unified for equity and futures):
  - Entry fills: cash -= cost.total  (costs paid; notional not deducted —
    unrealized P&L represents the position's equity contribution)
  - Exit fills: cash += gross_pnl − exit_cost
  - equity = cash + Σ(pos.unrealized_pnl for open positions)

This works for both equity (S2) and futures (S1/S3): for equity, the "asset
value" is implicitly in unrealized_pnl (gain/loss from entry); for futures,
margin is tracked by the broker, so only the running MTM delta appears here.
equity ≈ CAPITAL + total_net_pnl_realised + total_unrealised_pnl.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional

from tradingbot.core.enums import ExitReason, Side
from tradingbot.core.models import Fill, Instrument, Position, Trade


@dataclass
class Portfolio:
    """Mutable portfolio ledger.

    Not thread-safe — single-threaded engine only.
    """

    initial_capital: Decimal
    _cash: Decimal = field(init=False)
    _positions: dict[str, Position] = field(default_factory=dict, init=False)
    _entry_fills: dict[str, Fill] = field(default_factory=dict, init=False)
    _realized_pnl: Decimal = field(default_factory=lambda: Decimal("0"), init=False)
    _trades: list[Trade] = field(default_factory=list, init=False)
    _start_of_day_equity: Decimal = field(init=False)

    def __post_init__(self) -> None:
        self._cash = self.initial_capital
        self._start_of_day_equity = self.initial_capital

    # ------------------------------------------------------------------
    # State mutation
    # ------------------------------------------------------------------

    def open_position(
        self,
        fill: Fill,
        initial_stop_price: Decimal,
        *,
        target_price: Optional[Decimal] = None,
    ) -> None:
        """Record an entry fill and open a new position.

        Raises ValueError if a position for the same symbol is already open
        (the plan forbids two strategies holding the same instrument — Section 3.4).
        """
        symbol = fill.instrument.symbol
        if symbol in self._positions:
            raise ValueError(
                f"open_position: position already exists for {symbol}. "
                "Close it before opening a new one."
            )
        cost = fill.cost_breakdown.total if fill.cost_breakdown else Decimal("0")
        self._cash -= cost
        self._entry_fills[symbol] = fill
        self._positions[symbol] = Position(
            instrument=fill.instrument,
            side=fill.side,
            qty=fill.qty,
            avg_entry_price=fill.fill_price,
            initial_stop_price=initial_stop_price,
            current_stop_price=initial_stop_price,
            target_price=target_price,
            strategy_name=fill.strategy_name,
            product=fill.product,
            ts_opened=fill.ts,
        )

    def close_position(
        self,
        fill: Fill,
        exit_reason: ExitReason = ExitReason.SIGNAL_EXIT,
    ) -> Trade:
        """Record an exit fill, close the position, and return the completed Trade.

        Raises KeyError if no position is open for the fill's symbol.
        """
        symbol = fill.instrument.symbol
        if symbol not in self._positions:
            raise KeyError(f"close_position: no open position for {symbol}")

        pos = self._positions[symbol]
        entry_fill = self._entry_fills.get(symbol)

        direction = Decimal("1") if pos.side == Side.BUY else Decimal("-1")
        gross_pnl = (
            direction
            * (fill.fill_price - pos.avg_entry_price)
            * Decimal(str(pos.qty))
        )

        entry_cost = (
            entry_fill.cost_breakdown.total
            if entry_fill and entry_fill.cost_breakdown
            else Decimal("0")
        )
        exit_cost = fill.cost_breakdown.total if fill.cost_breakdown else Decimal("0")
        total_cost = entry_cost + exit_cost
        net_pnl = gross_pnl - total_cost

        # Entry cost was already deducted on open_position; add gross_pnl - exit_cost
        self._cash += gross_pnl - exit_cost
        self._realized_pnl += net_pnl

        per_unit_risk = abs(pos.avg_entry_price - pos.initial_stop_price)
        r_multiple: Optional[Decimal] = None
        if per_unit_risk > 0:
            risk_amount = per_unit_risk * Decimal(str(pos.qty))
            r_multiple = net_pnl / risk_amount if risk_amount > 0 else None

        trade = Trade(
            trade_id=str(uuid.uuid4()),
            strategy_name=pos.strategy_name,
            instrument=pos.instrument,
            side=pos.side,
            product=pos.product,
            qty=pos.qty,
            entry_price=pos.avg_entry_price,
            exit_price=fill.fill_price,
            entry_ts=pos.ts_opened,
            exit_ts=fill.ts,
            exit_reason=exit_reason,
            gross_pnl=gross_pnl,
            total_cost=total_cost,
            net_pnl=net_pnl,
            slippage_entry_bps=(entry_fill.slippage_bps if entry_fill else None),
            slippage_exit_bps=fill.slippage_bps,
            initial_stop_price=pos.initial_stop_price,
            r_multiple=r_multiple,
        )

        del self._positions[symbol]
        self._entry_fills.pop(symbol, None)
        self._trades.append(trade)
        return trade

    def update_mtm(self, symbol: str, price: Decimal) -> None:
        """Update mark-to-market price for an open position (called on each bar close)."""
        if symbol not in self._positions:
            return
        self._positions[symbol] = self._positions[symbol].model_copy(
            update={"last_mtm_price": price}
        )

    def update_stop(self, symbol: str, new_stop_price: Decimal) -> None:
        """Update current_stop_price for breakeven/trailing stop logic (Section 3.5)."""
        if symbol not in self._positions:
            return
        self._positions[symbol] = self._positions[symbol].model_copy(
            update={"current_stop_price": new_stop_price}
        )

    def record_start_of_day(self) -> None:
        """Snapshot equity at session open for day-P&L circuit breaker (Section 3.3)."""
        self._start_of_day_equity = self.equity

    # ------------------------------------------------------------------
    # Read-only access
    # ------------------------------------------------------------------

    @property
    def equity(self) -> Decimal:
        """Cash + unrealized MTM on all open positions."""
        unrealized = sum(
            pos.unrealized_pnl or Decimal("0") for pos in self._positions.values()
        )
        return self._cash + unrealized

    @property
    def cash(self) -> Decimal:
        return self._cash

    @property
    def realized_pnl(self) -> Decimal:
        return self._realized_pnl

    @property
    def start_of_day_equity(self) -> Decimal:
        return self._start_of_day_equity

    @property
    def positions(self) -> dict[str, Position]:
        """Snapshot of open positions (copy, not live reference)."""
        return dict(self._positions)

    @property
    def trades(self) -> list[Trade]:
        """All completed trades (copy)."""
        return list(self._trades)

    def position(self, symbol: str) -> Optional[Position]:
        return self._positions.get(symbol)

    def has_position(self, symbol: str) -> bool:
        return symbol in self._positions
