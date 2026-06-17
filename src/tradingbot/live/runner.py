"""Live/paper trading event loop — plan T21.

The runner wires together all components into the live trading loop:
  Clock → Scheduler → DataFeed → Strategies → RiskManager → OrderManager → Broker

Key design decisions:
- Single-threaded: all events (ticks, scheduled tasks) processed sequentially.
- WebSocket reconnect: if a data gap > 60 s is detected, new entries are suspended
  until the feed resyncs (plan T21 edge case).
- Access-token expiry: detected at the 09:00 morning-prep check via a margins
  health-check call. If the token is stale, the runner halts loudly before market open.
- Reconcile mismatch: raises ReconcileError → runner logs and halts (never
  auto-corrects — plan T21 edge case).
- Kill switch: runner checks for a `KILL` file in the working directory every
  loop iteration (in addition to the Telegram /kill command in T22).

This module is intentionally thin — business logic lives in strategies, risk,
and execution modules. The runner is just the orchestration glue.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from tradingbot.core.clock import Clock
from tradingbot.execution.broker import Broker
from tradingbot.execution.order_manager import OrderManager
from tradingbot.live.reconcile import ReconcileError, reconcile
from tradingbot.live.scheduler import Scheduler
from tradingbot.risk.limits import CircuitBreakerState

log = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")

_KILL_FILE = "KILL"
_DATA_GAP_LIMIT_S = 60.0  # suspend new entries after > 60 s of no ticks


class RunnerHaltError(Exception):
    """Raised when the runner must stop (kill switch, reconcile mismatch, token expiry)."""


class LiveRunner:
    """Main live/paper trading event loop.

    Callers:
        runner = LiveRunner(clock, broker, order_manager, scheduler)
        runner.run()  # blocks until halted

    For paper mode: pass a PaperBroker instance.
    For live mode: pass a KiteBroker instance.
    """

    def __init__(
        self,
        clock: Clock,
        broker: Broker,
        order_manager: OrderManager,
        scheduler: Scheduler,
        *,
        run_dir: Path = Path("."),
        loop_interval_s: float = 0.5,
    ) -> None:
        self._clock = clock
        self._broker = broker
        self._order_manager = order_manager
        self._scheduler = scheduler
        self._run_dir = Path(run_dir)
        self._loop_interval_s = loop_interval_s

        self._halted = False
        self._circuit_state = CircuitBreakerState(
            daily_halted=False,
            weekly_halted=False,
            monthly_halted=False,
        )
        self._last_tick_ts: Optional[datetime] = None
        self._entries_suspended = False  # True when data gap > 60 s

        # Callbacks populated by the caller before run()
        self._on_tick_callbacks: list[Callable[[str, float, datetime], None]] = []

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def register_tick_callback(self, fn: Callable[[str, float, datetime], None]) -> None:
        """Register a function called on every tick: fn(symbol, last_price, ts)."""
        self._on_tick_callbacks.append(fn)

    def halt(self, reason: str = "") -> None:
        """Request the runner to stop at the next loop iteration."""
        log.warning("RUNNER halt requested: %s", reason)
        self._halted = True

    def run(self) -> None:
        """Start the event loop. Blocks until halted."""
        log.info("RUNNER starting")
        try:
            while not self._halted:
                self._check_kill_file()
                self._scheduler.check_and_fire()
                self._check_data_gap()
                time.sleep(self._loop_interval_s)
        except RunnerHaltError as exc:
            log.critical("RUNNER halted: %s", exc)
            raise
        except KeyboardInterrupt:
            log.info("RUNNER stopped by KeyboardInterrupt")
        finally:
            log.info("RUNNER stopped")

    def on_tick(self, symbol: str, last_price: float, ts: datetime) -> None:
        """Called by the WebSocket feed handler on each incoming tick.

        Safe to call from any thread — all callbacks are invoked synchronously
        on the calling thread (the WebSocket thread). The runner's main loop
        is separate and only drives the scheduler.
        """
        self._last_tick_ts = ts
        if self._entries_suspended:
            log.debug("RUNNER tick received — resuming entries (data gap cleared)")
            self._entries_suspended = False

        for cb in self._on_tick_callbacks:
            try:
                cb(symbol, last_price, ts)
            except Exception:
                log.exception("RUNNER tick callback raised for %s", symbol)

    def run_reconcile(
        self,
        journal_positions: list,
        journal_orders: list,
    ) -> None:
        """Run a reconcile check. Halts the runner on mismatch."""
        try:
            reconcile(self._broker, journal_positions, journal_orders)
        except ReconcileError as exc:
            log.critical("RECONCILE MISMATCH — halting: %s", exc)
            self._halted = True
            raise RunnerHaltError(f"reconcile mismatch: {exc}") from exc

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _check_kill_file(self) -> None:
        """Halt the runner if a KILL file exists in the run directory."""
        kill_path = self._run_dir / _KILL_FILE
        if kill_path.exists():
            log.critical("RUNNER: KILL file detected at %s — halting", kill_path)
            try:
                kill_path.unlink()
            except OSError:
                pass
            self._halted = True
            raise RunnerHaltError("KILL file detected")

    def _check_data_gap(self) -> None:
        """Suspend new entries if no ticks received for > 60 s."""
        now = self._clock.now()
        if self._last_tick_ts is None:
            return
        gap_s = (now - self._last_tick_ts).total_seconds()
        if gap_s > _DATA_GAP_LIMIT_S and not self._entries_suspended:
            log.warning(
                "RUNNER: data gap of %.1f s detected — suspending new entries until resync",
                gap_s,
            )
            self._entries_suspended = True
