"""NSE trading calendar — T03.

Provides:
  - is_trading_day(d)
  - session_open/close(d)  → IST-aware datetime
  - next/prev_trading_day(d)
  - nifty_monthly_expiry / banknifty_monthly_expiry
  - is_expiry_day(symbol, d)

Holiday data is loaded from a bundled CSV (src/tradingbot/data/nse_holidays.csv).
The path is resolved relative to this module's location so it works regardless
of the working directory.

Session times (IST):
  - Market open:  09:15
  - Market close: 15:30
  - Pre-open:     09:00–09:08 (ignored by the bot — strategies start at 09:15)
  - S1 cutoff:    15:12 (enforced by risk watchdog, not here)

Muhurat trading: treated as a non-trading day for the bot (Section T03 edge
cases). Muhurat candles are real but strategies are not designed for the short
session. The holiday list includes Diwali Laxmi Pujan as a full holiday.

DST: IST does not observe DST, but servers may run in UTC. All datetimes
returned here are IST-aware (ZoneInfo("Asia/Kolkata")).
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import FrozenSet
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_SESSION_OPEN_H, _SESSION_OPEN_M = 9, 15
_SESSION_CLOSE_H, _SESSION_CLOSE_M = 15, 30

_HOLIDAYS_FILE = Path(__file__).parent.parent / "data" / "nse_holidays.csv"


# ---------------------------------------------------------------------------
# Holiday loading
# ---------------------------------------------------------------------------


def _load_holidays(path: Path = _HOLIDAYS_FILE) -> FrozenSet[date]:
    if not path.exists():
        raise FileNotFoundError(
            f"NSE holidays file not found: {path}. "
            "Ensure src/tradingbot/data/nse_holidays.csv is present."
        )
    holidays: set[date] = set()
    with open(path, newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            raw = row.get("date", "").strip()
            if raw:
                holidays.add(date.fromisoformat(raw))
    return frozenset(holidays)


@lru_cache(maxsize=1)
def _holidays() -> FrozenSet[date]:
    return _load_holidays()


# ---------------------------------------------------------------------------
# Public calendar API
# ---------------------------------------------------------------------------


def is_trading_day(d: date, *, holidays: FrozenSet[date] | None = None) -> bool:
    """Return True if `d` is an NSE trading day (Mon–Fri, not a holiday)."""
    if d.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    h = holidays if holidays is not None else _holidays()
    return d not in h


def session_open(d: date) -> datetime:
    """Return the IST datetime of NSE session open (09:15) on date `d`.

    Does not check if `d` is a trading day — callers should verify first.
    """
    return datetime(d.year, d.month, d.day, _SESSION_OPEN_H, _SESSION_OPEN_M, tzinfo=IST)


def session_close(d: date) -> datetime:
    """Return the IST datetime of NSE session close (15:30) on date `d`."""
    return datetime(d.year, d.month, d.day, _SESSION_CLOSE_H, _SESSION_CLOSE_M, tzinfo=IST)


def next_trading_day(d: date, *, holidays: FrozenSet[date] | None = None) -> date:
    """Return the first trading day strictly after `d`."""
    candidate = d + timedelta(days=1)
    while not is_trading_day(candidate, holidays=holidays):
        candidate += timedelta(days=1)
    return candidate


def prev_trading_day(d: date, *, holidays: FrozenSet[date] | None = None) -> date:
    """Return the last trading day strictly before `d`."""
    candidate = d - timedelta(days=1)
    while not is_trading_day(candidate, holidays=holidays):
        candidate -= timedelta(days=1)
    return candidate


def trading_days_between(start: date, end: date) -> list[date]:
    """Return sorted list of trading days in [start, end] inclusive."""
    days: list[date] = []
    current = start
    while current <= end:
        if is_trading_day(current):
            days.append(current)
        current += timedelta(days=1)
    return days


def n_trading_days_before(d: date, n: int) -> date:
    """Return the trading day that is exactly `n` trading days before `d`."""
    result = d
    for _ in range(n):
        result = prev_trading_day(result)
    return result


def n_trading_days_after(d: date, n: int) -> date:
    """Return the trading day that is exactly `n` trading days after `d`."""
    result = d
    for _ in range(n):
        result = next_trading_day(result)
    return result


# ---------------------------------------------------------------------------
# Expiry calendar
# ---------------------------------------------------------------------------
# NSE index futures/options expire on the last Thursday of each month.
# If Thursday is a holiday, expiry moves to the preceding Wednesday
# (and recursively back until a trading day is found).
# BANKNIFTY weekly expiry: every Wednesday (moved to Tuesday if Wednesday is holiday).
# NIFTY weekly expiry: every Thursday (coincides with monthly for the expiry week).
# NOTE: NSE has changed expiry days before; always read from instrument master in
# production. This module provides a fallback computation only.
# NOTE: specified in plan section 1.1 — "read expiry dates from the instrument master"


def _last_thursday(year: int, month: int) -> date:
    """Return the last Thursday of the given month."""
    # Find last day of month
    if month == 12:
        last_day = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last_day = date(year, month + 1, 1) - timedelta(days=1)

    # Walk back to Thursday (weekday 3)
    offset = (last_day.weekday() - 3) % 7
    return last_day - timedelta(days=offset)


def nifty_monthly_expiry(year: int, month: int) -> date:
    """Return NIFTY monthly futures expiry (last Thursday, holidays bump backward)."""
    d = _last_thursday(year, month)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def banknifty_monthly_expiry(year: int, month: int) -> date:
    """Return BANKNIFTY monthly futures expiry (last Thursday, holidays bump backward).

    BANKNIFTY monthly expiry is also last Thursday, same as NIFTY.
    Weekly expiry was Wednesday but NSE changed it — use instrument master for
    accurate weekly expiry dates.
    """
    return nifty_monthly_expiry(year, month)


def is_expiry_day(symbol_root: str, d: date) -> bool:
    """Return True if `d` is a monthly expiry day for the given index root.

    symbol_root: "NIFTY" or "BANKNIFTY".
    This is a coarse check using the computed calendar.
    Production code should cross-reference the instrument master.
    """
    expiry = nifty_monthly_expiry(d.year, d.month)
    return d == expiry


# ---------------------------------------------------------------------------
# Session helpers
# ---------------------------------------------------------------------------


def is_market_open_at(dt: datetime) -> bool:
    """Return True if the given IST datetime falls within NSE session hours."""
    d = dt.astimezone(IST).date()
    if not is_trading_day(d):
        return False
    t = dt.astimezone(IST).time()
    open_t = datetime(d.year, d.month, d.day, _SESSION_OPEN_H, _SESSION_OPEN_M, tzinfo=IST).time()
    close_t = datetime(d.year, d.month, d.day, _SESSION_CLOSE_H, _SESSION_CLOSE_M, tzinfo=IST).time()
    return open_t <= t < close_t
