# S3 — EMA-Trend (T12)

Reference doc for `src/tradingbot/strategies/ema_trend.py` (Section 1.3). See
`tasks/strategies.md` for the base/registry layer (T09), `tasks/orb_breakout.md`
for S1 (T10), `tasks/rsi2_reversion.md` for S2 (T11), and `tasks/state.md` for
current progress / what's next.

## `EmaTrendParams`

Validated against `config/strategies.yaml`'s `EMA_TREND.params` block (13
fields, all present): `ema_fast`, `ema_slow`, `adx_period`,
`adx_min_threshold`, `atr_period`, `atr_stop_multiplier`,
`supertrend_period`, `supertrend_multiplier`, `cross_lookback_sessions`,
`rollover_hour`, `rollover_minute`, `entry_limit_offset_pct`,
`sl_limit_offset_pct`. `instruments: [NIFTY, BANKNIFTY]` — a static list
(unlike S2's dynamic universe).

`pre_event_buffer_sessions: int = 2` is a 14th field, **not** in
`strategies.yaml` — Section 1.3's event guard ("2 trading days before Union
Budget or general-election results") is a hardcoded "2" in the plan prose,
not a tuned parameter, so it is defaulted here rather than added to the yaml.

## `EmaTrendStrategy` ("EMA_TREND")

Daily-candle strategy: all logic runs in `on_eod`, against
`ctx.candles[symbol]` DataFrames whose last row is day T's close. Per call,
for each of `self.instruments`:

```
if position exists for symbol:
    rollover -> if non-empty, append and continue to next symbol
    signal exit -> if not None, append and continue
    trailing stop -> if not None, append
else:
    entry -> if not None, append
```

### Rollover (`_evaluate_rollover`)

# PLAN GAP: Section 1.3 says "at 14:30 IST on (expiry day - 1 trading day)" —
an intraday timing this daily `on_eod` module cannot observe directly.
Reuses T10's expiry-day proxy (`symbol in ctx.regime.expiry_instruments`,
"FUTURES underlyings expiring on `as_of`, consumed next session" per T08) as
the rollover trigger; review the exact date semantics once T17/T21 wire this
from the live instrument master/expiry calendar.

If `symbol not in ctx.regime.expiry_instruments`, or
`ctx.next_month_instrument_map.get(symbol) is None`, returns `[]` (rollover
skipped — falls through to signal-exit/trailing-stop as normal). Otherwise
returns a two-signal pair, "two fills, one logical position":

1. EXIT the current-month `position.instrument`, `ref_price=last_close`,
   reason `"EMA trend rollover: {symbol} current-month contract expiring"`.
2. ENTRY the next-month `Instrument` (same side/qty), `ref_price=last_close`,
   `stop_price=position.current_stop_price` (carried over, not recomputed —
   see NOTE below), `target_price=position.target_price`.

# NOTE: Section 1.3 says the rollover leg opens "at market" — there is no
marketable-limit offset to apply, so `ref_price` is the last close (a
diagnostic reference, not a limit). The new position's stop carries over from
`position.current_stop_price` rather than being recomputed from ATR, since
recomputing would require the next-month contract's own price history.

### Signal exit (`_evaluate_signal_exit`)

Opposite EMA(fast)/EMA(slow) cross today:

- `position.side == BUY` and EMA(fast) crossed below EMA(slow) → EXIT,
  reason `"EMA exit: EMA{fast} crossed below EMA{slow}"`.
- `position.side == SELL` and EMA(fast) crossed above EMA(slow) → EXIT,
  reason `"EMA exit: EMA{fast} crossed above EMA{slow}"`.
- Else `None`.

