"""Strategy base class & context — T09 (Section 2.3).

`Strategy` is the ABC every strategy module (S1/S2/S3, T10-T12) subclasses.
`StrategyContext` ("ctx") is the read-only bundle of data + clock passed into
every lifecycle hook. Both are pure (Section 2.2): no network, no
`datetime.now()`, no env vars. The backtest engine (T17) and live runner
(T21) construct `StrategyContext` once per call; strategies never build one
themselves and never mutate it.

# NOTE: specified in plan section 2.2/2.4 — strategies receive data as plain
# models/dataframes + Clock and never import tradingbot.data, .execution,
# .risk, or .alerts. The import-linter contract (T23) enforces this for CI.
"""
from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Sequence

import pandas as pd
from pydantic import BaseModel

from tradingbot.core.clock import Clock
from tradingbot.core.config import EventsConfig
from tradingbot.core.models import Candle, Fill, Instrument, Position, RegimeState, Signal

__all__ = ["Strategy", "StrategyContext"]


@dataclass(frozen=True)
class StrategyContext:
    """Read-only per-call context handed to every `Strategy` lifecycle hook.

    Attributes:
        clock: `Clock` abstraction (Section 2.2) — `ctx.clock.now()`, never
            `datetime.now()`.
        regime: today's `RegimeState` (T08), computed once after 18:30 IST
            and consumed for the whole next session.
        positions: read-only snapshot of this strategy's currently open
            `Position`s (Section 2.5 — strategies cannot place orders, only
            observe positions and emit Signals).
        candles: historical OHLCV DataFrames (T05's `historical_store`
            format — float64 OHLC + int64 volume, IST `DatetimeIndex` named
            "ts"), keyed by instrument symbol, up to and including the most
            recently closed bar. Used for indicator warm-up; the *current*
            bar is passed separately to `on_candle`.
        params: this strategy's own validated parameter block
            (`Strategy.params_model`), scoped via
            `core/config.get_strategy_params` — never `risk.yaml`.
        instrument_map: resolved `Instrument` (tick size, lot size, kite
            token, expiry, ...) for each of this strategy's symbols, keyed
            the same way as `candles`. Strategies need a full `Instrument`
            to populate `Signal.instrument` but must never import
            `data.instrument_master` themselves (Section 2.2), so the
            caller (backtest engine / live runner) resolves the
            current-month-future (or equity) instrument per symbol and
            passes it in here.
            # PLAN GAP: T09 did not include this field; added in T10 because
            # `Signal.instrument: Instrument` requires fields (kite_token,
            # tick_size, lot_size, ...) only the instrument master can supply
            # — review once T17/T21 (the real callers) land.
        universe: symbols currently eligible for *new* S2 entries this week
            (Section 1.2 — recomputed weekly, Monday before open, by
            `universe.universe_builder.build_universe`). Symbols with open
            positions remain in `candles`/`positions`/`instrument_map` even
            if absent from `universe` (the "stock leaves NIFTY 100 while
            held" edge case: exits are still managed normally, just no new
            entries).
            # PLAN GAP: added in T11 for the same reason as `instrument_map`
            # — strategies cannot compute the universe themselves (it needs
            # `data.nse_public`/`data.earnings_calendar`); the caller
            # (T17/T21) runs `build_universe` weekly and passes the result
            # in. Defaults to empty so T01-T10 tests are unaffected.
        next_month_instrument_map: resolved next-month-future `Instrument`
            per symbol, keyed the same way as `instrument_map`. Needed for
            S3's rollover (Section 1.3): closing the current-month contract
            and opening the same direction/quantity in the next-month
            contract requires a second `Instrument` for the same underlying.
            # PLAN GAP: added in T11 alongside `events` for T12 (S3
            # EMA-Trend) — same rationale as `instrument_map`. Defaults to
            # `{}`; if a symbol is absent, rollover is skipped for it (no
            # signals emitted) rather than failing.
        events: parsed `events.yaml` (`core.config.EventsConfig` — RBI
            policy / Union Budget / election-result dates). S3's event guard
            (Section 1.3: "no new entries in the 2 trading days before Union
            Budget or general-election results") needs these dates plus
            `core.calendar.n_trading_days_before` (both importable by
            `strategies.*` — Section 2.2 only restricts `data`/`execution`/
            `alerts`).
            # PLAN GAP: added in T11 alongside `next_month_instrument_map`
            # for T12. Defaults to an empty `EventsConfig` so existing tests
            # are unaffected; the caller (T17/T21) passes the real parsed
            # `events.yaml`.
    """

    clock: Clock
    regime: RegimeState
    positions: tuple[Position, ...]
    candles: Mapping[str, pd.DataFrame]
    params: BaseModel
    instrument_map: Mapping[str, Instrument] = field(default_factory=dict)
    universe: frozenset[str] = field(default_factory=frozenset)
    next_month_instrument_map: Mapping[str, Instrument] = field(default_factory=dict)
    events: EventsConfig = field(
        default_factory=lambda: EventsConfig(
            rbi_policy_dates=[], union_budget_dates=[], election_result_dates=[]
        )
    )


class Strategy(ABC):
    """Base class for all trading strategies (Section 2.3).

    Subclasses must:
        - set `name: ClassVar[str]` (also passed to `@registry.register`;
          the decorator assigns it, so a literal here is informational only)
        - set `params_model: ClassVar[type[BaseModel]]` — the pydantic model
          used to validate this strategy's `params` block from
          `strategies.yaml`
        - override whichever lifecycle hooks they need. Unused hooks default
          to returning `[]` (a strategy that, say, only acts on daily EOD
          bars need not implement `on_candle`).

    # NOTE: section 2.1's directory-tree comment also lists a `wants()`
    # hook, but section 2.3 (the authoritative description of this class)
    # enumerates exactly on_session_start/on_candle/on_eod/on_fill — implemented
    # per section 2.3.
    """

    name: ClassVar[str] = ""
    params_model: ClassVar[type[BaseModel]] = BaseModel

    def __init__(self, params: BaseModel, instruments: Sequence[str]) -> None:
        self.params = params
        self.instruments: tuple[str, ...] = tuple(instruments)

    def on_session_start(self, ctx: StrategyContext) -> list[Signal]:
        """Called once at the start of each trading session."""
        return []

    def on_candle(self, ctx: StrategyContext, candle: Candle) -> list[Signal]:
        """Called on every closed candle for each of this strategy's instruments."""
        return []

    def on_eod(self, ctx: StrategyContext) -> list[Signal]:
        """Called once at end-of-day, after the final candle of the session."""
        return []

    def on_fill(self, ctx: StrategyContext, fill: Fill) -> list[Signal]:
        """Called whenever one of this strategy's orders is filled."""
        return []
