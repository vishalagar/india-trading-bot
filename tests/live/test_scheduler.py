"""Tests for live/scheduler.py (T21)."""
from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from tradingbot.live.scheduler import Scheduler, ScheduledTask

IST = ZoneInfo("Asia/Kolkata")


class FakeClock:
    def __init__(self, dt: datetime) -> None:
        self._now = dt

    def now(self) -> datetime:
        return self._now

    def set(self, dt: datetime) -> None:
        self._now = dt

    def is_market_open(self) -> bool:
        return True


def _ist(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2025, 6, 2, hour, minute, second, tzinfo=IST)


# ---------------------------------------------------------------------------
# ScheduledTask
# ---------------------------------------------------------------------------

class TestScheduledTask:
    def test_fires_when_time_reached(self):
        calls = []
        task = ScheduledTask("test", time(9, 0), lambda: calls.append(1))
        now = _ist(9, 0)
        assert task.should_fire(now) is True
        task.fire(now)
        assert calls == [1]

    def test_does_not_fire_before_time(self):
        task = ScheduledTask("test", time(9, 0), lambda: None)
        assert task.should_fire(_ist(8, 59)) is False

    def test_fires_after_time(self):
        task = ScheduledTask("test", time(9, 0), lambda: None)
        assert task.should_fire(_ist(9, 1)) is True

    def test_fires_only_once_per_day(self):
        calls = []
        task = ScheduledTask("test", time(9, 0), lambda: calls.append(1))
        now = _ist(9, 0)
        task.fire(now)
        assert task.should_fire(now) is False
        assert len(calls) == 1

    def test_fires_again_on_new_day(self):
        calls = []
        task = ScheduledTask("test", time(9, 0), lambda: calls.append(1))
        day1 = datetime(2025, 6, 2, 9, 0, tzinfo=IST)
        task.fire(day1)
        day2 = datetime(2025, 6, 3, 9, 0, tzinfo=IST)
        assert task.should_fire(day2) is True
        task.fire(day2)
        assert len(calls) == 2

    def test_exception_in_fn_is_caught(self):
        def bad():
            raise RuntimeError("boom")
        task = ScheduledTask("test", time(9, 0), bad)
        now = _ist(9, 0)
        # Should not raise
        task.fire(now)


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

class TestScheduler:
    def test_fires_due_task(self):
        calls = []
        clock = FakeClock(_ist(9, 0))
        sched = Scheduler(clock)
        sched.add("prep", time(9, 0), lambda: calls.append("prep"))
        fired = sched.check_and_fire()
        assert "prep" in fired
        assert "prep" in calls

    def test_does_not_fire_not_yet_due(self):
        calls = []
        clock = FakeClock(_ist(8, 59))
        sched = Scheduler(clock)
        sched.add("prep", time(9, 0), lambda: calls.append("prep"))
        fired = sched.check_and_fire()
        assert fired == []
        assert calls == []

    def test_fires_multiple_tasks(self):
        calls = []
        clock = FakeClock(_ist(10, 0))
        sched = Scheduler(clock)
        sched.add("a", time(9, 0), lambda: calls.append("a"))
        sched.add("b", time(9, 30), lambda: calls.append("b"))
        sched.add("c", time(10, 30), lambda: calls.append("c"))
        sched.check_and_fire()
        assert "a" in calls
        assert "b" in calls
        assert "c" not in calls

    def test_task_fires_only_once_without_reset(self):
        calls = []
        clock = FakeClock(_ist(9, 0))
        sched = Scheduler(clock)
        sched.add("prep", time(9, 0), lambda: calls.append("prep"))
        sched.check_and_fire()
        sched.check_and_fire()
        assert len(calls) == 1

    def test_reset_daily_allows_refiring(self):
        calls = []
        clock = FakeClock(_ist(9, 0))
        sched = Scheduler(clock)
        sched.add("prep", time(9, 0), lambda: calls.append("prep"))
        sched.check_and_fire()
        sched.reset_daily()
        sched.check_and_fire()
        assert len(calls) == 2

    def test_returns_fired_labels(self):
        clock = FakeClock(_ist(18, 45))
        sched = Scheduler(clock)
        sched.add("eod", time(18, 45), lambda: None)
        fired = sched.check_and_fire()
        assert fired == ["eod"]
