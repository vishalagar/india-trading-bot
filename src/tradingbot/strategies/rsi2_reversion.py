"""S2 — "RSI2-Dip": short-term mean reversion on NIFTY 100 cash equities — T11
(Section 1.2).

Registers as `"RSI2_REVERSION"` (matching `config/strategies.yaml`, where
`instruments: []` since the tradeable set is the dynamic weekly universe —
see `StrategyContext.universe`, `strategies/base.py`, and
`universe/universe_builder.py`). Pure (Section 2.2): no network, no
`datetime.now()`, no env vars.

Daily-candle strategy: all logic runs in `on_eod`, against `ctx.candles[symbol]`
DataFrames that include day T's close as their last row (per
`StrategyContext.candles`'s "up to and including the most recently closed
bar" contract).

Per `on_eod` call:
    1. **Exits** — for each of `ctx.positions` (this strategy's open longs):
       SMA(`sma_exit`) cross-above exit, else `holding_days_max`-session time
       stop. The hard ATR stop (Section 1.2) is carried as the ENTRY signal's
       `stop_price` (Section 2.4 — `Position.initial_stop_price`), not
       re-emitted here.
    2. **Entries** — candidates are `ctx.universe` symbols without an open
       position that pass Section 1.2's entry rule (Close > SMA200, RSI2 <
       threshold, N consecutive down closes, regime gates). Ranked by lowest
       RSI2 (ties by higher 20-day median traded value), top
       `max_concurrent_positions - (open positions after this call's exits)`
       get ENTRY signals.

The 09:16 next-session execution timing and the GTT SL placement on fill
confirmation are order-manager concerns (T17/T20) — this module only emits
`Signal`s.
"""
from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

import pandas as pd
from pydantic import BaseModel, ConfigDict

from tradingbot.core.calendar import trading_days_between
from tradingbot.core.enums import FiiBias, Side, SignalKind
from tradingbot.core.models import Instrument, Signal, round_to_tick
from tradingbot.indicators import ta
from tradingbot.strategies.base import Strategy, StrategyContext
from tradingbot.strategies.registry import register

__all__ = ["Rsi2ReversionParams", "Rsi2ReversionStrategy"]


class Rsi2ReversionParams(BaseModel):
    """`RSI2_REVERSION.params` block in `config/strategies.yaml` (Section 1.2)."""

    model_config = ConfigDict(frozen=True)

    rsi_period: int = 2
    rsi_entry_threshold: float = 10
    sma_trend: int = 200
    sma_exit: int = 5
    atr_period: int = 14
    atr_stop_multiplier: float = 2.5
    consecutive_down_closes: int = 2
    vix_max: float = 24
    max_concurrent_positions: int = 5
    holding_days_max: int = 7
    entry_limit_offset_pct: float = 0.0010


