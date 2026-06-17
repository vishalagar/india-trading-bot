"""S2 weekly universe construction — T11 (Section 1.2).

Recomputed every Monday before open. Pure given pre-loaded data (mirrors
`regime/regime_engine.py`'s shape: a `regime/*`-style module that imports
*pure helper functions* from `data.*` I/O modules — Section 2.2's
"`strategies.*` never imports `data.*`" rule does not apply here, since this
module lives outside `strategies/`; T11's strategy itself receives only the
resulting symbol set via `StrategyContext.universe`, see `strategies/base.py`).

`build_universe()` applies, in order, Section 1.2's filters over a candidate
list (normally the current NIFTY 100 constituents):
    - F&O ban list exclusion.
    - Liquidity: close price > `min_price_inr`; 20-day median traded value
      (close x volume) >= `min_median_daily_value_crore` crore.
    - Earnings window exclusion (`data.earnings_calendar.is_within_earnings_window`).
    - Circuit-hit / upcoming-ex-date exclusion and the 60-day post-circuit
      re-entry ban (`circuit_ban_days`) — see PLAN GAP below.

# PLAN GAP: Section 1.2 also excludes stocks that (a) hit an upper/lower
# circuit in the last `circuit_lookback_sessions` sessions, or (b) have a
# split/bonus ex-date within `ex_date_buffer_days`. No T01-T10 data module
# computes either of these (T06 built vix/nse_public/earnings_calendar only;
# there is no circuit-hit detector or corporate-actions calendar yet). Both
# are accepted here as caller-precomputed symbol sets so this function can
# still be implemented and tested now; wire a real source once that data
# module exists. Likewise `banned_until` (the 60-day post-circuit-exit ban)
# is persisted state that belongs in T16's journal — accepted as a
# caller-supplied mapping until then.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Mapping, Optional, Sequence

import pandas as pd

from tradingbot.core.config import UniverseConfig
from tradingbot.data.earnings_calendar import is_within_earnings_window

__all__ = ["build_universe"]

_CRORE = Decimal("10000000")  # 1 crore = 1e7 (Section 1.2 liquidity filter)


def build_universe(
    as_of: date,
    candidates: Sequence[str],
    candles: Mapping[str, pd.DataFrame],
    config: UniverseConfig,
    *,
    ban_list: frozenset[str] = frozenset(),
    earnings_calendar: Optional[pd.DataFrame] = None,
    circuit_hit_symbols: frozenset[str] = frozenset(),
    upcoming_ex_date_symbols: frozenset[str] = frozenset(),
    banned_until: Optional[Mapping[str, date]] = None,
) -> frozenset[str]:
    """Return the symbols in `candidates` eligible for new S2 entries on `as_of`.

    `candles` is T05's `historical_store` shape (float64 OHLC + int64 volume,
    IST `DatetimeIndex` named "ts"), keyed by symbol, containing at least the
    trailing 20 sessions up to and including `as_of`.
    """
    banned_until = banned_until or {}
    min_price = Decimal(str(config.liquidity.min_price_inr))
    min_value = Decimal(str(config.liquidity.min_median_daily_value_crore)) * _CRORE

    eligible: set[str] = set()
    for symbol in candidates:
        if symbol in ban_list:
            continue
        if symbol in circuit_hit_symbols or symbol in upcoming_ex_date_symbols:
            continue
        ban_expiry = banned_until.get(symbol)
        if ban_expiry is not None and as_of < ban_expiry:
            continue

        df = candles.get(symbol)
        if df is None or df.empty:
            continue
        history = df.loc[df.index.date <= as_of]
        if history.empty:
            continue

        last_close = Decimal(str(history["close"].iloc[-1]))
        if last_close <= min_price:
            continue

        traded_value = (history["close"] * history["volume"]).tail(20)
        if len(traded_value) < 20:
            continue
        if Decimal(str(traded_value.median())) < min_value:
            continue

        if earnings_calendar is not None and is_within_earnings_window(
            symbol, as_of, earnings_calendar, config.filters.earnings_buffer_sessions
        ):
            continue

        eligible.add(symbol)

    return frozenset(eligible)
