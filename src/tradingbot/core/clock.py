"""Clock abstraction — T03.

The Clock interface decouples "what time is it now?" from all strategy,
indicator, and regime code. This enforces Section 2.2 and 2.4 of the plan:
strategies never call datetime.now() or time.sleep().

Implementations:
  LiveClock  — wraps real IST wall time; used in paper/live modes.
  SimClock   — replays a fixed timestamp; used in backtest; advanced by engine.

Usage in strategies:
    def on_candle(self, ctx, candle):
        now = ctx.clock.now()   # always IST-aware; never datetime.now()
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from tradingbot.core.calendar import is_market_open_at

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# Protocol (structural interface)
# ---------------------------------------------------------------------------


@runtime_checkable
class Clock(Protocol):
    """Minimal clock interface consumed by strategies and the backtest engine."""

    def now(self) -> datetime:
        """Return the current IST-aware datetime."""
        ...

    def is_market_open(self) -> bool:
        """Return True if the current time is within NSE session hours."""
        ...


# ---------------------------------------------------------------------------
# LiveClock — production use
# ---------------------------------------------------------------------------


class LiveClock:
    """Returns real wall time in IST.

    Used by live/runner.py and paper/paper_broker.py.
    # NOTE: specified in plan section 2.2 — this is the only place datetime.now() is called
    """

    def now(self) -> datetime:
        return datetime.now(tz=IST)

    def is_market_open(self) -> bool:
        return is_market_open_at(self.now())


# ---------------------------------------------------------------------------
# SimClock — backtest use
# ---------------------------------------------------------------------------


class SimClock:
    """Deterministic clock for backtests and unit tests.

    The backtest engine advances the clock with `advance()` or `set_time()`
    before each bar. Strategies must never advance the clock themselves.

    # NOTE: specified in plan section 2.4 — byte-identical strategy code across modes
    """

    def __init__(self, current_time: datetime) -> None:
        if current_time.tzinfo is None:
            raise ValueError("SimClock requires a timezone-aware datetime (IST recommended).")
        self._current = current_time.astimezone(IST)

    def now(self) -> datetime:
        return self._current

    def is_market_open(self) -> bool:
        return is_market_open_at(self._current)

    def advance(self, delta: timedelta) -> None:
        """Move the clock forward by `delta`. Used by the backtest engine."""
        self._current = self._current + delta

    def set_time(self, dt: datetime) -> None:
        """Set an absolute time. Used by the backtest engine at each bar."""
        if dt.tzinfo is None:
            raise ValueError("SimClock.set_time requires a timezone-aware datetime.")
        self._current = dt.astimezone(IST)

    def __repr__(self) -> str:
        return f"SimClock({self._current.isoformat()})"
