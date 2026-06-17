"""S1 — "ORB-15": Opening Range Breakout on index futures — T10 (Section 1.1).

Registers as `"ORB_15"` (matching `config/strategies.yaml`). Pure
(Section 2.2): no network, no `datetime.now()`, no env vars — all timing
comes from `candle.ts` / `ctx.clock`.

Per-instrument, per-day flow:
    1. The first `or_candle_count` candles of the session (09:15-09:30) build
       the Opening Range (`or_high`, `or_low`, `or_range` = R) and `V_OR`
       (mean volume of those candles). If the very first candle of the day is
       not the 09:15 bar (data gap), the instrument is OFF for the day
       (Section 1.1 edge case).
    2. Once the OR is built, the Section 1.1 pre-conditions are evaluated
       once (`_preconditions_pass`); if any fails the instrument is OFF for
       the rest of the day.
    3. From the next candle through the 13:00 entry cutoff (candle *close*
       time, not signal time), each candle close is checked against the
       breakout + volume rules. At most one long and one short ENTRY signal
       per instrument per day (`entries_done`); a stop-out cannot produce a
       second same-direction entry because that direction is already marked
       done.
    4. Independently of the cutoff, every candle also checks this strategy's
       currently-open position (`ctx.positions`) for the +1R breakeven rule
       and emits a MODIFY signal moving the stop to entry.

The 13:00 entry cutoff, the 15:12 time-exit, and the SL/TP order mechanics
(SL stop-limit trigger/limit split) are risk-watchdog / order-manager
concerns (T13/T17/T20) — this module only emits `Signal`s.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import date, time, timedelta
from decimal import Decimal
from typing import ClassVar, Optional

import pandas as pd
from pydantic import BaseModel, ConfigDict

from tradingbot.core.calendar import session_open
from tradingbot.core.enums import Side, SignalKind
from tradingbot.core.models import Instrument, Signal, round_to_tick
from tradingbot.indicators import ta
from tradingbot.strategies.base import Strategy, StrategyContext
from tradingbot.strategies.registry import register

__all__ = ["OrbBreakoutParams", "OrbBreakoutStrategy"]


class OrbBreakoutParams(BaseModel):
    """`ORB_15.params` block in `config/strategies.yaml` (Section 1.1)."""

    model_config = ConfigDict(frozen=True)

    or_candle_count: int = 3
    or_pct_min: float = 0.0015
    or_pct_max: float = 0.0060
    volume_multiplier: float = 1.5
    entry_cutoff_hour: int = 13
    entry_cutoff_minute: int = 0
    take_profit_r: float = 2.0
    breakeven_r: float = 1.0
    entry_limit_offset_pct: float = 0.0005
    sl_limit_offset_pct: float = 0.0010
    atr_period: int = 14


@dataclass(frozen=True)
class _DayState:
    """Per-instrument, per-day bookkeeping. Replaced (never mutated in place)."""

    date: Optional[date] = None
    or_buffer: tuple = ()
    or_high: Optional[Decimal] = None
    or_low: Optional[Decimal] = None
    or_range: Optional[Decimal] = None
    v_or: Optional[Decimal] = None
    atr_value: Optional[Decimal] = None
    on: bool = False
    gap: bool = False
    entries_done: frozenset = frozenset()


@register("ORB_15")
class OrbBreakoutStrategy(Strategy):
    """Opening Range Breakout on NIFTY/BANKNIFTY current-month futures."""

    name: ClassVar[str] = "ORB_15"
    params_model: ClassVar[type[BaseModel]] = OrbBreakoutParams

    def __init__(self, params: BaseModel, instruments) -> None:
        super().__init__(params, instruments)
        self._day_state: dict[str, _DayState] = {}

    # -- lifecycle hooks ----------------------------------------------------

    def on_session_start(self, ctx: StrategyContext) -> list[Signal]:
        today = ctx.clock.now().date()
        for symbol in self.instruments:
            self._day_state[symbol] = _DayState(date=today)
        return []

    def on_candle(self, ctx: StrategyContext, candle) -> list[Signal]:
        symbol = candle.symbol
        if symbol not in self.instruments:
            return []

        state = self._day_state.get(symbol) or _DayState(date=candle.ts.date())

        if state.gap:
            return []

        if len(state.or_buffer) < self.params.or_candle_count:
            return self._build_opening_range(ctx, symbol, state, candle)

        if not state.on:
            return []

        signals = self._evaluate_entries(ctx, symbol, state, candle)
        signals += self._evaluate_breakeven(ctx, symbol, state, candle)

        entered_sides = {s.side for s in signals if s.kind == SignalKind.ENTRY}
        if entered_sides:
            self._day_state[symbol] = dataclasses.replace(
                state, entries_done=state.entries_done | entered_sides
            )
        return signals

    # -- opening range --------------------------------------------------

    def _build_opening_range(self, ctx: StrategyContext, symbol: str, state: _DayState, candle) -> list[Signal]:
        """Accumulate the OR candles; finalize OR + pre-conditions on the last one.

        Edge case (Section 1.1): if the first candle of the day is not the
        09:15 session-open bar (data gap), the instrument is OFF for the
        whole day.
        """
        if not state.or_buffer and candle.ts != session_open(candle.ts.date()):
            self._day_state[symbol] = dataclasses.replace(state, gap=True)
            return []

        state = dataclasses.replace(state, or_buffer=state.or_buffer + (candle,))
        if len(state.or_buffer) == self.params.or_candle_count:
            state = self._finalize_opening_range(ctx, symbol, state)
        self._day_state[symbol] = state
        return []

    def _finalize_opening_range(self, ctx: StrategyContext, symbol: str, state: _DayState) -> _DayState:
        or_high = max(c.high for c in state.or_buffer)
        or_low = min(c.low for c in state.or_buffer)
        or_range = or_high - or_low
        v_or = Decimal(sum(c.volume for c in state.or_buffer)) / Decimal(len(state.or_buffer))
        atr_value = self._latest_atr(ctx, symbol)

        on = self._preconditions_pass(ctx, symbol, or_range, self._previous_close(ctx, symbol, state.date))

        return dataclasses.replace(
            state,
            or_high=or_high,
            or_low=or_low,
            or_range=or_range,
            v_or=v_or,
            atr_value=atr_value,
            on=on,
        )

    def _previous_close(self, ctx: StrategyContext, symbol: str, today: Optional[date]) -> Optional[Decimal]:
        """`P_prev` (Section 1.1): the last close strictly before `today`."""
        df = ctx.candles.get(symbol)
        if df is None or df.empty or today is None:
            return None
        prior = df.loc[df.index.date < today]
        if prior.empty:
            return None
        return Decimal(str(prior["close"].iloc[-1]))

    def _latest_atr(self, ctx: StrategyContext, symbol: str) -> Optional[Decimal]:
        """ATR(14) on 5-min candles including prior session's history (Section 1.1).

        # NOTE: specified in plan section 1.1 — ATR(14) is listed as an S1
        # indicator but is not referenced by any pre-condition/entry/exit
        # rule. Computed here and surfaced in entry Signal.reason for
        # trades.csv diagnostics (Section 4.4); not used for gating or
        # sizing — do not change without review.
        """
        df = ctx.candles.get(symbol)
        if df is None or df.empty:
            return None
        atr_series = ta.atr(df, self.params.atr_period)
        last = atr_series.iloc[-1] if not atr_series.empty else float("nan")
        return None if pd.isna(last) else Decimal(str(last))

    def _preconditions_pass(
        self, ctx: StrategyContext, symbol: str, or_range: Decimal, p_prev: Optional[Decimal]
    ) -> bool:
        """Section 1.1 pre-conditions, evaluated once the OR is known (09:30:05 IST)."""
        # PLAN GAP: no prior-session close available (e.g. first day of a
        # backtest) -> pre-condition 1 cannot be evaluated; fail safe (OFF).
        if p_prev is None or p_prev <= 0:
            return False

        or_pct = or_range / p_prev
        or_pct_min = Decimal(str(self.params.or_pct_min))
        or_pct_max = Decimal(str(self.params.or_pct_max))
        if not (or_pct_min <= or_pct <= or_pct_max):
            return False

        if not (Decimal("12") <= ctx.regime.vix_close <= Decimal("28")):
            return False

        # PLAN GAP: Section 1.1 pre-condition 3 is "today is not the weekly
        # index-options expiry day for that index, read from the instrument
        # master". Strategies cannot read the instrument master directly
        # (Section 2.2); `RegimeState.expiry_instruments` is the only expiry
        # signal available via ctx, so membership there gates this
        # instrument off. Review the date semantics once T17/T21 wire
        # `expiry_instruments` from the live instrument master.
        if symbol in ctx.regime.expiry_instruments:
            return False

        if ctx.regime.is_event_blackout:
            return False

        return True

    # -- entries ----------------------------------------------------------

    def _evaluate_entries(self, ctx: StrategyContext, symbol: str, state: _DayState, candle) -> list[Signal]:
        """Section 1.1 entry rules, candle-close basis, 09:30-13:00 (close time)."""
        cutoff = time(self.params.entry_cutoff_hour, self.params.entry_cutoff_minute)
        if (candle.ts + timedelta(minutes=5)).time() > cutoff:
            return []

        instrument = ctx.instrument_map.get(symbol)
        if instrument is None:
            # PLAN GAP: no resolved Instrument for this symbol -> cannot
            # build a valid Signal; skip rather than raise (caller wiring
            # issue, not a strategy-logic failure).
            return []

        vol_threshold = Decimal(str(self.params.volume_multiplier)) * state.v_or
        candle_volume = Decimal(candle.volume)
        signals: list[Signal] = []

        if (
            Side.BUY not in state.entries_done
            and candle.close > state.or_high
            and candle_volume >= vol_threshold
        ):
            signals.append(self._entry_signal(instrument, candle, Side.BUY, state, vol_threshold))

        if (
            Side.SELL not in state.entries_done
            and candle.close < state.or_low
            and candle_volume >= vol_threshold
        ):
            signals.append(self._entry_signal(instrument, candle, Side.SELL, state, vol_threshold))

        return signals

    def _entry_signal(
        self, instrument: Instrument, candle, side: Side, state: _DayState, vol_threshold: Decimal
    ) -> Signal:
        offset = Decimal(str(self.params.entry_limit_offset_pct))
        take_profit_r = Decimal(str(self.params.take_profit_r))

        if side == Side.BUY:
            ref_price = candle.close * (Decimal("1") + offset)
            stop_price = state.or_low
            target_price = candle.close + take_profit_r * state.or_range
        else:
            ref_price = candle.close * (Decimal("1") - offset)
            stop_price = state.or_high
            target_price = candle.close - take_profit_r * state.or_range

        reason = (
            f"ORB {side.value} breakout: close={candle.close} "
            f"OR=[{state.or_low},{state.or_high}] R={state.or_range} "
            f"vol={candle.volume}>={vol_threshold} V_OR={state.v_or}"
        )
        if state.atr_value is not None:
            reason += f" ATR{self.params.atr_period}={state.atr_value}"

        return Signal(
            strategy_name=self.name,
            instrument=instrument,
            side=side,
            kind=SignalKind.ENTRY,
            ref_price=round_to_tick(ref_price, instrument.tick_size),
            stop_price=round_to_tick(stop_price, instrument.tick_size),
            target_price=round_to_tick(target_price, instrument.tick_size),
            reason=reason,
            ts=candle.ts + timedelta(minutes=5, seconds=5),
        )

    # -- breakeven ----------------------------------------------------------

    def _evaluate_breakeven(self, ctx: StrategyContext, symbol: str, state: _DayState, candle) -> list[Signal]:
        """+1R breakeven rule (Section 1.1): move SL trigger to entry price."""
        position = next((p for p in ctx.positions if p.instrument.symbol == symbol), None)
        if position is None:
            return []
        if position.current_stop_price == position.avg_entry_price:
            return []  # already at breakeven (or stop already through entry)
        if state.or_range is None or state.or_range == 0:
            return []

        threshold = Decimal(str(self.params.breakeven_r)) * state.or_range

        if position.side == Side.BUY:
            if candle.close < position.avg_entry_price + threshold:
                return []
        else:
            if candle.close > position.avg_entry_price - threshold:
                return []

        return [
            Signal(
                strategy_name=self.name,
                instrument=position.instrument,
                side=position.side,
                kind=SignalKind.MODIFY,
                ref_price=candle.close,
                stop_price=round_to_tick(position.avg_entry_price, position.instrument.tick_size),
                target_price=position.target_price,
                reason=(
                    f"ORB breakeven: +{self.params.breakeven_r}R reached, "
                    f"move SL to entry {position.avg_entry_price}"
                ),
                ts=candle.ts + timedelta(minutes=5),
            )
        ]
