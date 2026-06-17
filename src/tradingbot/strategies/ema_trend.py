"""S3 — "EMA-Trend": positional trend following on NIFTY/BANKNIFTY current-month
futures — T12 (Section 1.3).

Registers as `"EMA_TREND"` (matching `config/strategies.yaml`, where
`instruments: [NIFTY, BANKNIFTY]`). Pure (Section 2.2): no network, no
`datetime.now()`, no env vars.

Daily-candle strategy: all logic runs in `on_eod`, against
`ctx.candles[symbol]` DataFrames whose last row is day T's close (per
`StrategyContext.candles`'s "up to and including the most recently closed
bar" contract).

Per `on_eod` call, for each of `self.instruments`:
    - If this strategy holds an open position for the symbol:
        1. **Rollover** (Section 1.3): if `symbol in ctx.regime.expiry_instruments`
           (T10's expiry-day proxy — see PLAN GAP below) and
           `ctx.next_month_instrument_map[symbol]` is available, emit an
           EXIT for the current-month contract and an ENTRY for the
           next-month contract (same side/qty, carrying the current stop).
        2. Else **signal exit**: an opposite EMA(fast)/EMA(slow) cross today
           → EXIT.
        3. Else **trailing stop**: Supertrend(period, multiplier) tightened
           against the initial/current stop (never loosens) → MODIFY.
    - Else, **entry**: EMA(fast) crossed EMA(slow) within the last
      `cross_lookback_sessions` sessions, ADX(adx_period) >=
      `adx_min_threshold`, and Close on the EMA(fast) side of the cross,
      subject to the pre-event entry guard. The ATR-based initial stop
      (Section 1.3: "entry mp/- 2 x ATR(14 at entry)") is carried as the
      ENTRY signal's `stop_price` (Section 2.4, `Position.initial_stop_price`),
      same convention as T10/T11.

The 09:20 next-session execution timing, daily SL re-placement, and the
14:30 rollover timing are order-manager concerns (T17/T20) — this module
only emits `Signal`s, once per `on_eod` call.
"""
from __future__ import annotations

from decimal import Decimal
from typing import ClassVar, Optional

import pandas as pd
from pydantic import BaseModel, ConfigDict

from tradingbot.core.calendar import n_trading_days_before
from tradingbot.core.enums import Side, SignalKind
from tradingbot.core.models import Instrument, Position, Signal, round_to_tick
from tradingbot.indicators import ta
from tradingbot.strategies.base import Strategy, StrategyContext
from tradingbot.strategies.registry import register

__all__ = ["EmaTrendParams", "EmaTrendStrategy"]


class EmaTrendParams(BaseModel):
    """`EMA_TREND.params` block in `config/strategies.yaml` (Section 1.3)."""

    model_config = ConfigDict(frozen=True)

    ema_fast: int = 20
    ema_slow: int = 50
    adx_period: int = 14
    adx_min_threshold: float = 22
    atr_period: int = 14
    atr_stop_multiplier: float = 2.0
    supertrend_period: int = 10
    supertrend_multiplier: float = 3.0
    cross_lookback_sessions: int = 3
    rollover_hour: int = 14
    rollover_minute: int = 30
    entry_limit_offset_pct: float = 0.0005
    sl_limit_offset_pct: float = 0.0010
    # Section 1.3's event guard: "2 trading days before Union Budget or
    # general-election results" — not in strategies.yaml, defaulted here.
    pre_event_buffer_sessions: int = 2


