# Risk — Position Sizer & Limits (T13)

Reference doc for `src/tradingbot/risk/position_sizer.py` and
`src/tradingbot/risk/limits.py` (Section 3.2-3.4). See `tasks/state.md` for
current progress / what's next.

Both modules are pure (Section 2.2): no network, clock reads, env vars, or
imports from `data.*`/`execution.*`/`strategies.*`. Each check returns a
result object (`SizingResult` / `LimitResult`) rather than raising — the
future `risk/risk_manager.py` (Section 2.1, not yet built) composes these
into `validate(Signal) -> ApprovedOrder | Veto`.

## `position_sizer.py`

`size_position(signal, *, equity, risk) -> SizingResult` (Section 3.2):

- `risk_amount = risk.risk_per_trade_pct * equity` (1% of equity).
- `per_unit_risk = |signal.ref_price - signal.stop_price|`. If `None` or
  `<= 0`, vetoed (`approved=False, qty=0`).
- **Futures (S1/S3)** — discriminated by
  `signal.instrument.instrument_type == FUTURES`: `lots = floor(risk_amount
  / (per_unit_risk * lot_size))`. `lots == 0` -> vetoed ("never round up to
  1 lot"). Else `qty = lots * lot_size`.
- **Cash equity (S2)** — everything else: `qty = floor(risk_amount /
  per_unit_risk)`, then capped so `qty * ref_price <= 10% of equity`
  (`single_stock_notional_cap_pct`). If the capped `qty * per_unit_risk <
  min_risk_fraction * risk_amount` (25%), vetoed as "too small to matter".

`_floor_div` uses `Decimal.to_integral_value(rounding=ROUND_FLOOR)` —
floor, not truncation, though for the positive operands here the two
coincide.

`SizingResult.reason` is a short diagnostic string; `risk_manager.py` is
expected to log it to `orders.csv`/alerts on veto.

## `limits.py`

### `check_margin(...) -> LimitResult` (Section 3.2, margin paragraph)

Three independent gates, first failure wins:

1. `order_margin_required <= margin_per_order_pct * free_margin` (25%).
2. `projected_margin_used <= margin_utilisation_max_pct * total_margin_available` (60%).
3. `projected_gross_futures_notional <= futures_notional_max_multiple * equity` (2x).

All "projected_*"/`order_margin_required`/`free_margin`/
`total_margin_available` inputs are **post-trade** figures computed by the
caller from broker-reported margins — portfolio/broker state (T16/T20, not
yet built). This function does no aggregation itself.

### `check_exposure_caps(signal, *, open_positions, risk, sector_map=None) -> LimitResult` (Section 3.4)

In order:

1. `len(open_positions) >= max_positions_total` (8) -> veto.
2. **CONFLICT**: any open position with the same `_instrument_key` (
   `instrument.underlying or instrument.symbol` — so futures contracts
   across roll months and the same underlying collide) -> veto "CONFLICT:
   position already open in {key} ({owning strategy})".
3. Strategy sub-cap: `signal.strategy_name` maps to S1/S2/S3 via
   `_STRATEGY_BUCKET` (see PLAN GAP below); count of open positions in the
   same bucket `>= max_positions_s{1,2,3}` -> veto.
4. S2 sector cap: if `sector_map` has an entry for `signal.instrument.symbol`,
   count S2 positions in the same sector; `>= max_sector_positions_s2` (2)
   -> veto. Symbols absent from `sector_map` are exempt from this check
   (neither blocked by, nor counted toward, the cap).

# PLAN GAP: `_STRATEGY_BUCKET = {"ORB_15": "S1", "RSI2_REVERSION": "S2",
"EMA_TREND": "S3"}` is hardcoded in `limits.py`. risk.yaml's comments name
this mapping but no config object encodes it (strategies.yaml deliberately
hides risk.yaml from strategies, and risk.yaml has no strategy-name keys
other than these comments). `check_exposure_caps` raises `ValueError` for
any `strategy_name` not in this dict — review if a fourth strategy is added.

# PLAN GAP: `sector_map` has no real data source yet — T11's universe
builder does not capture NSE sector classification. Defaults to `{}`, which
disables the sector cap entirely. A future task needs to add a
symbol->sector mapping (likely alongside `data/instrument_master.py` or
`universe/universe_builder.py`).

### Circuit-breaker state machine (Section 3.3)

`CircuitBreakerState` (frozen dataclass): `daily_halted`, `weekly_halted`,
`monthly_halted`, all default `False`.

- `evaluate_circuit_breakers(state, *, day_pnl_pct, week_pnl_pct,
  month_pnl_pct, risk) -> CircuitBreakerState`: latches (OR's in) any new
  breach against `circuit_breaker_{daily,weekly,monthly}_pct`
  (-3%/-6%/-10%). Already-tripped flags stay tripped regardless of current
  P&L ("no auto-reset intraday").
- `is_trading_halted(state) -> bool`: `daily_halted or weekly_halted or
  monthly_halted`.
- `reset_daily_halt` / `reset_weekly_halt` / `reset_monthly_halt`: clear one
  flag (immutable `dataclasses.replace`), for the caller to invoke at
  session start / Monday open / after manual `HALT_MONTH` review
  respectively.

# PLAN GAP: Section 3.3's monthly reset requires a human to delete a
`HALT_MONTH` flag file before `reset_monthly_halt` is called — that
file-existence check is I/O and belongs in `risk/risk_manager.py` (not yet
built). `reset_monthly_halt` itself performs no I/O and trusts the caller.
Persisting `CircuitBreakerState` across restarts is likewise deferred to
`portfolio/persistence.py` (T16).

P&L percentages passed to `evaluate_circuit_breakers` are signed fractions
of start-of-period equity (e.g. `Decimal("-0.04")` for -4%), broker-reported
realized+unrealized — computed by the caller, not this module. Flattening
positions / cancelling orders when a breaker first trips is an
execution-layer action (watchdog, T17+), not performed here.

## Test summary

30 tests, 100% coverage on `risk/`:

- `tests/risk/test_position_sizer.py` (9): futures approved/lots-floor-to-
  zero, cash-equity approved-with-notional-cap/vetoed-too-small/
  approved-exactly-at-min_risk_fraction-boundary, zero-per-unit-risk veto,
  cash-equity vetoed when per-unit-risk exceeds risk_amount, cash-equity
  vetoed when share price exceeds the notional cap, no-stop-price veto
  (EXIT signal).
- `tests/risk/test_limits.py` (21): margin approved + 3 individual margin
  vetoes; exposure approved-with-no-positions, max-total veto, CONFLICT
  veto, S1/S2/S3 sub-cap vetoes, S2 sector-cap veto + different-sector
  allowed, unknown-strategy `ValueError`; circuit breaker daily trip,
  weekly+monthly trip (including the exactly-at-threshold boundary case),
  no-trip-within-limits, daily-latches-despite-recovery, and the three
  `reset_*_halt` functions each clearing only their own flag.

368/368 passing project-wide.

## Code-review follow-ups (applied)

- `check_exposure_caps`'s docstring now spells out the caller-batch contract:
  CONFLICT and the sub-caps are checked only against `open_positions`, so a
  caller approving multiple signals from one scan must serialize calls and
  fold each approval into `open_positions` before checking the next, or
  pre-filter same-instrument duplicates itself.
- The `_STRATEGY_BUCKET` lookup's `ValueError` (the sole raise in either
  module) now has an inline comment explaining why an unregistered
  `strategy_name` is a fail-fast config bug rather than a veto.
- Added the `capped_qty * per_unit_risk == min_risk` boundary test (approved,
  since the spec's veto is `<` not `<=`) and the
  `week_pnl_pct == circuit_breaker_weekly_pct` /
  `month_pnl_pct == circuit_breaker_monthly_pct` exact-threshold boundary
  test (both trip, since the spec's latch is `<=`).
- Replaced the 11 duplicated `Decimal(str(risk.X))` conversions across both
  modules with a shared private `_dec(value: float) -> Decimal` helper
  (duplicated in each file rather than added to `core/models.py`, to keep
  the two modules' only shared dependency as `core.config`/`core.models`).
