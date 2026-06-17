"""IST-aware cron-style scheduler for the live/paper trading loop (plan T21).

The scheduler holds a list of (label, time_ist, callable) tuples and fires
each callable at its scheduled IST time within the trading day. It is designed
to be driven by the runner's event loop — not by background threads — so it
is safe to call `check_and_fire` once per loop iteration without any locking.

IST scheduled points (Section 3.6, T21):
  09:00 — morning prep (token check, re-place overnight stops)
  09:15 — session open (start tick feed)
  09:30 — ORB pre-condition evaluation (first fired at 09:30:05 by ORB strategy)
  13:00 — ORB entry cutoff
  15:12 — S1 intraday square-off (force-close MIS positions)
  15:25 — verify no unintended MIS positions remain
  18:45 — EOD reconcile, snapshot, Telegram daily summary
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time
from typing import Callable
from zoneinfo import ZoneInfo

from tradingbot.core.clock import Clock

log = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")


class ScheduledTask:
    """One named task fired at a specific IST time of day."""

    def __init__(
        self,
        label: str,
        fire_at: time,
        fn: Callable[[], None],
    ) -> None:
        self.label = label
        self.fire_at = fire_at
        self.fn = fn
        self._last_fired_date: date | None = None

    def should_fire(self, now: datetime) -> bool:
        """Return True if this task is due to fire right now."""
        now_ist = now.astimezone(IST)
        today = now_ist.date()
        if self._last_fired_date == today:
            return False
        return now_ist.time() >= self.fire_at

    def fire(self, now: datetime) -> None:
        """Execute the task and record the fire date."""
        self._last_fired_date = now.astimezone(IST).date()
        log.info("SCHEDULER firing: %s", self.label)
        try:
            self.fn()
        except Exception:
            log.exception("SCHEDULER task %s raised an exception", self.label)


class Scheduler:
    """Drives IST-timed tasks from the live runner event loop.

    Usage:
        scheduler = Scheduler(clock)
        scheduler.add("morning_prep", time(9, 0), prep_fn)
        scheduler.add("squareoff", time(15, 12), squareoff_fn)

        # In the event loop:
        scheduler.check_and_fire()

    Tasks fire at most once per calendar day. Order within the same second is
    determined by insertion order (earliest-added fires first).
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._tasks: list[ScheduledTask] = []

    def add(self, label: str, fire_at: time, fn: Callable[[], None]) -> None:
        """Register a new scheduled task."""
        self._tasks.append(ScheduledTask(label, fire_at, fn))

    def check_and_fire(self) -> list[str]:
        """Check all tasks and fire any that are due. Returns labels of fired tasks."""
        now = self._clock.now()
        fired = []
        for task in self._tasks:
            if task.should_fire(now):
                task.fire(now)
                fired.append(task.label)
        return fired

    def reset_daily(self) -> None:
        """Clear fire history — call at start of each trading day in tests."""
        for task in self._tasks:
            task._last_fired_date = None