@register("EMA_TREND")
class EmaTrendStrategy(Strategy):
    """EMA20/EMA50 cross + ADX trend filter, long/short, index futures."""

    name: ClassVar[str] = "EMA_TREND"
    params_model: ClassVar[type[BaseModel]] = EmaTrendParams

    # -- lifecycle hooks -----------------------------------------------------

    def on_eod(self, ctx: StrategyContext) -> list[Signal]:
        signals: list[Signal] = []

        for symbol in self.instruments:
            df = ctx.candles.get(symbol)
            instrument = ctx.instrument_map.get(symbol)
            if df is None or df.empty or instrument is None:
                continue

            position = self._find_position(ctx, symbol)

            if position is not None:
                rollover = self._evaluate_rollover(ctx, symbol, df, position)
                if rollover:
                    signals.extend(rollover)
                    continue

                exit_signal = self._evaluate_signal_exit(ctx, df, position)
                if exit_signal is not None:
                    signals.append(exit_signal)
                    continue

                trailing = self._evaluate_trailing_stop(ctx, df, position)
                if trailing is not None:
                    signals.append(trailing)
            else:
                entry = self._evaluate_entry(ctx, symbol, instrument, df)
                if entry is not None:
                    signals.append(entry)

        return signals

    def _find_position(self, ctx: StrategyContext, symbol: str) -> Optional[Position]:
        for position in ctx.positions:
            if position.instrument.symbol == symbol and position.strategy_name == self.name:
                return position
        return None

    # -- rollover ---------------------------------------------------------------

    def _evaluate_rollover(
        self, ctx: StrategyContext, symbol: str, df: pd.DataFrame, position: Position
    ) -> list[Signal]:
        # PLAN GAP: Section 1.3 says "at 14:30 IST on (expiry day - 1 trading
        # day)" -- an intraday timing this daily on_eod module cannot
        # observe directly. Reuses T10's expiry-day proxy
        # (`symbol in ctx.regime.expiry_instruments`, "FUTURES underlyings
        # expiring on `as_of`, consumed next session" per T08) as the
        # rollover trigger; review the exact date semantics once T17/T21
        # wire this from the live instrument master/expiry calendar.
        if symbol not in ctx.regime.expiry_instruments:
            return []

        next_instrument = ctx.next_month_instrument_map.get(symbol)
        if next_instrument is None:
            return []

        last_close = Decimal(str(df["close"].iloc[-1]))

        exit_signal = Signal(
            strategy_name=self.name,
            instrument=position.instrument,
            side=position.side,
            kind=SignalKind.EXIT,
            ref_price=last_close,
            reason=f"EMA trend rollover: {symbol} current-month contract expiring",
            ts=ctx.clock.now(),
        )
        # NOTE: Section 1.3 says the rollover leg opens "at market" -- there
        # is no marketable-limit offset to apply, so `ref_price` is the last
        # close (a diagnostic reference, not a limit). The new position's
        # stop carries over from `position.current_stop_price` (same stop
        # level on the new contract) rather than being recomputed from
        # ATR, since recomputing would require the next-month contract's
        # own price history.
        entry_signal = Signal(
            strategy_name=self.name,
            instrument=next_instrument,
            side=position.side,
            kind=SignalKind.ENTRY,
            ref_price=last_close,
            stop_price=position.current_stop_price,
            target_price=position.target_price,
            reason=(
                f"EMA trend rollover: open {symbol} next-month contract, "
                f"carry stop {position.current_stop_price}"
            ),
            ts=ctx.clock.now(),
        )
        return [exit_signal, entry_signal]

    # -- exits ----------------------------------------------------------------

    def _evaluate_signal_exit(
        self, ctx: StrategyContext, df: pd.DataFrame, position: Position
    ) -> Optional[Signal]:
        closes = df["close"]
        ema_fast = ta.ema(closes, self.params.ema_fast)
        ema_slow = ta.ema(closes, self.params.ema_slow)
        if len(ema_fast) < 2:
            return None

        fast_now, fast_prev = ema_fast.iloc[-1], ema_fast.iloc[-2]
        slow_now, slow_prev = ema_slow.iloc[-1], ema_slow.iloc[-2]
        if pd.isna(fast_now) or pd.isna(slow_now) or pd.isna(fast_prev) or pd.isna(slow_prev):
            return None

        crossed_above = fast_prev <= slow_prev and fast_now > slow_now
        crossed_below = fast_prev >= slow_prev and fast_now < slow_now

        if position.side == Side.BUY and crossed_below:
            reason = (
                f"EMA exit: EMA{self.params.ema_fast} crossed below "
                f"EMA{self.params.ema_slow}"
            )
        elif position.side == Side.SELL and crossed_above:
            reason = (
                f"EMA exit: EMA{self.params.ema_fast} crossed above "
                f"EMA{self.params.ema_slow}"
            )
        else:
            return None

        last_close = Decimal(str(closes.iloc[-1]))
        return self._exit_signal(ctx, position, last_close, reason)

    def _exit_signal(self, ctx: StrategyContext, position: Position, last_close: Decimal, reason: str) -> Signal:
        # NOTE: Section 1.3 gives an entry-side marketable-limit offset
        # (`entry_limit_offset_pct`, +/-0.05%) but no separate exit-side
        # offset ("exit next open", no numeric value). Reused symmetrically
        # (against the position's side) so the exit limit stays marketable,
        # same convention as T11's `_exit_signal`.
        offset = Decimal(str(self.params.entry_limit_offset_pct))
        if position.side == Side.BUY:
            ref_price = last_close * (Decimal("1") - offset)
        else:
            ref_price = last_close * (Decimal("1") + offset)

        return Signal(
            strategy_name=self.name,
            instrument=position.instrument,
            side=position.side,
            kind=SignalKind.EXIT,
            ref_price=round_to_tick(ref_price, position.instrument.tick_size),
            reason=reason,
            ts=ctx.clock.now(),
        )

    # -- trailing stop ----------------------------------------------------------

    def _evaluate_trailing_stop(
        self, ctx: StrategyContext, df: pd.DataFrame, position: Position
    ) -> Optional[Signal]:
        st = ta.supertrend(df, self.params.supertrend_period, self.params.supertrend_multiplier)
        st_value = st["supertrend"].iloc[-1]
        if pd.isna(st_value):
            return None

        candidate = round_to_tick(Decimal(str(st_value)), position.instrument.tick_size)
        current_stop = position.current_stop_price

        # "Never loosens": the new stop is the tighter (closer to price, in
        # the favourable direction) of the current stop and Supertrend.
        if position.side == Side.BUY:
            new_stop = max(current_stop, candidate)
        else:
            new_stop = min(current_stop, candidate)

        if new_stop == current_stop:
            return None

        last_close = Decimal(str(df["close"].iloc[-1]))
        return Signal(
            strategy_name=self.name,
            instrument=position.instrument,
            side=position.side,
            kind=SignalKind.MODIFY,
            ref_price=last_close,
            stop_price=new_stop,
            target_price=position.target_price,
            reason=(
                f"EMA trend trailing stop: Supertrend"
                f"({self.params.supertrend_period},{self.params.supertrend_multiplier})"
                f"={st_value:.2f}"
            ),
            ts=ctx.clock.now(),
        )

    # -- entries ----------------------------------------------------------------

    def _evaluate_entry(
        self, ctx: StrategyContext, symbol: str, instrument: Instrument, df: pd.DataFrame
    ) -> Optional[Signal]:
        if self._in_pre_event_window(ctx):
            return None

        closes = df["close"]
        ema_fast = ta.ema(closes, self.params.ema_fast)
        ema_slow = ta.ema(closes, self.params.ema_slow)
        adx_val = ta.adx(df, self.params.adx_period)["adx"]

        last_close = closes.iloc[-1]
        last_fast = ema_fast.iloc[-1]
        last_slow = ema_slow.iloc[-1]
        last_adx = adx_val.iloc[-1]
        if pd.isna(last_fast) or pd.isna(last_slow) or pd.isna(last_adx):
            return None

        if last_adx < self.params.adx_min_threshold:
            return None

        lookback = self.params.cross_lookback_sessions
        if self._crossed_recently(ema_fast, ema_slow, lookback, above=True) and last_close > last_fast:
            side = Side.BUY
        elif self._crossed_recently(ema_fast, ema_slow, lookback, above=False) and last_close < last_fast:
            side = Side.SELL
        else:
            return None

        atr_val = ta.atr(df, self.params.atr_period).iloc[-1]
        if pd.isna(atr_val):
            return None

        return self._entry_signal(
            ctx, instrument, side, Decimal(str(last_close)), Decimal(str(atr_val)), Decimal(str(last_adx))
        )

    def _crossed_recently(self, fast: pd.Series, slow: pd.Series, lookback: int, *, above: bool) -> bool:
        """Did `fast` cross `slow` (above or below) on any of the last `lookback` sessions?"""
        n = len(fast)
        for i in range(lookback):
            idx = n - 1 - i
            prev = idx - 1
            if prev < 0:
                break
            f_now, f_prev = fast.iloc[idx], fast.iloc[prev]
            s_now, s_prev = slow.iloc[idx], slow.iloc[prev]
            if pd.isna(f_now) or pd.isna(s_now) or pd.isna(f_prev) or pd.isna(s_prev):
                continue
            if above and f_prev <= s_prev and f_now > s_now:
                return True
            if not above and f_prev >= s_prev and f_now < s_now:
                return True
        return False

    def _in_pre_event_window(self, ctx: StrategyContext) -> bool:
        """Section 1.3 event guard: no new entries in the N trading days
        before a Union Budget or general-election result.

        # PLAN GAP: `RegimeState.is_event_blackout` (T08) flags the *exact*
        # date of any `events.yaml` entry (RBI + Budget + election), which is
        # both narrower (no lookahead window) and wider (includes RBI dates,
        # which Section 1.3's guard does not) than this check. Computed
        # directly from `ctx.events` (T11's PLAN GAP addition) using
        # `core.calendar.n_trading_days_before` instead.
        """
        as_of = ctx.clock.now().date()
        event_dates = ctx.events.union_budget_dates + ctx.events.election_result_dates
        for event_date in event_dates:
            for k in range(1, self.params.pre_event_buffer_sessions + 1):
                if as_of == n_trading_days_before(event_date, k):
                    return True
        return False

    def _entry_signal(
        self,
        ctx: StrategyContext,
        instrument: Instrument,
        side: Side,
        last_close: Decimal,
        atr_val: Decimal,
        adx_val: Decimal,
    ) -> Signal:
        offset = Decimal(str(self.params.entry_limit_offset_pct))
        multiplier = Decimal(str(self.params.atr_stop_multiplier))

        if side == Side.BUY:
            ref_price = last_close * (Decimal("1") + offset)
            stop_price = last_close - multiplier * atr_val
        else:
            ref_price = last_close * (Decimal("1") - offset)
            stop_price = last_close + multiplier * atr_val

        reason = (
            f"EMA trend {side.value}: EMA{self.params.ema_fast}/EMA{self.params.ema_slow} cross, "
            f"ADX{self.params.adx_period}={adx_val:.2f}, close={last_close}"
        )

        return Signal(
            strategy_name=self.name,
            instrument=instrument,
            side=side,
            kind=SignalKind.ENTRY,
            ref_price=round_to_tick(ref_price, instrument.tick_size),
            stop_price=round_to_tick(stop_price, instrument.tick_size),
            reason=reason,
            ts=ctx.clock.now(),
        )
