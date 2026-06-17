"""Tests for core/calendar.py — T03."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tradingbot.core.calendar import (
    banknifty_monthly_expiry,
    is_expiry_day,
    is_market_open_at,
    is_trading_day,
    n_trading_days_after,
    n_trading_days_before,
    next_trading_day,
    nifty_monthly_expiry,
    prev_trading_day,
    session_close,
    session_open,
    trading_days_between,
)

IST = ZoneInfo("Asia/Kolkata")

# Known NSE holidays for test fixtures
_TEST_HOLIDAYS = frozenset([
    date(2024, 1, 26),  # Republic Day
    date(2024, 3, 25),  # Holi
    date(2024, 3, 29),  # Good Friday
])


class TestIsTradingDay:
    def test_weekday_not_holiday(self):
        assert is_trading_day(date(2024, 1, 15)) is True  # Monday

    def test_saturday_is_not_trading(self):
        assert is_trading_day(date(2024, 1, 20)) is False  # Saturday

    def test_sunday_is_not_trading(self):
        assert is_trading_day(date(2024, 1, 21)) is False  # Sunday

    def test_known_holiday_republic_day(self):
        assert is_trading_day(date(2024, 1, 26)) is False  # Republic Day

    def test_known_holiday_good_friday(self):
        assert is_trading_day(date(2024, 3, 29)) is False  # Good Friday 2024

    def test_day_after_holiday_is_trading(self):
        # Jan 27 (Saturday 2024) — not trading because it's Saturday
        # Jan 29 (Monday 2024) should be trading
        assert is_trading_day(date(2024, 1, 29)) is True

    def test_with_custom_holidays(self):
        custom = frozenset([date(2024, 2, 5)])
        assert is_trading_day(date(2024, 2, 5), holidays=custom) is False
        assert is_trading_day(date(2024, 2, 6), holidays=custom) is True


class TestSessionTimes:
    def test_session_open_ist(self):
        dt = session_open(date(2024, 1, 15))
        assert dt.hour == 9
        assert dt.minute == 15
        assert str(dt.tzinfo) == "Asia/Kolkata"

    def test_session_close_ist(self):
        dt = session_close(date(2024, 1, 15))
        assert dt.hour == 15
        assert dt.minute == 30

    def test_session_open_returns_ist_aware(self):
        dt = session_open(date(2024, 3, 1))
        assert dt.tzinfo is not None


class TestNextPrevTradingDay:
    def test_next_from_friday_skips_weekend(self):
        fri = date(2024, 1, 5)  # Friday
        assert next_trading_day(fri) == date(2024, 1, 8)  # Monday

    def test_next_skips_holiday(self):
        # Jan 25 (Thursday) → skip Jan 26 (Republic Day) and Jan 27 (Sat) → Jan 29 (Mon)
        assert next_trading_day(date(2024, 1, 25)) == date(2024, 1, 29)

    def test_prev_from_monday_skips_weekend(self):
        mon = date(2024, 1, 8)  # Monday
        assert prev_trading_day(mon) == date(2024, 1, 5)  # Friday

    def test_prev_skips_holiday(self):
        # Jan 29 (Mon) → prev = Jan 25 (Thu), skipping Jan 26 (Sat) and Jan 27 (Sun) and Jan 28 (holiday)
        # Actually Jan 27 is Saturday, Jan 28 is Sunday, Jan 29 prev = Jan 25
        assert prev_trading_day(date(2024, 1, 29)) == date(2024, 1, 25)


class TestTradingDaysBetween:
    def test_one_week(self):
        days = trading_days_between(date(2024, 1, 8), date(2024, 1, 12))
        # Mon–Fri, no holidays in this range
        assert len(days) == 5
        assert days[0] == date(2024, 1, 8)
        assert days[-1] == date(2024, 1, 12)

    def test_excludes_weekends(self):
        days = trading_days_between(date(2024, 1, 5), date(2024, 1, 8))
        # Fri + Mon = 2 trading days
        assert date(2024, 1, 6) not in days  # Saturday
        assert date(2024, 1, 7) not in days  # Sunday

    def test_start_eq_end_is_trading(self):
        days = trading_days_between(date(2024, 1, 8), date(2024, 1, 8))
        assert days == [date(2024, 1, 8)]

    def test_empty_range(self):
        days = trading_days_between(date(2024, 1, 9), date(2024, 1, 8))
        assert days == []


class TestNTradingDays:
    def test_n_after(self):
        # From Monday, 3 trading days after = Thursday (same week, no holidays)
        result = n_trading_days_after(date(2024, 1, 8), 3)
        assert result == date(2024, 1, 11)

    def test_n_before(self):
        result = n_trading_days_before(date(2024, 1, 12), 3)  # Friday → Tuesday
        assert result == date(2024, 1, 9)

    def test_n_zero_after(self):
        # 0 days after = same day (no movement)
        d = date(2024, 1, 8)
        assert n_trading_days_after(d, 0) == d

    def test_n_zero_before(self):
        d = date(2024, 1, 8)
        assert n_trading_days_before(d, 0) == d


class TestMonthlyExpiry:
    def test_jan_2024_nifty(self):
        # January 2024: last Thursday = Jan 25
        expiry = nifty_monthly_expiry(2024, 1)
        assert expiry == date(2024, 1, 25)
        assert expiry.weekday() == 3  # Thursday

    def test_feb_2024_nifty(self):
        # February 2024: last Thursday = Feb 29 (leap year)
        expiry = nifty_monthly_expiry(2024, 2)
        assert expiry == date(2024, 2, 29)

    def test_dec_expiry_wraps_year(self):
        expiry = nifty_monthly_expiry(2023, 12)
        assert expiry.month == 12
        assert expiry.weekday() == 3

    def test_holiday_bumps_to_wednesday(self):
        # If the last Thursday is a holiday, expiry moves to Wednesday
        # We test this by injecting a custom holiday set
        # Find a month where last Thursday is in our test holidays
        # Jan 2024: last Thursday = Jan 25 (not a holiday in our set)
        # This test verifies the logic by using a patched holiday set
        from unittest.mock import patch
        from tradingbot.core import calendar as cal_module

        # Force Jan 25 2024 to be a holiday
        forced_holidays = frozenset([date(2024, 1, 25)])
        with patch.object(cal_module, "_holidays", return_value=forced_holidays):
            expiry = nifty_monthly_expiry(2024, 1)
        assert expiry == date(2024, 1, 24)  # Wednesday

    def test_banknifty_same_as_nifty(self):
        assert banknifty_monthly_expiry(2024, 3) == nifty_monthly_expiry(2024, 3)

    def test_is_expiry_day_true(self):
        expiry = nifty_monthly_expiry(2024, 1)
        assert is_expiry_day("NIFTY", expiry) is True

    def test_is_expiry_day_false(self):
        assert is_expiry_day("NIFTY", date(2024, 1, 15)) is False


class TestIsMarketOpenAt:
    def test_during_session(self):
        dt = datetime(2024, 1, 15, 10, 30, tzinfo=IST)  # Monday 10:30 IST
        assert is_market_open_at(dt) is True

    def test_before_open(self):
        dt = datetime(2024, 1, 15, 9, 0, tzinfo=IST)
        assert is_market_open_at(dt) is False

    def test_at_open(self):
        dt = datetime(2024, 1, 15, 9, 15, tzinfo=IST)
        assert is_market_open_at(dt) is True

    def test_at_close(self):
        dt = datetime(2024, 1, 15, 15, 30, tzinfo=IST)
        assert is_market_open_at(dt) is False  # close time is exclusive

    def test_after_close(self):
        dt = datetime(2024, 1, 15, 16, 0, tzinfo=IST)
        assert is_market_open_at(dt) is False

    def test_on_holiday(self):
        dt = datetime(2024, 1, 26, 10, 30, tzinfo=IST)  # Republic Day
        assert is_market_open_at(dt) is False

    def test_on_weekend(self):
        dt = datetime(2024, 1, 20, 10, 30, tzinfo=IST)  # Saturday
        assert is_market_open_at(dt) is False

    def test_utc_input_correctly_converted(self):
        from zoneinfo import ZoneInfo
        utc = ZoneInfo("UTC")
        # 09:15 IST = 03:45 UTC
        dt_utc = datetime(2024, 1, 15, 3, 45, tzinfo=utc)
        assert is_market_open_at(dt_utc) is True
