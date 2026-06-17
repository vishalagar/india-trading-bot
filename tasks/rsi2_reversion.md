# S2 — RSI2-Dip Mean Reversion (T11)

Reference doc for `src/tradingbot/strategies/rsi2_reversion.py` and
`src/tradingbot/universe/universe_builder.py` (Section 1.2). See
`tasks/strategies.md` for the base/registry layer (T09), `tasks/orb_breakout.md`
for S1 (T10), and `tasks/state.md` for current progress / what's next.

## `Rsi2ReversionParams`

Validated against `config/strategies.yaml`'s `RSI2_REVERSION.params` block
(11 fields, all present): `rsi_period`, `rsi_entry_threshold`, `sma_trend`,
`sma_exit`, `atr_period`, `atr_stop_multiplier`, `consecutive_down_closes`,
`vix_max`, `max_concurrent_positions`, `holding_days_max`,
`entry_limit_offset_pct`. `instruments: []` in the yaml block — the tradeable
set is the dynamic weekly universe (see `StrategyContext.universe` below),
not a static instrument list.

## `Rsi2ReversionStrategy` ("RSI2_REVERSION")

Daily-candle strategy: all logic runs in `on_eod`, against
`ctx.candles[symbol]` DataFrames whose last row is day T's close (per
`StrategyContext.candles`'s "up to and including the most recently closed
bar" contract). Per call: `exits = self._evaluate_exits(ctx)`, then
`entries = self._evaluate_entries(ctx, exited_symbols)`, returns
`exits + entries`.

### Exits (`_evaluate_exits`)