`_exit_signal` builds the EXIT `Signal` at `last_close * (1 ∓
entry_limit_offset_pct)` (subtract for BUY, add for SELL — keeps the limit
marketable against the position's side).

# NOTE: Section 1.3 gives an entry-side marketable-limit offset
(`entry_limit_offset_pct`, ±0.05%) but no separate exit-side offset ("exit
next open", no numeric value). Reused symmetrically, same convention as
T11's `_exit_signal`.

The hard ATR stop is **not** re-emitted here — it was carried as the ENTRY
signal's `stop_price` (Section 2.4, `Position.initial_stop_price`) when the
position was opened.

### Trailing stop (`_evaluate_trailing_stop`)

`Supertrend(supertrend_period, supertrend_multiplier)` on the latest bar.
"Never loosens": the new stop is the tighter of `position.current_stop_price`
and the Supertrend value (`max` for BUY / `min` for SELL, both tick-rounded).
If unchanged, returns `None` (no MODIFY) — same precedent as T10's breakeven
MODIFY (`ref_price=last_close`, `target_price=position.target_price` carried
through). If Supertrend is `NaN` (insufficient history), returns `None`.

### Entry (`_evaluate_entry`)

All must hold (any `NaN` indicator → reject):

1. Not `_in_pre_event_window` (see below).
2. `ADX(adx_period) >= adx_min_threshold`.
3. `EMA(fast)` crossed `EMA(slow)` within the last `cross_lookback_sessions`
   sessions (`_crossed_recently`), **and** today's Close is on the
   EMA(fast) side of that cross:
   - crossed above + `close > EMA(fast)` → `side = BUY`.
   - crossed below + `close < EMA(fast)` → `side = SELL`.
   - else `None`.

`_entry_signal`: `ref_price = last_close * (1 ± entry_limit_offset_pct)`
(add for BUY, subtract for SELL); `stop_price = last_close ∓
atr_stop_multiplier * ATR(atr_period)` (Section 1.3: "entry ± 2 × ATR(14 at
entry)"), carried through to `Position.initial_stop_price` on fill
(T17/T20). `reason` includes side, EMA periods, ADX value, and close for
`trades.csv` diagnostics.

`_crossed_recently(fast, slow, lookback, *, above)`: walks back up to
`lookback` bar-pairs (today vs yesterday, yesterday vs day-before, ...),
returns `True` on the first pair where `fast`/`slow` cross in the requested
direction (skipping `NaN` pairs), else `False`.

### `_in_pre_event_window`

# PLAN GAP: `RegimeState.is_event_blackout` (T08) flags the *exact* date of
any `events.yaml` entry (RBI + Budget + election), which is both narrower (no
lookahead window) and wider (includes RBI dates, which Section 1.3's guard
does not) than Section 1.3's "no new entries in the 2 trading days before
Union Budget or general-election results". Computed directly from
`ctx.events.union_budget_dates` / `ctx.events.election_result_dates` (T11's
PLAN GAP addition) using `core.calendar.n_trading_days_before` instead of
reusing `is_event_blackout`.

```python
as_of = ctx.clock.now().date()
for event_date in union_budget_dates + election_result_dates:
    for k in range(1, pre_event_buffer_sessions + 1):
        if as_of == n_trading_days_before(event_date, k):
            return True
return False
```

Existing positions are unaffected — this guard only blocks `_evaluate_entry`.

## `StrategyContext` additions (`next_month_instrument_map`, `events`)

Both added in T11 alongside `universe`, for T12 to consume — see
`tasks/strategies.md` for the field docs and PLAN GAP rationale. Both are
default-valued (`{}` and an empty `EventsConfig`) so T01-T11 tests are
unaffected.

## Test summary

16 tests in `tests/strategies/test_ema_trend.py`, all against two synthetic
V-shape (80-bar decline + 20-bar rise) price series plus a sine-wave chop
series and a flat series:

- **Entries**: qualifying long entry (ref/stop math against real `ta.atr`),
  qualifying short entry (a one-bar pullback that produces a fresh
  cross-below with Close below EMA20), no entry when ADX < threshold (cross
  present but chop), no entry when the cross is older than
  `cross_lookback_sessions`, no entry in the pre-event window
  (`union_budget_dates` + `n_trading_days_before`), no entry when a position
  is already open (despite an otherwise-qualifying series).
- **Signal exits**: opposite-cross EXIT for both BUY and SELL positions
  (ref-price math).
- **Trailing stop**: Supertrend MODIFY tightens for both BUY and SELL
  positions, and does not loosen for either (verified against real
  `ta.supertrend` values).
- **Rollover**: EXIT+ENTRY pair when `expiry_instruments` and
  `next_month_instrument_map` both have the symbol (stop carried over);
  skipped (no signals) when `next_month_instrument_map` is missing.
- Registration and `strategies.yaml` params validation.

338/338 passing project-wide.
