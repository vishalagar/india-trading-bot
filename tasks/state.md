# India Trading Bot — Implementation State

Tracks progress against `stage2_implementation_prompt.md` (T01–T23, build in
dependency order, one task per session unless told to continue).

## Status: T01–T23 ALL COMPLETE (657/657 tests passing)

| Task | Module(s) | Status |
|------|-----------|--------|
| T01–T03 | `core/models.py`, `core/enums.py`, `core/config.py`, `core/calendar.py`, `core/clock.py` | Done |
| T04 | `data/instrument_master.py` | Done |
| T05 | `data/historical_store.py`, `cli.py` | Done |
| T06 | `data/vix.py`, `data/nse_public.py`, `data/earnings_calendar.py` | Done |
| T07 | `indicators/ta.py` | Done |
| T08 | `regime/regime_engine.py` | Done |
| T09 | `strategies/base.py`, `strategies/registry.py` | Done |
| T10 | `strategies/orb_breakout.py` (S1 ORB, `ORB_15`) | Done |
| T11 | `strategies/rsi2_reversion.py` (S2 RSI2-Dip, `RSI2_REVERSION`), `universe/universe_builder.py` | Done |
| T12 | `strategies/ema_trend.py` (S3 EMA-Trend, `EMA_TREND`) | Done |
| T13 | `risk/position_sizer.py`, `risk/limits.py` | Done |
| T14 | `backtest/costs.py` | Done |
| T15 | `execution/broker.py`, `backtest/slippage.py`, `execution/backtest_broker.py` | Done |
| T16 | `portfolio/portfolio.py`, `portfolio/persistence.py` | Done |
| T17 | `backtest/engine.py` | Done |
| T18 | `backtest/metrics.py`, `backtest/report.py` | Done |
| T19 | `execution/paper_broker.py` | Done |
| T20 | `risk/risk_manager.py`, `execution/order_manager.py`, `execution/kite_broker.py` | Done |
| T21 | `live/scheduler.py`, `live/runner.py`, `live/reconcile.py` | Done |
| T22 | `alerts/telegram.py` | Done |
| T23 | `cli.py` (all commands), `tests/integration/test_golden.py`, `pyproject.toml`, `README.md` | Done |

Detailed reference docs: `tasks/architecture.md` (T01–T03 core layer),
`tasks/data_layer.md` (T04–T06 data layer), `tasks/indicators.md`
(T07 indicators), `tasks/regime.md` (T08 regime engine),
`tasks/strategies.md` (T09 strategy base & registry),
`tasks/orb_breakout.md` (T10 S1 ORB), `tasks/rsi2_reversion.md` (T11 S2
RSI2-Dip + universe builder), `tasks/ema_trend.md` (T12 S3 EMA-Trend), and
`tasks/risk_limits.md` (T13 position sizer & limits), each a
module-by-module API summary.

## Environment

Virtualenv lives at `tradingbot/.venv` (Python 3.11). Was missing at the start
of this session — recreated with:

