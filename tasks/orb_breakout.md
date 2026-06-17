# S1 — ORB-15 Opening Range Breakout (T10)

Reference doc for `src/tradingbot/strategies/orb_breakout.py` (Section 1.1).
See `tasks/strategies.md` for the base/registry layer (T09) and
`tasks/state.md` for current progress / what's next.

## `OrbBreakoutParams`

Validated against `config/strategies.yaml`'s `ORB_15.params` block (11
fields, all present): `or_candle_count`, `or_pct_min`, `or_pct_max`,
`volume_multiplier`, `entry_cutoff_hour`/`entry_cutoff_minute`,
`take_profit_r`, `breakeven_r`, `entry_limit_offset_pct`,
`sl_limit_offset_pct`, `atr_period`. `sl_limit_offset_pct` is accepted but
not consumed by this module — it's the SL order's trigger→limit offset,
applied downstream by the order manager (Section 3.5/T20).

## `OrbBreakoutStrategy` ("ORB_15")

Per-instrument, per-day `_DayState` (frozen dataclass, replaced via
`dataclasses.replace` — never mutated in place):

- `on_session_start`: resets `_day_state` for each of `self.instruments`.
- `on_candle`, while `len(or_buffer) < or_candle_count`:
  - First candle of the day must be the 09:15 session-open bar
    (`core.calendar.session_open`); otherwise `gap=True` and the instrument
    is OFF for the whole day (Section 1.1 edge case).
  - Once `or_candle_count` candles are collected: `or_high`/`or_low` =
    max/min across the buffer, `or_range` = R = `or_high - or_low`, `v_or`
    = mean volume. `_preconditions_pass()` evaluates Section 1.1's four
    gates once and sets `on`.
- `on_candle`, once `on=True` and not in OR formation:
  - `_evaluate_entries`: candle-close-time cutoff
    (`entry_cutoff_hour`/`minute`, inclusive of exactly 13:00); long if
    `close > or_high` and `volume >= volume_multiplier * v_or`, short if
    `close < or_low` with the same volume condition. `entries_done`
    (a `frozenset[Side]`) caps each direction at one signal per day — this
    also satisfies "no re-entry in same direction after stop-out" since
    that direction is already marked done.
  - `_evaluate_breakeven`: reads `ctx.positions` (no internal fill-tracking
    needed) for this symbol's open position; if `current_stop_price !=
    avg_entry_price` and price has moved `breakeven_r * R` in favour
    (close basis), emits a MODIFY signal moving the stop to
    `avg_entry_price`. Runs regardless of the entry cutoff.

## Pre-conditions (`_preconditions_pass`, Section 1.1)

1. `or_range / P_prev` in `[or_pct_min, or_pct_max]`. `P_prev` =
   `_previous_close()` — last close in `ctx.candles[symbol]` strictly before
   today. PLAN GAP: if unavailable (e.g. first day of a backtest) or `<= 0`,
   fails safe (`on=False`).
2. `12 <= ctx.regime.vix_close <= 28`.
3. PLAN GAP: Section 1.1 says "not the weekly index-options expiry day for
   that index, read from the instrument master" — strategies cannot read the
   instrument master (Section 2.2). Uses `symbol in
   ctx.regime.expiry_instruments` (the only expiry signal `RegimeState`
   carries) as a proxy. Review the date semantics (T08's `expiry_instruments`
   is "expiring on `as_of`", consumed "next session") once T17/T21 wire this
   from the live instrument master.
4. `not ctx.regime.is_event_blackout`.

## `instrument_map` (StrategyContext addition)

`Signal.instrument: Instrument` requires `kite_token`/`tick_size`/`lot_size`
etc. — fields only the instrument master can supply, and strategies cannot
import `data.*` (Section 2.2). Added `StrategyContext.instrument_map:
Mapping[str, Instrument] = {}` (T09's `base.py`, default-valued so existing
T09 tests are unaffected) — the caller resolves each symbol's current-month
future (or equity) `Instrument` and passes it in. If a symbol is missing from
`instrument_map`, `_evaluate_entries` returns no signals for it (PLAN GAP:
caller-wiring issue, not a strategy-logic failure).

## ATR(14)

Section 1.1 lists ATR(14) on 5-min candles (including prior session's
history) as an S1 indicator, but no pre-condition/entry/exit rule references
it. Computed via `ta.atr(ctx.candles[symbol], atr_period)` when the OR
finalizes and appended to ENTRY `Signal.reason` for `trades.csv` diagnostics
(Section 4.4) — not used for gating or sizing. # NOTE: see module docstring.

## Test summary

20 tests in `tests/strategies/test_orb_breakout.py`: OR formation +
indicator values, each of the four pre-condition gates (narrow/wide OR, VIX
out of range, expiry day, event blackout, missing P_prev), the 09:15-gap
edge case, long/short breakout signals (price/stop/target/ts), insufficient
volume, no-breakout, max-one-entry-per-direction, the 13:00 cutoff boundary
(12:55 candle allowed, 13:00 candle blocked), breakeven MODIFY (triggered,
already-applied, below-threshold), registration, and `strategies.yaml`
params validation. 293/293 passing project-wide.
