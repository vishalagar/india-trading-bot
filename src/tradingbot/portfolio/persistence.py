"""SQLite journal for orders, fills, trades, and daily snapshots (plan T16).

Provides crash recovery: the journal records every fill (with ENTRY/EXIT
context) so Portfolio state can be rebuilt from scratch on restart without
replaying full market data.

Schema overview:
  fills           — every entry/exit fill, with initial_stop_price and
                    exit_reason for rebuild fidelity
  trades          — completed round-trip trades (redundant with fills but
                    pre-computed for speed)
  daily_snapshots — EOD snapshot of equity/cash/P&L + circuit breaker state
                    + prev_trend_regime (for regime engine hysteresis)
  orders          — optional order log (for reconciliation by T21)

PLAN GAP (HALT_MONTH flag file): Section 3.3 says monthly halt reset requires
manually deleting a `HALT_MONTH` flag file. This module creates that file in
the journal directory and checks/deletes it in `reset_monthly_halt`. The
`RiskManager` (T20) calls `persistence.reset_monthly_halt()` before re-enabling
trading on a new month.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterator, Optional

from tradingbot.core.enums import ExitReason, TrendRegime
from tradingbot.core.models import (
    CostBreakdown,
    Fill,
    Instrument,
    Order,
    Position,
    Trade,
)
from tradingbot.risk.limits import CircuitBreakerState

from .portfolio import Portfolio

_DDL = """
CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    qty INTEGER NOT NULL,
    fill_price TEXT NOT NULL,
    ts TEXT NOT NULL,
    strategy_name TEXT NOT NULL,
    product TEXT NOT NULL,
    slippage_bps TEXT,
    cost_total TEXT,
    cost_json TEXT,
    initial_stop_price TEXT,
    target_price TEXT,
    exit_reason TEXT,
    instrument_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    trade_id TEXT PRIMARY KEY,
    trade_json TEXT NOT NULL,
    ts_created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    snapshot_date TEXT PRIMARY KEY,
    equity TEXT NOT NULL,
    cash TEXT NOT NULL,
    realized_pnl TEXT NOT NULL,
    circuit_state_json TEXT NOT NULL,
    prev_trend_regime TEXT NOT NULL,
    ts_created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    order_json TEXT NOT NULL,
    ts_created TEXT NOT NULL
);
"""

_HALT_MONTH_FILENAME = "HALT_MONTH"


class JournalDB:
    """SQLite-backed journal for fills, trades, and daily snapshots.

    Thread safety: not thread-safe — single-threaded use only (same as Portfolio).
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._halt_file = db_path.parent / _HALT_MONTH_FILENAME
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_DDL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------
    # Record methods
    # ------------------------------------------------------------------

    def record_fill(
        self,
        fill: Fill,
        *,
        initial_stop_price: Optional[Decimal] = None,
        target_price: Optional[Decimal] = None,
        exit_reason: Optional[ExitReason] = None,
    ) -> None:
        """Persist a fill.

        Pass initial_stop_price + target_price for ENTRY fills.
        Pass exit_reason for EXIT fills.
        """
        cost = fill.cost_breakdown
        with self._tx():
            self._conn.execute(
                """INSERT OR REPLACE INTO fills VALUES
                (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    fill.fill_id,
                    fill.order_id,
                    fill.instrument.symbol,
                    fill.side.value,
                    fill.qty,
                    str(fill.fill_price),
                    fill.ts.isoformat(),
                    fill.strategy_name,
                    fill.product.value,
                    str(fill.slippage_bps) if fill.slippage_bps is not None else None,
                    str(cost.total) if cost else None,
                    cost.model_dump_json() if cost else None,
                    str(initial_stop_price) if initial_stop_price is not None else None,
                    str(target_price) if target_price is not None else None,
                    exit_reason.value if exit_reason is not None else None,
                    fill.instrument.model_dump_json(),
                ),
            )

    def record_trade(self, trade: Trade) -> None:
        """Persist a completed trade."""
        with self._tx():
            self._conn.execute(
                "INSERT OR REPLACE INTO trades VALUES (?,?,?)",
                (trade.trade_id, trade.model_dump_json(), datetime.utcnow().isoformat()),
            )

    def record_order(self, order: Order) -> None:
        """Persist an order (optional — used by order manager T20 for reconciliation)."""
        with self._tx():
            self._conn.execute(
                "INSERT OR REPLACE INTO orders VALUES (?,?,?)",
                (order.order_id, order.model_dump_json(), order.ts_created.isoformat()),
            )

    def record_daily_snapshot(
        self,
        snapshot_date: date,
        equity: Decimal,
        cash: Decimal,
        realized_pnl: Decimal,
        circuit_state: CircuitBreakerState,
        prev_trend_regime: TrendRegime,
    ) -> None:
        """Persist EOD snapshot for crash recovery."""
        circuit_json = json.dumps(
            {
                "daily_halted": circuit_state.daily_halted,
                "weekly_halted": circuit_state.weekly_halted,
                "monthly_halted": circuit_state.monthly_halted,
            }
        )
        with self._tx():
            self._conn.execute(
                "INSERT OR REPLACE INTO daily_snapshots VALUES (?,?,?,?,?,?,?)",
                (
                    snapshot_date.isoformat(),
                    str(equity),
                    str(cash),
                    str(realized_pnl),
                    circuit_json,
                    prev_trend_regime.value,
                    datetime.utcnow().isoformat(),
                ),
            )

    # ------------------------------------------------------------------
    # Rebuild / recovery
    # ------------------------------------------------------------------

    def rebuild_from_journal(
        self, initial_capital: Decimal
    ) -> tuple[Portfolio, CircuitBreakerState, TrendRegime]:
        """Reconstruct Portfolio state and ancillary state from the journal.

        Returns (portfolio, circuit_state, prev_trend_regime).

        Algorithm:
        1. Replay all fills in chronological order to rebuild open positions.
        2. Load the most-recent daily_snapshot for circuit state and
           prev_trend_regime (these are not re-derivable from fills alone).

        The rebuild is always from the beginning of the journal; for large
        live journals, the daily_snapshot could be used to seed the Portfolio's
        cash/realized_pnl and only replay fills since the snapshot date —
        deferred as PLAN GAP since backtest journals are processed fully.
        # PLAN GAP: incremental rebuild (from last snapshot date) not yet
        # implemented — deferred to live/paper optimisation once T19–T21 exist.
        """
        portfolio = Portfolio(initial_capital=initial_capital)

        rows = self._conn.execute(
            "SELECT * FROM fills ORDER BY ts ASC"
        ).fetchall()

        for row in rows:
            fill = self._row_to_fill(row)
            initial_stop = (
                Decimal(row["initial_stop_price"])
                if row["initial_stop_price"] is not None
                else None
            )
            target_p = (
                Decimal(row["target_price"])
                if row["target_price"] is not None
                else None
            )
            exit_r = (
                ExitReason(row["exit_reason"])
                if row["exit_reason"] is not None
                else None
            )

            if initial_stop is not None:
                # ENTRY fill
                portfolio.open_position(fill, initial_stop, target_price=target_p)
            elif exit_r is not None:
                # EXIT fill
                portfolio.close_position(fill, exit_r)
            # else: unclassified fill — skip (should not happen with correct recording)

        # Circuit state and prev_trend_regime from last snapshot
        snapshot = self._conn.execute(
            "SELECT * FROM daily_snapshots ORDER BY snapshot_date DESC LIMIT 1"
        ).fetchone()

        if snapshot:
            cs_dict = json.loads(snapshot["circuit_state_json"])
            circuit_state = CircuitBreakerState(**cs_dict)
            prev_trend_regime = TrendRegime(snapshot["prev_trend_regime"])
        else:
            circuit_state = CircuitBreakerState()
            prev_trend_regime = TrendRegime.RANGING

        return portfolio, circuit_state, prev_trend_regime

    # ------------------------------------------------------------------
    # HALT_MONTH flag file (Section 3.3)
    # ------------------------------------------------------------------

    def is_monthly_halted(self) -> bool:
        """Return True if the HALT_MONTH flag file exists."""
        return self._halt_file.exists()

    def set_monthly_halt(self) -> None:
        """Create the HALT_MONTH flag file — requires manual deletion to resume."""
        self._halt_file.touch()

    def reset_monthly_halt(self) -> bool:
        """Delete the HALT_MONTH flag file. Returns True if the file existed."""
        if self._halt_file.exists():
            self._halt_file.unlink()
            return True
        return False

    # ------------------------------------------------------------------
    # Read helpers
    # ------------------------------------------------------------------

    def load_trades(self) -> list[Trade]:
        """Load all recorded trades from the journal."""
        rows = self._conn.execute(
            "SELECT trade_json FROM trades ORDER BY ts_created ASC"
        ).fetchall()
        return [Trade.model_validate_json(row["trade_json"]) for row in rows]

    def load_fills_since(self, since: date) -> list[tuple[Fill, dict]]:
        """Load fills from a given date (inclusive) with their metadata."""
        rows = self._conn.execute(
            "SELECT * FROM fills WHERE ts >= ? ORDER BY ts ASC",
            (since.isoformat(),),
        ).fetchall()
        return [(self._row_to_fill(row), dict(row)) for row in rows]

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _row_to_fill(self, row: sqlite3.Row) -> Fill:
        instrument = Instrument.model_validate_json(row["instrument_json"])
        cost_breakdown = (
            CostBreakdown.model_validate_json(row["cost_json"])
            if row["cost_json"]
            else None
        )
        from tradingbot.core.enums import ProductType, Side

        return Fill(
            fill_id=row["fill_id"],
            order_id=row["order_id"],
            instrument=instrument,
            side=Side(row["side"]),
            qty=int(row["qty"]),
            fill_price=Decimal(row["fill_price"]),
            ts=datetime.fromisoformat(row["ts"]),
            strategy_name=row["strategy_name"],
            product=ProductType(row["product"]),
            slippage_bps=Decimal(row["slippage_bps"]) if row["slippage_bps"] else None,
            cost_breakdown=cost_breakdown,
        )

    @contextmanager
    def _tx(self) -> Iterator[None]:
        try:
            yield
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
