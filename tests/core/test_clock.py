"""Tests for core/clock.py — T03."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tradingbot.core.clock import Clock, LiveClock, SimClock

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")


class TestSimClock:
    def _make(self, h: int = 10, m: int = 30) -> SimClock:
        return SimClock(datetime(2024, 1, 15, h, m, tzinfo=IST))

    def test_now_returns_ist_aware(self):
        clk = self._make()
        now = clk.now()
        assert now.tzinfo is not None
        assert str(now.tzinfo) == "Asia/Kolkata"

    def test_now_correct_time(self):
        clk = self._make(10, 30)
        assert clk.now().hour == 10
        assert clk.now().minute == 30

    def test_advance_adds_delta(self):
        clk = self._make(9, 15)
        clk.advance(timedelta(minutes=5))
        assert clk.now().minute == 20

    def test_advance_crosses_hour(self):
        clk = self._make(9, 58)
        clk.advance(timedelta(minutes=5))
        assert clk.now().hour == 10
        assert clk.now().minute == 3

    def test_set_time_absolute(self):
        clk = self._make(9, 15)
        target = datetime(2024, 1, 15, 14, 0, tzinfo=IST)
        clk.set_time(target)
        assert clk.now().hour == 14

    def test_set_time_converts_utc_to_ist(self):
        clk = self._make()
        # 03:45 UTC = 09:15 IST
        dt_utc = datetime(2024, 1, 15, 3, 45, tzinfo=UTC)
        clk.set_time(dt_utc)
        assert clk.now().hour == 9
        assert clk.now().minute == 15

    def test_naive_init_raises(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            SimClock(datetime(2024, 1, 15, 10, 0))  # naive

    def test_naive_set_time_raises(self):
        clk = self._make()
        with pytest.raises(ValueError, match="timezone-aware"):
            clk.set_time(datetime(2024, 1, 15, 11, 0))  # naive

    def test_is_market_open_during_session(self):
        clk = SimClock(datetime(2024, 1, 15, 10, 30, tzinfo=IST))  # Monday trading day
        assert clk.is_market_open() is True

    def test_is_market_closed_before_open(self):
        clk = SimClock(datetime(2024, 1, 15, 8, 0, tzinfo=IST))
        assert clk.is_market_open() is False

    def test_is_market_closed_on_weekend(self):
        clk = SimClock(datetime(2024, 1, 20, 10, 30, tzinfo=IST))  # Saturday
        assert clk.is_market_open() is False

    def test_is_market_closed_on_holiday(self):
        clk = SimClock(datetime(2024, 1, 26, 10, 30, tzinfo=IST))  # Republic Day
        assert clk.is_market_open() is False

    def test_repr(self):
        clk = self._make(9, 15)
        assert "SimClock" in repr(clk)
        assert "2024" in repr(clk)

    def test_multiple_advances_are_cumulative(self):
        clk = self._make(9, 15)
        for _ in range(6):
            clk.advance(timedelta(minutes=5))
        assert clk.now().hour == 9
        assert clk.now().minute == 45


class TestLiveClock:
    def test_now_returns_ist_aware(self):
        clk = LiveClock()
        now = clk.now()
        assert now.tzinfo is not None

    def test_now_is_recent(self):
        from datetime import timezone
        clk = LiveClock()
        now = clk.now()
        utc_now = datetime.now(tz=timezone.utc)
        diff = abs((now.astimezone(UTC) - utc_now).total_seconds())
        assert diff < 5  # within 5 seconds

    def test_is_market_open_returns_bool(self):
        clk = LiveClock()
        result = clk.is_market_open()
        assert isinstance(result, bool)


class TestClockProtocol:
    def test_simclock_satisfies_protocol(self):
        clk = SimClock(datetime(2024, 1, 15, 10, 0, tzinfo=IST))
        assert isinstance(clk, Clock)

    def test_liveclock_satisfies_protocol(self):
        assert isinstance(LiveClock(), Clock)
