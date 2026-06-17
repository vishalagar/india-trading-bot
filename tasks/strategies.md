# Architecture — Strategy Base & Registry (T09)

Reference doc for `src/tradingbot/strategies/base.py` and
`src/tradingbot/strategies/registry.py`. See `tasks/architecture.md` for the
core layer, `tasks/regime.md` for the regime engine (T08), and
`tasks/state.md` for current progress / what's next.

## `strategies/base.py` (T09)

Pure (Section 2.2) — no network, clock reads, or env vars.

- `StrategyContext` (frozen dataclass) — the "ctx" passed into every
  lifecycle hook. Fields: `clock` (`Clock`, T03), `regime` (`RegimeState`,
  T08, today's snapshot), `positions` (`tuple[Position, ...]`, read-only —
  Section 2.5: strategies cannot place orders), `candles`
  (`Mapping[str, pd.DataFrame]`, T05 `historical_store` shape — float64 OHLC
  + int64 volume, IST `DatetimeIndex` named "ts" — keyed by symbol, history
  up to and including the most recently closed bar), `params` (this
  strategy's validated param block, never `risk.yaml`), `instrument_map`
  (`Mapping[str, Instrument]`, added in T10 — default `{}`; resolved
  current-month-future/equity `Instrument` per symbol, since
  `Signal.instrument` needs `tick_size`/`lot_size`/`kite_token` that only the
  instrument master can supply and strategies cannot import `data.*`. PLAN
  GAP — see `strategies/base.py` docstring; review once T17/T21 land),
  `universe` (`frozenset[str]`, added in T11 — default `frozenset()`;
  symbols currently eligible for *new* S2 entries this week, recomputed
  weekly by `universe.universe_builder.build_universe`. Symbols with open
  positions remain manageable via `candles`/`positions`/`instrument_map`
  even if absent from `universe` — the "stock leaves NIFTY 100 while held"
  edge case. PLAN GAP, same rationale as `instrument_map`; review once
  T17/T21 land), `next_month_instrument_map` (`Mapping[str, Instrument]`,
  added in T11 alongside `events` for T12 — default `{}`; resolved
  next-month-future `Instrument` per symbol, needed for S3's rollover
  (closing the current-month contract and opening the same direction/qty in
  the next-month contract requires a second `Instrument` for the same
  underlying). If a symbol is absent, rollover is skipped for it. PLAN GAP,
  same rationale as `instrument_map`; review once T17/T21 land), `events`
  (`core.config.EventsConfig`, added in T11 — default an empty
  `EventsConfig`; parsed `events.yaml` RBI/Union Budget/election-result
  dates, used by S3's pre-event entry guard via
  `core.calendar.n_trading_days_before`. PLAN GAP, same rationale; review
  once T17/T21 land).
- `Strategy` (ABC) — base class for S1/S2/S3 (T10-T12). Class attrs:
  `name: ClassVar[str]` (set by `@register`, not by the subclass),
  `params_model: ClassVar[type[BaseModel]]` (subclass override — validates
  `strategies.yaml`'s `params` block). `__init__(params, instruments)` stores
  `self.params` and `self.instruments` (as a tuple). Lifecycle hooks
  `on_session_start(ctx)`, `on_candle(ctx, candle)`, `on_eod(ctx)`,
  `on_fill(ctx, fill)` each default to returning `[]`; subclasses override
  only the hooks they need and return `list[Signal]`.
  - NOTE: section 2.1's directory-tree comment also lists a `wants()` hook,
    but section 2.3 (the authoritative description) enumerates exactly the
    four hooks above — implemented per section 2.3.

## `strategies/registry.py` (T09)

- `@register(name)` — class decorator; sets `cls.name = name` and adds the
  class to a module-level `_REGISTRY` dict. Re-registering the *same* class
  under the same name (re-import) is a no-op. Registering a *different*
  class under an already-used name raises `DuplicateStrategyError` (Section
  2.3 edge case: duplicate names).
- `discover_strategies()` — `pkgutil.iter_modules` over
  `tradingbot.strategies`, importing every module except `base` and
  `registry` so their `@register` decorators run. Idempotent
  (`sys.modules` cache). This is how "one new file + one block in
  `strategies.yaml`" works — no existing file is edited to add a strategy.
- `get_strategy_class(name)` / `registered_names()` — lookup helpers;
  `get_strategy_class` raises `StrategyNotFoundError` for unknown names.
- `build_strategies(strategy_blocks: dict[str, StrategyBlock]) ->
  dict[str, Strategy]` — calls `discover_strategies()`, then for each
  *enabled* block validates `block.params` against the registered class's
  `params_model` and instantiates `cls(params=..., instruments=block.instruments)`.
  Disabled blocks are skipped. An enabled name with no registered class
  raises `StrategyNotFoundError` (Section 2.3 edge case:
  enabled-in-yaml-but-missing-module) — fails fast at startup. Takes
  `dict[str, StrategyBlock]` (i.e. `settings.strategies`) rather than the
  full `Settings` object, keeping it decoupled and unit-testable without
  constructing risk/cost/universe config.

## Test summary

273/273 passing as of T09 completion (`python -m pytest -q` from
`tradingbot/` with `.venv` activated). `tests/strategies/test_base.py` and
`tests/strategies/test_registry.py` add 12 tests to the 261 from T01-T08.
