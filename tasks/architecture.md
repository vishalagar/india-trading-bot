# Architecture — Core Layer (T01–T03)

Reference doc for `src/tradingbot/core/`, the foundation every other module
builds on. Written for continuity between sessions — see `tasks/state.md`
for current progress and what's next.

## `core/enums.py`

String enums shared across the codebase (frozen by convention, never
hardcoded as raw strings elsewhere):

| Enum | Values | Used by |
|---|---|---|
| `Side` | BUY / SELL | `Order`, `Fill`, `Position` |
| `OrderType` | MARKET / LIMIT / SL / SL-M etc. | `Order` |
| `ProductType` | broker product codes (MIS/NRML/CNC) | `Order` |
| `OrderStatus` | order lifecycle states | `Order` |
| `SignalKind` | ENTRY / EXIT signal kinds | `Signal` |
| `InstrumentType` | EQUITY / INDEX / FUTURES | `Instrument` (T04 classification) |
| `Mode` | BACKTEST / PAPER / LIVE | `Settings.app.mode` |
| `VixRegime` | LOW / NORMAL / HIGH / PANIC | Regime engine (T08), `data/vix.py` (T06) |
| `TrendRegime` | TRENDING / RANGING (ADX hysteresis) | Regime engine (T08) |
| `FiiBias` | POSITIVE / NEGATIVE / NEUTRAL | Regime engine (T08), `data/nse_public.py` (T06) |
| `ExitReason` | STOP_LOSS / TAKE_PROFIT / ... / KILL_SWITCH | `Trade` |

## `core/models.py`

Frozen pydantic models. Prices are `Decimal`; live/accounting timestamps are
IST-aware `datetime` (`zoneinfo.ZoneInfo("Asia/Kolkata")`).

- `round_to_tick(price, tick_size)` / `ist_now()` — helpers.
- `Candle` — single OHLCV bar (Decimal prices). **Not** the representation
  used for bulk historical data — see T05's PLAN GAP in
  `data/historical_store.py` (bulk candles are float64 DataFrames; `Candle`
  remains canonical for live order/fill/accounting paths).
- `Instrument` — exchange-traded instrument descriptor (`symbol`,
  `kite_token`, `instrument_type`, `exchange`, `lot_size`, `tick_size`,
  `expiry`, `underlying`). Sourced from the daily instrument master (T04) —
  lot/tick sizes are never hardcoded.
- `Signal`, `Order`, `Fill`, `CostBreakdown`, `Position`, `Trade` — order/
  execution/accounting pipeline models (consumed starting ~T13+).
- `RegimeState` — daily regime snapshot (`vix_regime`, `trend_regime`,
  `fii_bias`, `nifty_close`, `nifty_sma200`, `adx_value`, `vix_close`,
  `fii_net_flow_5d`, `is_event_blackout`, `expiry_instruments`). Produced by
  the regime engine (T08), consumed by all strategies (T10–T12).

## `core/config.py`

Typed settings loader. `load_settings()` reads `config/*.yaml` + `.env` and
returns a validated `Settings` object.

- `DataPaths` — `parquet_dir`, `nse_holidays_file`, `instrument_master_dir`,
  `continuous_futures_dir` (all resolved to absolute paths relative to the
  project root).
- `AppSettings` — `mode` (backtest|paper|live), `capital`, `timezone`,
  `log_level`, `data: DataPaths`, `reports_dir`, `logs_dir`, `nse_user_agent`.
- `StrategyBlock`, `RiskSettings`, `CostConfig` (+ `SttScheduleEntry`,
  `FuturesCostConfig`, `EquityDeliveryCostConfig`, `EquityIntradayCostConfig`),
  `UniverseConfig` (+ `LiquidityFilter`, `UniverseFilters`), `EventsConfig` —
  typed views over `strategies.yaml` / `risk.yaml` / `costs.yaml` /
  `universe.yaml` / `events.yaml`.
- `Settings` — top-level container (`.app`, `.strategies`, `.risk`, `.costs`,
  `.universe`, `.events`, plus `kite_api_key` / `kite_access_token` / etc.
  from `.env`).
- `get_strategy_params(settings, name)` — returns **only** that strategy's
  param block (import-linter enforces strategies never see `.risk`).
- `get_risk_settings(settings)`, `require_live_credentials(settings)` —
  live-mode guard (refuses to start without all required `.env` vars +
  `ALGO_REGISTRATION_CONFIRMED=true`).

## `core/calendar.py`

NSE trading-calendar logic, pure given `nse_holidays.csv`.

- `is_trading_day`, `next_trading_day`, `prev_trading_day`,
  `trading_days_between`, `n_trading_days_before/after`.
- `session_open` / `session_close` — 09:15 / 15:30 IST as tz-aware
  `datetime`.
- `nifty_monthly_expiry(year, month)` / `banknifty_monthly_expiry(year, month)`
  — last Thursday, holiday-adjusted (per Section 1.3; NSE has moved expiry
  weekdays before, so this is never hardcoded as "Thursday" downstream).
- `is_expiry_day(symbol_root, d)`, `is_market_open_at(dt)`.

## `core/clock.py`

`Clock` Protocol (`.now() -> datetime`, IST-aware) with two implementations:
`LiveClock` (wall clock) and `SimClock` (settable, for backtests). All
modules that need "now" take a `Clock` rather than calling `datetime.now()`
directly, so backtests are deterministic.