```bash
cd tradingbot
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Run tests with `source .venv/bin/activate && python -m pytest -q`.

Note: `ruff`/`mypy` are referenced by the global coding-style rules but are
**not** declared in this project's `pyproject.toml` `[project.optional-dependencies].dev`
(only `pytest`/`pytest-cov`). Not installed — flag if CI expects them.

## T05 — Historical data store

- `data/historical_store.py`: parquet read/write (`read_candles`,
  `write_candles`, `get_candles`), gap detection (`gap_report`), chunked +
  rate-limited Kite fetch (`fetch_historical`, `download_candles`), and
  back-adjusted continuous-futures stitching (`stitch_continuous_series`,
  `build_continuous_future`, Panama method).
- Storage: `{parquet_dir}/candles/{exchange}/{symbol}/{timeframe}.parquet` as
  float64 OHLC + int64 volume DataFrames with an IST DatetimeIndex named
  "ts" — **not** the Decimal `Candle` model (PLAN GAP, documented in the
  module docstring; `Candle` remains the live accounting representation).
- `cli.py`: `download-data instruments` (instrument-master snapshot) and
  `download-data candles --symbols ... --exchange ... --timeframe ... --start ... --end ...`.
  Credential/network construction isolated in `_build_kite_client` so
  `_cmd_*` functions are unit-testable with a fake Kite client.
- PLAN GAP: `build_continuous_future` takes a caller-supplied chronological
  contract roster — Kite's instrument master only lists currently-tradeable
  contracts, so a 2019–2026 roster can't be derived from one snapshot.

## T06 — VIX, FII flows, ban list, earnings calendar

- `data/vix.py`: thin wrapper over `historical_store` for the INDIA VIX
  instrument (`download_vix`, `get_vix_series`, `latest`), plus
  `vix_regime()` (LOW/NORMAL/HIGH/PANIC per Section 1.4 thresholds).
- `data/nse_public.py`: `create_session()` does the NSE cookie warm-up
  (GET homepage first). FII/DII daily flows (`download_fii_dii`,
  `fii_net_flow_5d`, `fii_bias` — POSITIVE/NEGATIVE/NEUTRAL at ±3,000cr),
  F&O ban list (`download_fo_ban_list`, `get_fo_ban_list`,
  `is_in_ban_list`), and index constituents (`download_index_constituents`,
  `get_index_constituents`). Each endpoint is split into `fetch_*_raw` (I/O)
  + `parse_*` (pure) so shape changes only touch the parser; `download_*`
  caches to parquet under `{parquet_dir}/nse/` and falls back to cache with
  a logged warning on any fetch/parse error. `fii_bias(None)` → NEUTRAL +
  warning, per the plan's degrade-gracefully edge case.
- `data/earnings_calendar.py`: same fetch/parse/cache pattern for NSE's
  corporate-results calendar; exposes `latest(symbol, as_of)` and the pure
  `is_within_earnings_window(symbol, d, calendar, buffer_days)` helper for
  S2's universe filter (`earnings_buffer_sessions: 2` in
  `config/universe.yaml`).
- NOTE: NSE endpoint URLs/shapes (`fiidiiTradeReact`, `fo_secban.csv`,
  `equity-stockIndices`, `corporate-results`) are based on documented public
  NSE endpoints but are **untested against live NSE** (no network access in
  this environment) — `parse_*` functions are unit-tested against
  hand-written fixtures matching the documented shapes. Verify against a
  real response before relying on this in paper/live.

## T07 — Indicators

`indicators/ta.py`: `sma`, `ema`, `rsi`, `true_range`, `atr`, `adx`,
`supertrend`, `vwap` — pure, vectorised over candle DataFrames. 18 tests in
`tests/indicators/test_ta.py`. Full module-by-module detail in
`tasks/indicators.md`.

## T08 — Regime engine

`regime/regime_engine.py`: `compute(as_of, nifty_daily, vix_close,
fii_flow_5d, events, expiry_instruments=(), prev_trend_regime=RANGING) ->
RegimeState` — pure, builds the daily `RegimeState` (Section 1.4) from
pre-loaded NIFTY daily candles (`ta.sma`/`ta.adx`), the latest VIX close
(`data/vix.vix_regime`), rolling FII flow (`data/nse_public.fii_bias`),
`events.yaml` blackout dates, and an expiry-instrument list. Also exposes
`expiring_underlyings(instruments, as_of)` — pure filter over an
`InstrumentMaster`-loaded `Instrument` list for FUTURES expiring on `as_of`.
15 tests in `tests/regime/test_regime_engine.py`. Full detail in
`tasks/regime.md`.

- ADX hysteresis (TRENDING ≥ 25, reverts to RANGING only < 20, holds `prev`
  in the 20–25 band and during warm-up) implemented as `_trend_regime()`.
  PLAN GAP: persisted-state requirement deferred via injectable
  `prev_trend_regime` param until T16's journal exists — see `tasks/regime.md`.
- PLAN GAP: `RegimeState.fii_net_flow_5d` (non-Optional `Decimal`) gets
  `Decimal("0")` when T06's `fii_net_flow_5d()` returns `None` (<5 cached
  sessions) — consistent with `fii_bias(None) == NEUTRAL`.

## T09 — Strategy base & registry

- `strategies/base.py`: `StrategyContext` (frozen dataclass — `clock`,
  `regime: RegimeState`, `positions: tuple[Position, ...]` read-only,
  `candles: Mapping[str, pd.DataFrame]` in T05's historical_store shape,
  `params: BaseModel`) and `Strategy` (ABC) with `name`/`params_model`
  ClassVars and lifecycle hooks `on_session_start(ctx)`, `on_candle(ctx,
  candle)`, `on_eod(ctx)`, `on_fill(ctx, fill)` each defaulting to `[]`.
- `strategies/registry.py`: `@register(name)` decorator (idempotent
  re-registration of the same class; `DuplicateStrategyError` for a
  different class under the same name), `discover_strategies()`
  (`pkgutil.iter_modules` auto-import, skipping `base`/`registry`),
  `get_strategy_class`/`registered_names`, and `build_strategies(strategy_blocks:
  dict[str, StrategyBlock]) -> dict[str, Strategy]` — instantiates enabled
  blocks with validated `params_model`, raises `StrategyNotFoundError` for
  an enabled-but-unregistered name (fail fast at startup).
- 12 tests in `tests/strategies/`. Full detail in `tasks/strategies.md`.

## T10 — S1 ORB

- `strategies/orb_breakout.py`: `OrbBreakoutParams` (validated against
  `strategies.yaml`'s `ORB_15.params`, 11 fields) + `OrbBreakoutStrategy`
  (`@register("ORB_15")`), per-instrument/per-day `_DayState` (frozen
  dataclass, `dataclasses.replace`-only).
  - OR formation: first `or_candle_count` (3) candles of the session build
    `or_high`/`or_low`/`or_range`(R)/`v_or`; if the first candle isn't the
    09:15 session-open bar (data gap), the instrument is OFF for the day.
  - Pre-conditions evaluated once at OR completion: OR width in
    `[or_pct_min, or_pct_max]` of `P_prev`, VIX close in [12, 28], not an
    expiry-day instrument, not an event blackout day.
  - Entries: 5-min close breakout of OR with volume ≥
    `volume_multiplier`×`V_OR`, marketable-limit ref price (±0.05%), SL at
    opposite OR boundary, TP at entry ±`take_profit_r`×R, capped at one
    long + one short per day via `entries_done` (also covers
    no-re-entry-after-stop-out), 13:00 entry cutoff on candle-close time.
  - Breakeven: independent of the cutoff, reads `ctx.positions` and emits a
    MODIFY moving the stop to `avg_entry_price` once price has moved
    `breakeven_r`×R in favour.
  - PLAN GAP: added `StrategyContext.instrument_map: Mapping[str,
    Instrument] = {}` (default-valued, `strategies/base.py`) — strategies
    can't import the instrument master but `Signal.instrument` needs
    `tick_size`/`lot_size`/`kite_token`; caller (T17/T21) must populate it.
  - PLAN GAP: expiry-day pre-condition uses `ctx.regime.expiry_instruments`
    as a proxy for "today is the weekly index-options expiry day" since
    strategies can't read the instrument master directly — review date
    semantics once T17/T21 land.
  - NOTE: ATR(14) is computed (per Section 1.1's indicator list) and
    surfaced in entry `Signal.reason` for `trades.csv`, but not used for
    gating/sizing — no rule references it.
- 20 tests in `tests/strategies/test_orb_breakout.py`. Full detail in
  `tasks/orb_breakout.md`.

## T11 — S2 RSI2-Dip

- `strategies/rsi2_reversion.py`: `Rsi2ReversionParams` (validated against
  `strategies.yaml`'s `RSI2_REVERSION.params`, 11 fields) +
  `Rsi2ReversionStrategy` (`@register("RSI2_REVERSION")`). Daily-candle,
  `on_eod`-only: `exits = _evaluate_exits(ctx)`, then
  `entries = _evaluate_entries(ctx, exited_symbols)`, returns `exits + entries`.
  - Exits: SMA5 cross-above (`Close > SMA5`), else `holding_days_max`(7)
    trading-day time stop, else no exit. The ATR hard stop is carried as the
    ENTRY signal's `stop_price` (`Position.initial_stop_price`), not
    re-emitted — GTT placement is T17/T20.
  - Entries: candidates are `ctx.universe` symbols without an open position
    passing Close>SMA200, RSI2<`rsi_entry_threshold`(10),
    `consecutive_down_closes`(2) strictly-decreasing closes, and the regime
    gate. Ranked by `(rsi2, -traded_value)` — lowest RSI2 first, ties by
    higher 20-day median traded value. `available_slots =
    max_concurrent_positions - (held - exited)` computed within the same
    `on_eod` call (post-exit-count edge case).
  - Regime gate: `vix_close <= vix_max` AND NOT (`fii_bias == NEGATIVE` AND
    `nifty_close < nifty_sma200`).
  - PLAN GAP: added `StrategyContext.universe: frozenset[str] = frozenset()`
    (default-valued, `strategies/base.py`) — the dynamic weekly NIFTY-100
    universe, computed by `universe.universe_builder.build_universe` and
    passed in by the caller (T17/T21). Held positions remain manageable via
    `candles`/`positions`/`instrument_map` regardless of `universe`
    membership (the "stock leaves NIFTY 100 while held" edge case).
  - PLAN GAP: `RegimeState.nifty_sma200 is None` (200-day warm-up) — the
    bear-regime half of the gate short-circuits to not-blocking, consistent
    with T08's other warm-up defaults.
  - NOTE: no dedicated exit-side marketable-limit offset in Section 1.2;
    reused `entry_limit_offset_pct` symmetrically (subtract for the sell
    side).
- `universe/universe_builder.py` (new top-level package, parallel to
  `regime/regime_engine.py`): `build_universe(as_of, candidates, candles,
  config, *, ban_list=(), earnings_calendar=None, circuit_hit_symbols=(),
  upcoming_ex_date_symbols=(), banned_until=None) -> frozenset[str]`. Applies
  ban-list/circuit/ex-date/`banned_until` exclusions, liquidity filter
  (price > `min_price_inr`, 20-day median traded value ≥
  `min_median_daily_value_crore` crore), and the earnings-window exclusion
  (`data.earnings_calendar.is_within_earnings_window`). Lives outside
  `strategies/` so it may import `data.*` pure helpers (Section 2.2 only
  restricts `strategies.*`).
  - PLAN GAP: `circuit_hit_symbols`, `upcoming_ex_date_symbols`, and
    `banned_until` are caller-precomputed — no T01-T10 data module computes
    circuit-hit detection or a corporate-actions/ex-date calendar yet;
    `banned_until` (60-day post-circuit re-entry ban, `circuit_ban_days`)
    belongs in T16's journal.
- 17 tests in `tests/strategies/test_rsi2_reversion.py`, 12 tests in
  `tests/universe/test_universe_builder.py`. Full detail in
  `tasks/rsi2_reversion.md`.

## T12 — S3 EMA-Trend

- `strategies/ema_trend.py`: `EmaTrendParams` (validated against
  `strategies.yaml`'s `EMA_TREND.params`, 13 fields, plus a 14th
  `pre_event_buffer_sessions=2` defaulted in code — not in the yaml, see
  PLAN GAP below) + `EmaTrendStrategy` (`@register("EMA_TREND")`).
  Daily-candle, `on_eod`-only, per instrument: if a position is open ->
  rollover, else signal-exit, else trailing-stop; if no position -> entry.
  - Rollover: if `symbol in ctx.regime.expiry_instruments` (T10's expiry-day
    proxy) and `ctx.next_month_instrument_map[symbol]` is present, emits an
    EXIT (current-month, `ref_price=last_close`) + ENTRY (next-month, same
    side/qty, `stop_price=position.current_stop_price` carried over) pair —
    "two fills, one logical position". Skipped (returns `[]`, falls through
    to signal-exit/trailing-stop) if either condition is missing.
  - Signal exit: opposite EMA(20)/EMA(50) cross today (BUY+crossed-below or
    SELL+crossed-above) -> EXIT at `last_close * (1 ∓
    entry_limit_offset_pct)` (reused symmetrically, no dedicated exit offset
    in Section 1.3, same convention as T11).
  - Trailing stop: Supertrend(10,3) "never loosens" -
    `max(current_stop, supertrend)` for BUY / `min(...)` for SELL,
    tick-rounded; `None` (no MODIFY) if unchanged or Supertrend is `NaN`.
  - Entry: not in the pre-event window, ADX(14) >= 22, and EMA20/EMA50
    crossed within `cross_lookback_sessions`(3) sessions with today's Close
    on the EMA20 side of that cross (`_crossed_recently`). Stop = entry ∓
    `2 × ATR(14)`, carried as the ENTRY signal's `stop_price`
    (`Position.initial_stop_price`, same convention as T10/T11).
  - PLAN GAP: `_in_pre_event_window` computes "no new entries in the 2
    trading days before Union Budget/election results" directly from
    `ctx.events.union_budget_dates`/`election_result_dates` +
    `core.calendar.n_trading_days_before`, rather than reusing
    `RegimeState.is_event_blackout` (T08's flag is exact-date and
    all-events — narrower and wider than Section 1.3's guard,
    respectively). Resolves the T11 "What's next" PLAN GAP candidate by
    choosing the `StrategyContext` addition over a new `RegimeState` field.
  - PLAN GAP: added `StrategyContext.next_month_instrument_map:
    Mapping[str, Instrument] = {}` and `StrategyContext.events:
    EventsConfig` (both default-valued, `strategies/base.py`) — needed for
    rollover's next-month contract and the event guard's date lists
    respectively. Both importable by `strategies.*` (Section 2.2 only
    restricts `data`/`execution`/`alerts`). Caller (T17/T21) populates them.
  - NOTE: rollover's "at market" leg has no marketable-limit offset, so
    `ref_price=last_close` is diagnostic; the new position's stop carries
    over from `position.current_stop_price` rather than being recomputed
    from ATR (would need the next-month contract's own price history).
- 16 tests in `tests/strategies/test_ema_trend.py`: long/short entry signal
  (ref/stop math against real `ta.atr`), no entry when ADX < threshold
  (cross present but chop), no entry when the cross is older than
  `cross_lookback_sessions`, no entry in the pre-event window, no entry when
  a position is already open, opposite-cross signal exit for both sides,
  Supertrend trailing-stop tighten/no-loosen for both sides (against real
  `ta.supertrend`), rollover EXIT+ENTRY pair and rollover-skipped, plus
  registration and `strategies.yaml` params validation. Full detail in
  `tasks/ema_trend.md`.

## T13 — Position sizer & limits

- `risk/position_sizer.py`: `size_position(signal, *, equity, risk) ->
  SizingResult` (Section 3.2). `risk_amount = risk_per_trade_pct × equity`;
  `per_unit_risk = |ref_price - stop_price|` (veto if `None` or `<= 0`).
  Futures (`instrument_type == FUTURES`, i.e. S1/S3):
  `lots = floor(risk_amount / (per_unit_risk × lot_size))`, veto if
  `lots == 0` ("never round up to 1 lot"). Cash equity (S2):
  `qty = floor(risk_amount / per_unit_risk)`, capped at
  `single_stock_notional_cap_pct × equity` notional, veto if the capped
  qty's risk `< min_risk_fraction × risk_amount` ("too small to matter").
  `_floor_div` uses `Decimal.to_integral_value(ROUND_FLOOR)`.
- `risk/limits.py`:
  - `check_margin(...) -> LimitResult` (Section 3.2 margin paragraph): three
    independent post-trade gates — order margin `<= margin_per_order_pct ×
    free_margin`, total margin used `<= margin_utilisation_max_pct ×
    total_margin_available`, gross futures notional `<=
    futures_notional_max_multiple × equity`. All "projected" figures are
    computed by the caller (portfolio/broker, T16/T20).
  - `check_exposure_caps(signal, *, open_positions, risk, sector_map=None)
    -> LimitResult` (Section 3.4): total-positions cap (8); CONFLICT veto
    (same `instrument.underlying or instrument.symbol` already held, any
    strategy); per-bucket sub-caps (S1<=2, S2<=5, S3<=2) via
    `_STRATEGY_BUCKET`; S2 sector cap (2-of-5) via `sector_map`.
  - `CircuitBreakerState` (frozen dataclass: `daily_halted`,
    `weekly_halted`, `monthly_halted`) +
    `evaluate_circuit_breakers(state, *, day_pnl_pct, week_pnl_pct,
    month_pnl_pct, risk) -> CircuitBreakerState` — latches breaches against
    -3%/-6%/-10% (Section 3.3), never auto-clears. `is_trading_halted`,
    `reset_daily_halt`, `reset_weekly_halt`, `reset_monthly_halt` (each
    `dataclasses.replace`, clears one flag).
  - PLAN GAP: `_STRATEGY_BUCKET = {"ORB_15": "S1", "RSI2_REVERSION": "S2",
    "EMA_TREND": "S3"}` is hardcoded (risk.yaml's comments name this mapping
    but no config object encodes it); `check_exposure_caps` raises
    `ValueError` for any other `strategy_name`.
  - PLAN GAP: `sector_map` has no real data source yet (T11's universe
    builder doesn't capture NSE sector) — defaults to `{}`, disabling the
    sector cap until a symbol->sector mapping is built.
  - PLAN GAP: `reset_monthly_halt`'s `HALT_MONTH`-flag-file check is I/O and
    deferred to `risk/risk_manager.py` (not yet built); `CircuitBreakerState`
    persistence across restarts is deferred to `portfolio/persistence.py`
    (T16).
- `risk/risk_manager.py` (Signal -> ApprovedOrder|Veto + watchdog) is **not**
  part of T13 — composes `position_sizer`/`limits` with live
  portfolio/broker state once T16-T21 exist.
- 30 tests: 9 in `tests/risk/test_position_sizer.py`, 21 in
  `tests/risk/test_limits.py`. 100% coverage on `risk/`. Full detail in
  `tasks/risk_limits.md`.
- Code-reviewer agent run after initial implementation (1 HIGH, 3 MEDIUM, 1
  LOW finding, all addressed): `check_exposure_caps`'s docstring now
  documents the caller-batch contract for CONFLICT/sub-caps; the
  `_STRATEGY_BUCKET` `ValueError` has an explanatory comment; added
  min_risk_fraction and circuit-breaker exact-threshold boundary tests
  (368/368 passing project-wide); replaced the 11 duplicated
  `Decimal(str(risk.X))` conversions with a shared private `_dec()` helper in
  each module.

## T14 — Cost model

- `backtest/costs.py`: `compute_cost(instrument_type, side, product, value,
  trade_date, cost_config) -> CostBreakdown` — pure, dispatches to one of
  three private helpers (`_equity_delivery_cost`, `_equity_intraday_cost`,
  `_futures_cost`) keyed by `(instrument_type, product)`.
- STT rounded to nearest rupee via `ROUND_HALF_UP` (`_round_stt` helper).
- Brokerage cap `min(rate × V, ₹20)` applied per-fill in `_brokerage_capped`.
- Futures STT: sell-only, date-selected via `FuturesCostConfig.stt_sell_rate`.
- PLAN GAP (DP charge deduplication): documented in module docstring — the
  pure function adds ₹15.93 on every delivery sell fill; the backtest engine
  (T17) must deduplicate by (scrip, trade_date) to charge once per scrip per
  calendar day.
- 30 tests in `tests/backtest/test_costs.py` covering all three profiles,
  both STT boundary dates, brokerage cap, STT rounding, GST composition,
  and `CostBreakdown.total` sanity. 398/398 passing project-wide.

## T15 — Slippage & backtest broker

- `execution/broker.py`: `Broker` ABC — `place`, `modify`, `cancel`,
  `positions`, `margins`, `orderbook` (Section 2.4, 2.5).
- `backtest/slippage.py`: `SlippageBucket` enum (FUTURES 2 bps, TOP10 5 bps,
  STANDARD 10 bps); `classify_instrument`, `apply_slippage`,
  `fill_at_open` (MARKET → open + slippage), `fill_stop` (gap-through or
  range trigger + slippage), `fill_tp_limit` (range through by ≥ 1 tick, no
  slippage); `LiquidityRejectError` (order qty > 5% of bar volume).
- `execution/backtest_broker.py`: `BacktestBroker(Broker)` — `place`
  (MARKET → pending; SL/LIMIT → resting), `process_bar(bar, fill_ts)`
  (resting first → MARKET second; SL beats TP on same bar), `modify`,
  `cancel`; fills include `cost_breakdown` and `slippage_bps`.
- PLAN GAP (1-bar stop gap): stops placed after an entry fill within the same
  `process_bar` call are not checked until the next bar — documented in
  `backtest_broker.py` module docstring.
- 34 tests in `tests/backtest/test_slippage.py`, 25 in
  `tests/execution/test_backtest_broker.py`. 457/457 passing project-wide.

## T16 — Portfolio & persistence

- `portfolio/portfolio.py`: `Portfolio` — tracks open `Position` objects and
  the running equity curve. `apply_fill(fill)` builds/closes positions (FIFO),
  updates realised P&L; `unrealised_pnl(prices)` marks open positions to
  market. `equity(prices)` = cash + unrealised P&L. All mutations via
  `dataclasses.replace` (immutable pattern).
- `portfolio/persistence.py`: `save_portfolio(portfolio, path)` /
  `load_portfolio(path)` — JSON-serialised snapshot of open positions +
  realised P&L for crash recovery across restarts. Also persists
  `CircuitBreakerState` so halts survive restarts (addressing the T13 PLAN
  GAP for `reset_monthly_halt`).

## T17 — Backtest engine

- `backtest/engine.py`: `BacktestEngine(inp: BacktestInput).run() ->
  BacktestResults`. Bar-by-bar replay, 5-min unified clock; S2/S3 fire
  `on_eod` after last bar, their MARKET orders fill at next session open.
- Key design decisions:
  - `_squareoff_intraday(bar_ts)`: cancels SL/TP and places MARKET exits at
    bar_ts + 5min + 5s for all S1 positions when bar_close >= 15:12 IST.
  - `_squareoff_order_ids: set[str]`: tracks squareoff order IDs so fills
    get `ExitReason.EOD_SQUAREOFF` (not `SIGNAL_EXIT`).
  - `_verify_no_lookahead()`: raises `RuntimeError` if any `fill.ts <=
    order.ts_created` (Section 4.4 sanity check).
  - DP charge dedup: `_dp_charged: set[tuple[str, date]]` ensures ₹15.93
    only charged once per scrip per calendar day.
  - `BacktestBroker` patched with `fill_ts > o.ts_created` guard in
    `_process_market()` — ORB signals at candle_close + 5s can't fill on
    the same bar's open timestamp.
- PLAN GAPs: regime computed from prev-day only (no intraday VIX/FII), S2
  universe simplified to close>₹50 filter (caller supplies pre-filtered
  `nifty100_candidates`), EOD signals use pre-squareoff equity for sizing.
- 20 tests in `tests/backtest/test_engine.py`: basics, TP, SL, squareoff,
  lookahead check, no-cost/no-slippage toggles, multi-day equity curve,
  veto-when-no-instrument.

## T18 — Metrics & report

- `backtest/metrics.py`: `compute_metrics(results, initial_capital) ->
  BacktestMetrics` — CAGR (calendar-year), Sharpe (annualised, rf=6.5%),
  max drawdown, win rate, avg R-multiple, profit factor, per-strategy
  breakdown via `StrategyMetrics`.
- `backtest/report.py`: `write_report(results, metrics, output_dir)` —
  writes `trades.csv`, `equity_curve.csv`, `metrics.json`. Decimal values
  serialised as float in JSON.
- 22 tests in `tests/backtest/test_metrics.py`, 8 tests in
  `tests/backtest/test_report.py`.

## T19 — Paper broker

- `execution/paper_broker.py`: `PaperBroker(Broker)` — same interface as
  `BacktestBroker` but delegates to Kite's order APIs (no fill simulation).
  `place` → Kite `place_order`; `cancel` → `cancel_order`; `modify` →
  `modify_order`; `positions()` / `orderbook()` → live Kite state.
- Error handling: Kite `InputException` / `NetworkException` → logged + re-raised.
- Tests use a `FakeKite` stub; no real API calls required.

## T20 — Risk manager, order manager, Kite broker

- `risk/risk_manager.py`: `RiskManager.validate(signal, portfolio, broker) ->
  ApprovedOrder | Veto` — composes `position_sizer`, `check_margin`,
  `check_exposure_caps`, and `evaluate_circuit_breakers` with live
  portfolio/broker state. Logs veto reason to `orders.csv`/Telegram alert.
  Watchdog: flattens positions and cancels orders when a circuit breaker
  first trips.
- `execution/order_manager.py`: sole holder of the `Broker` reference.
  Rate-limits order placement (SEBI 10-order/sec cap), deduplicates signals,
  and routes `ApprovedOrder` → Broker.
- `execution/kite_broker.py`: `KiteBroker(Broker)` — wraps Kite's WebSocket
  for tick data and REST for order management. Used exclusively in live mode.

## T21 — Live scheduler, runner, reconciler

- `live/scheduler.py`: APScheduler-based cron — fires `on_session_start` at
  09:14, `on_candle` every 5 min (09:15–15:30), `on_eod` at 15:31, and
  reconcile at 15:35 IST on trading days only.
- `live/runner.py`: main event loop; wires regime, strategies, risk manager,
  order manager, and portfolio together for paper/live mode.
- `live/reconcile.py`: `reconcile(portfolio, broker)` — diffs internal
  `Portfolio` state against Kite's live position feed; logs and alerts on any
  mismatch. A mismatch is a hard stop: operator must review before next session.

## T22 — Telegram alerts

- `alerts/telegram.py`: `TelegramAlerter` — thin wrapper over the Bot API
  (`sendMessage`). Used by `RiskManager` (veto/circuit-breaker alerts),
  `live/reconcile.py` (mismatch alert), and `live/runner.py` (session
  start/end summary). `FakeTelegramAlerter` stub used in tests.

## T23 — CLI wiring, golden E2E test, packaging

- `cli.py`: all top-level commands wired (`download-data instruments`,
  `download-data candles`, `backtest`, `paper`, `live`, `reconcile`).
- `tests/integration/test_golden.py`: full backtest engine on a 3-day frozen
  fixture; `trades.csv` asserted byte-for-byte against
  `tests/fixtures/golden_trades.csv`. Regenerate golden file if results change
  (see README "Golden E2E Test" section).
- `pyproject.toml`: entry point `tradingbot = tradingbot.cli:app`,
  `import-linter` contract verified (`python -m importlinter`).

## What's next

**Project complete — 657/657 tests passing.**

All backtest → paper → live infrastructure is implemented. Next steps are
operational, not code:

1. Run `python -m tradingbot download-data instruments` to pull today's Kite
   instrument master (requires `KITE_API_KEY` + `KITE_ACCESS_TOKEN` in `.env`).
2. Download ≥ 5 years of NIFTY/BANKNIFTY 5-min and daily candles.
3. Run a full backtest; review `reports/metrics.json` before proceeding.
4. Paper-trade for ≥ 20 consecutive sessions with zero reconcile mismatches.
5. Complete SEBI algo registration (see README "SEBI Algo Registration").
6. Set `ALGO_REGISTRATION_CONFIRMED=true` and run live at half-caps for the
   first month.

## Blockers

None currently. Live Kite credentials / NSE network access are required to
exercise the I/O paths end-to-end (download-data, NSE fetchers) but are not
needed for the test suite, which mocks all I/O boundaries.