@register("RSI2_REVERSION")
class Rsi2ReversionStrategy(Strategy):
    """RSI2 pullback-in-uptrend, long-only, NIFTY 100 cash equities."""

    name: ClassVar[str] = "RSI2_REVERSION"
    params_model: ClassVar[type[BaseModel]] = Rsi2ReversionParams

    # -- lifecycle hooks -----------------------------------------------------

    def on_eod(self, ctx: StrategyContext) -> list[Signal]:
        exits = self._evaluate_exits(ctx)
        exited_symbols = {s.instrument.symbol for s in exits}
        entries = self._evaluate_entries(ctx, exited_symbols)
        return exits + entries

    # -- exits ----------------------------------------------------------------

    def _evaluate_exits(self, ctx: StrategyContext) -> list[Signal]:
        today = ctx.clock.now().date()
        signals: list[Signal] = []

        for position in ctx.positions:
            symbol = position.instrument.symbol
            df = ctx.candles.get(symbol)
            if df is None or df.empty:
                continue

            last_close = Decimal(str(df["close"].iloc[-1]))
            sma_exit = ta.sma(df["close"], self.params.sma_exit).iloc[-1]
            days_held = len(trading_days_between(position.ts_opened.date(), today)) - 1

            if not pd.isna(sma_exit) and last_close > Decimal(str(sma_exit)):
                reason = (
                    f"RSI2 exit: close={last_close} > "
                    f"SMA{self.params.sma_exit}={sma_exit:.2f}"
                )
            elif days_held >= self.params.holding_days_max:
                reason = (
                    f"RSI2 time stop: held {days_held} trading days "
                    f">= {self.params.holding_days_max}"
                )
            else:
                continue

            signals.append(self._exit_signal(ctx, position, last_close, reason))

        return signals

    def _exit_signal(self, ctx: StrategyContext, position, last_close: Decimal, reason: str) -> Signal:
        # NOTE: Section 1.2 gives an entry-side marketable-limit offset
        # (`entry_limit_offset_pct`, +0.10%) but no separate exit-side
        # offset. Reused symmetrically (sell side = below close) so the
        # exit limit is still marketable; revisit if a dedicated exit
        # offset param is added.
        offset = Decimal(str(self.params.entry_limit_offset_pct))
        ref_price = last_close * (Decimal("1") - offset)
        return Signal(
            strategy_name=self.name,
            instrument=position.instrument,
            side=position.side,
            kind=SignalKind.EXIT,
            ref_price=round_to_tick(ref_price, position.instrument.tick_size),
            reason=reason,
            ts=ctx.clock.now(),
        )

    # -- entries ----------------------------------------------------------------

    def _evaluate_entries(self, ctx: StrategyContext, exited_symbols: set[str]) -> list[Signal]:
        held_symbols = {p.instrument.symbol for p in ctx.positions}
        open_after_exits = len(held_symbols) - len(exited_symbols)
        available_slots = self.params.max_concurrent_positions - open_after_exits
        if available_slots <= 0:
            return []

        candidates: list[tuple] = []
        for symbol in ctx.universe:
            if symbol in held_symbols:
                continue
            df = ctx.candles.get(symbol)
            instrument = ctx.instrument_map.get(symbol)
            if df is None or df.empty or instrument is None:
                continue

            evaluation = self._evaluate_candidate(ctx, df)
            if evaluation is not None:
                candidates.append((symbol, instrument, evaluation))

        # Rank by lowest RSI2; ties broken by higher 20-day median traded value.
        candidates.sort(key=lambda c: (c[2]["rsi2"], -c[2]["traded_value"]))

        return [
            self._entry_signal(ctx, instrument, evaluation)
            for _symbol, instrument, evaluation in candidates[:available_slots]
        ]

    def _evaluate_candidate(self, ctx: StrategyContext, df: pd.DataFrame) -> dict | None:
        n = self.params.consecutive_down_closes
        closes = df["close"]
        if len(closes) < n + 1:
            return None

        sma200 = ta.sma(closes, self.params.sma_trend).iloc[-1]
        rsi2 = ta.rsi(closes, self.params.rsi_period).iloc[-1]
        atr_val = ta.atr(df, self.params.atr_period).iloc[-1]
        last_close = closes.iloc[-1]

        if pd.isna(sma200) or pd.isna(rsi2) or pd.isna(atr_val):
            return None
        if not (last_close > sma200):
            return None
        if not (rsi2 < self.params.rsi_entry_threshold):
            return None

        recent = closes.iloc[-(n + 1):]
        if not all(recent.iloc[i] < recent.iloc[i - 1] for i in range(1, len(recent))):
            return None

        if not self._regime_gate_pass(ctx):
            return None

        traded_value = (df["close"] * df["volume"]).tail(20)
        if len(traded_value) < 20:
            return None

        return {
            "rsi2": rsi2,
            "sma200": sma200,
            "atr": atr_val,
            "last_close": Decimal(str(last_close)),
            "traded_value": traded_value.median(),
        }

    def _regime_gate_pass(self, ctx: StrategyContext) -> bool:
        """Section 1.2 regime gates: VIX <= vix_max AND NOT (FII NEGATIVE and NIFTY < SMA200)."""
        regime = ctx.regime
        if regime.vix_close > Decimal(str(self.params.vix_max)):
            return False

        # PLAN GAP: `RegimeState.nifty_sma200` is `None` during the
        # first-200-day warm-up (see core/models.py docstring). "NIFTY
        # close < its SMA200" is undefined in that case, so the
        # bear-regime half of the gate cannot fire -- treated as not
        # blocking, consistent with T08's other warm-up defaults.
        if (
            regime.fii_bias == FiiBias.NEGATIVE
            and regime.nifty_sma200 is not None
            and regime.nifty_close < regime.nifty_sma200
        ):
            return False

        return True

    def _entry_signal(self, ctx: StrategyContext, instrument: Instrument, evaluation: dict) -> Signal:
        offset = Decimal(str(self.params.entry_limit_offset_pct))
        last_close = evaluation["last_close"]
        atr_val = Decimal(str(evaluation["atr"]))

        ref_price = last_close * (Decimal("1") + offset)
        stop_price = last_close - Decimal(str(self.params.atr_stop_multiplier)) * atr_val

        reason = (
            f"RSI2 dip: RSI{self.params.rsi_period}={evaluation['rsi2']:.2f} "
            f"close={last_close} > SMA{self.params.sma_trend}={evaluation['sma200']:.2f} "
            f"ATR{self.params.atr_period}={atr_val} "
            f"traded_value_20d_median={evaluation['traded_value']:.0f}"
        )

        return Signal(
            strategy_name=self.name,
            instrument=instrument,
            side=Side.BUY,
            kind=SignalKind.ENTRY,
            ref_price=round_to_tick(ref_price, instrument.tick_size),
            stop_price=round_to_tick(stop_price, instrument.tick_size),
            reason=reason,
            ts=ctx.clock.now(),
        )