For each of `ctx.positions` (this strategy's open longs):

1. SMA(`sma_exit`) cross-above: `last_close > SMA(sma_exit)` →
   `"RSI2 exit: close=... > SMA5=..."`.
2. Else, `holding_days_max`-session time stop:
   `trading_days_between(ts_opened.date(), today)` (inclusive) minus 1
   `>= holding_days_max` → `"RSI2 time stop: held N trading days >= 7"`.
3. Else no exit.

The hard ATR stop (Section 1.2's "GTT SL placed on fill confirmation") is
**not** re-emitted here — it was carried as the ENTRY signal's `stop_price`
(Section 2.4, `Position.initial_stop_price`) when the position was opened.
Actual GTT order placement/management is an order-manager concern (T17/T20).

`_exit_signal` builds the EXIT `Signal` at
`last_close * (1 - entry_limit_offset_pct)`.

# NOTE: Section 1.2 gives `entry_limit_offset_pct` (+0.10%) for entries but no
# dedicated exit-side offset ("exit next session 09:16 marketable limit", no
# numeric value). Reused symmetrically (subtract for the sell side) so the
# exit limit stays marketable. Revisit if a dedicated exit-offset param is
# added to `strategies.yaml`.

### Entries (`_evaluate_entries`)

`available_slots = max_concurrent_positions - (len(held_symbols) -
len(exited_symbols))` — the "post-exit count" computed within the same
`on_eod` call, so a same-day exit immediately frees a slot for a same-day
entry (`test_exit_and_entry_same_day_cap_uses_post_exit_count`). If
`available_slots <= 0`, returns `[]`.

Candidates are `ctx.universe` symbols without an open position, requiring
`ctx.candles[symbol]` and `ctx.instrument_map[symbol]` to both be present
(PLAN GAP, same as T10: a missing `instrument_map` entry silently excludes
the symbol — caller-wiring issue, not a strategy-logic failure).

`_evaluate_candidate` (Section 1.2 entry rule, all must hold):

- `Close > SMA(sma_trend=200)`.
- `RSI(rsi_period=2) < rsi_entry_threshold (10)`.
- The last `consecutive_down_closes + 1` closes are strictly decreasing
  (i.e. `consecutive_down_closes` consecutive down days).
- `_regime_gate_pass` (see below).
- 20-day traded-value history (`close * volume`, tail 20) available — used
  for ranking, not gating, but requires `len >= 20`.

Any `NaN` indicator value (insufficient history) → candidate rejected.

Candidates are ranked by `(rsi2, -traded_value)` — **lowest RSI2 first**,
ties broken by **higher 20-day median traded value**. Top `available_slots`
become ENTRY signals.

### `_regime_gate_pass`

```
if vix_close > vix_max: return False
if fii_bias == NEGATIVE and nifty_sma200 is not None and nifty_close < nifty_sma200:
    return False
return True
```

# PLAN GAP: `RegimeState.nifty_sma200` is `Optional[Decimal]`, `None` during
# the first-200-day warm-up (T08). The bear-regime half of Section 1.2's gate
# ("FII negative AND NIFTY below its 200 SMA") is undefined while
# `nifty_sma200 is None`; short-circuited to *not block* in that case,
# consistent with T08's other warm-up defaults. Covered by
# `test_regime_gate_fii_negative_with_no_nifty_sma200_does_not_block`.

### `_entry_signal`

- `ref_price = last_close * (1 + entry_limit_offset_pct)`.
- `stop_price = last_close - atr_stop_multiplier * ATR(atr_period)` — carried
  through to `Position.initial_stop_price` on fill (T17/T20), satisfying
  Section 1.2's "GTT SL placed on fill confirmation".
- `reason` includes RSI2, SMA200, ATR14, and 20-day median traded value for
  `trades.csv` diagnostics (Section 4.4).

## `StrategyContext.universe` (StrategyContext addition)

S2's tradeable set is "current NIFTY 100 constituents passing Section 1.2's
liquidity/earnings/circuit/ex-date filters", recomputed weekly — strategies
cannot compute this themselves (Section 2.2: no `data.*` imports). Added
`StrategyContext.universe: frozenset[str] = frozenset()` (T09's `base.py`,
default-valued so existing tests are unaffected) — the caller runs
`universe.universe_builder.build_universe` weekly (Monday before open) and
passes the resulting symbol set in.

**"Stock leaves NIFTY 100 while held" edge case**: a symbol with an open
position remains manageable via `ctx.candles`/`ctx.positions`/
`ctx.instrument_map` regardless of `ctx.universe` membership — exits are
evaluated normally; only *new* entries are restricted to `ctx.universe`
(`test_already_held_symbol_excluded_from_new_entries` covers the "not a new
entry" half; exit-side behaviour is unconditional on `ctx.universe` by
construction — `_evaluate_exits` never reads it).

## `universe/universe_builder.build_universe` (Section 1.2)

New top-level package (parallel to `regime/regime_engine.py`): outside
`strategies/`, so it may import pure helper functions from `data.*`
(`data.earnings_calendar.is_within_earnings_window`) without violating
Section 2.2's `strategies.* never imports data.*` rule. The strategy itself
never calls this — only the caller (T17/T21), which passes the result via
`StrategyContext.universe`.

```python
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
) -> frozenset[str]
```

Per candidate, in order: skip if in `ban_list`, `circuit_hit_symbols`,
`upcoming_ex_date_symbols`, or `banned_until[symbol]` still active
(`as_of < ban_expiry`); skip if no candle history `<= as_of`; skip if
`last_close <= min_price_inr`; skip if 20-day traded-value history `< 20`
rows or `median < min_median_daily_value_crore` crore; skip if
`earnings_calendar` is given and `is_within_earnings_window(...)`. Returns
`frozenset(eligible)`.

# PLAN GAP: Section 1.2 also excludes stocks that (a) hit an upper/lower
# circuit in the last `circuit_lookback_sessions` sessions, or (b) have a
# split/bonus ex-date within `ex_date_buffer_days`. No T01-T10 data module
# computes either (T06 built vix/nse_public/earnings_calendar only — no
# circuit-hit detector or corporate-actions calendar). `circuit_hit_symbols`,
# `upcoming_ex_date_symbols`, and `banned_until` (the 60-day post-circuit
# re-entry ban, `circuit_ban_days`) are accepted as caller-precomputed inputs
# so `build_universe` can be implemented and tested now; wire real sources
# once those data modules exist (`banned_until` belongs in T16's journal).

## Test summary

17 tests in `tests/strategies/test_rsi2_reversion.py`: qualifying entry
signal (ref/stop price math against real `ta.atr`), the three entry-rule
negative controls (Close<SMA200, RSI2 too high, not-2-consecutive-down-closes),
both regime gates (VIX too high, FII-negative+NIFTY<SMA200) plus the
`nifty_sma200=None` warm-up PLAN-GAP case, already-held-symbol exclusion from
new entries, RSI2 ranking, traded-value tie-break, cap-full no-entries,
SMA5-cross exit, time-stop exit, no-exit case, exit+entry-same-day
post-exit-count cap, registration, and `strategies.yaml` params validation.

12 tests in `tests/universe/test_universe_builder.py`: eligible symbol
included, ban list, price-below-minimum, low-traded-value,
insufficient-history, earnings-window exclusion (and a non-matching symbol
unaffected), circuit-hit exclusion, upcoming-ex-date exclusion,
`banned_until` (within ban / after expiry), and missing-candles exclusion.

322/322 passing project-wide.
