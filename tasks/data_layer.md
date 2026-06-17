# Architecture — Data Layer (T04–T06)

Reference doc for `src/tradingbot/data/`. See `tasks/architecture.md` for the
core layer these modules build on, and `tasks/state.md` for current
progress / what's next.

## `data/instrument_master.py` (T04)

Daily Kite `instruments()` dump → typed `Instrument` objects (T04, 23 tests).

- `_classify`, `_parse_tick_size`, `_parse_lot_size`, `_parse_expiry_str`,
  `_row_to_instrument` — pure row-conversion helpers. PLAN GAPs: Kite reports
  `tick_size=0`/`lot_size=0` for INDICES rows → defaulted to `0.05`/`1`.
  Option rows are not modelled as `Instrument`s (only equities/indices/
  futures are).
- `InstrumentMaster` — in-memory lookup over one dated snapshot:
  - `.get(exchange, symbol)`, `.get_by_token(token)`
  - `.futures_for_underlying(underlying)` — sorted by expiry
  - `.current_month_future(underlying, as_of_date)` — rolls to next month
    the day *after* expiry (still returns the expiring contract on expiry
    day itself)
  - `.monthly_future_expiries(underlying)`
  - `.option_expiry_dates(underlying)`, `.is_option_expiry_day(underlying, d)`
    — feeds S1's "not expiry day" pre-condition (Section 1.1 #3)
- `snapshot_path`, `available_snapshot_dates`, `load_snapshot(dir, as_of)` —
  picks the most recent snapshot on or before `as_of` (handles dated lot-size
  revisions).
- `fetch_and_save_snapshot(kite, dir, as_of)` — I/O boundary; normalises
  Kite's `instruments()` rows for CSV storage.

Storage: `{instrument_master_dir}/{YYYY-MM-DD}.csv`.

## `data/historical_store.py` (T05, 33 tests)

Parquet candle store + Kite historical fetch + continuous futures.

- **Storage**: `{parquet_dir}/candles/{exchange}/{symbol}/{timeframe}.parquet`
  (per-contract) and `{continuous_futures_dir}/{underlying}_{timeframe}.parquet`
  (back-adjusted continuous). Timeframes: `"day"`, `"5minute"`.
- **PLAN GAP**: candles are float64 OHLC + int64 volume pandas DataFrames
  with a tz-aware (IST) `DatetimeIndex` named `"ts"` — *not* the Decimal
  `Candle` model. `Candle` remains canonical for live order/fill/accounting;
  revisit if backtest precision ever needs Decimal candles.
- **Read/write**: `read_candles`, `get_candles(start, end)`, `write_candles`
  (incremental merge, new rows win on timestamp collision, sorted + deduped).
- **Gap detection**: `gap_report(start, end)` — missing trading days ("day")
  or missing 09:15–15:25 5-min bars ("5minute"), per `core/calendar`.
- **Kite fetch**: `fetch_historical` chunks by `_MAX_DAYS_PER_REQUEST`
  (`day`: 2000, `5minute`: 100) and sleeps `1/3s` between chunks (3 req/s
  limit, `sleep_fn` injectable for tests). `download_candles` = fetch + merge
  into store.
- **Continuous futures** (Panama back-adjustment):
  `roll_date_for_expiry(expiry)` = trading day before expiry (Section 1.3).
  `stitch_continuous_series(contract_frames, roll_dates)` — pure: shifts each
  earlier contract segment by the cumulative close-price gap at each roll so
  OHLC are continuous (volume untouched). `build_continuous_future(...)`
  persists the result.
  - **PLAN GAP**: the chronological contract roster is caller-supplied —
    Kite's instrument master only lists currently-tradeable contracts, so a
    2019–2026 roster can't be derived from one snapshot. Roster-sourcing
    strategy is deferred.
- **Data quality**: `detect_price_anomalies(df, threshold_pct=20.0)` — flags
  bar dates with |close-over-close change| ≥ threshold (sanity check only;
  Kite EOD equity data is already split/bonus-adjusted).

## `src/tradingbot/cli.py` (T05, 6 tests)

`download-data instruments` (instrument-master snapshot) and
`download-data candles --symbols ... --exchange ... --timeframe ... --start
... --end ...`. `_build_kite_client` is the single credential/network
touchpoint (raises `EnvironmentError` if `KITE_API_KEY`/`KITE_ACCESS_TOKEN`
missing); `_cmd_download_instruments`/`_cmd_download_candles` take a `kite`
client as a parameter so they're testable with fakes.

## `data/vix.py` (T06, 5 tests)

Thin wrapper over `historical_store` for the INDIA VIX index instrument
(same `{parquet_dir}/candles/NSE/INDIA_VIX/day.parquet` layout — nothing
VIX-specific about storage).

- `download_vix(kite, parquet_dir, instrument, start, end)` /
  `get_vix_series(parquet_dir, start, end)` / `latest(parquet_dir, as_of=None)`
- `vix_regime(vix_close)` — LOW < 13; NORMAL 13–20; HIGH 20.01–28; PANIC > 28
  (Section 1.4, exact boundaries).

## `data/nse_public.py` (T06, 14 tests)

No-auth nseindia.com endpoints. Every endpoint follows
`fetch_*_raw` (I/O) / `parse_*` (pure) / `download_*` (cache to parquet under
`{parquet_dir}/nse/`, falls back to cache + logs a warning on any
fetch/parse error — NSE shapes "change occasionally" per the plan, so a
shape change only requires updating the matching `parse_*`).

- `create_session(user_agent)` — `requests.Session` warmed up by GETting the
  NSE homepage first (cookie requirement for `/api/*`).
- **FII/DII flows**: `download_fii_dii`, `read_fii_dii`, `latest_fii_dii`,
  `fii_net_flow_5d(parquet_dir, as_of)` (rolling 5-session sum, ₹ crore;
  `None` if <5 cached sessions), `fii_bias(net_flow_5d)` — POSITIVE > +3,000;
  NEGATIVE < −3,000; else NEUTRAL; `None` → NEUTRAL + logged warning (Section
  1.4 / T06 degrade-gracefully edge case).
- **F&O ban list**: `download_fo_ban_list`, `get_fo_ban_list`,
  `is_in_ban_list(symbol, parquet_dir, as_of)` — dated snapshots, falls back
  to most recent on/before `as_of`.
- **Index constituents**: `download_index_constituents`,
  `get_index_constituents(parquet_dir, index, as_of)` — same dated-snapshot
  pattern (feeds S2's NIFTY 100 universe, T11).
- **NOTE (unverified)**: endpoint URLs (`fiidiiTradeReact`, `fo_secban.csv`
  on `nsearchives.nseindia.com`, `equity-stockIndices`) are documented public
  NSE endpoints but untested against live NSE (no network in this dev
  environment). `parse_*` functions are unit-tested against hand-written
  fixtures matching the documented shapes — verify against a real response
  before paper/live.

## `data/earnings_calendar.py` (T06, 9 tests)

Same fetch/parse/cache pattern as `nse_public.py`, for NSE's corporate
results/board-meeting calendar (`/api/corporate-results`, same NOTE re:
unverified shape).

- `download_earnings_calendar(session, parquet_dir)` /
  `read_earnings_calendar(parquet_dir)`
- `latest(parquet_dir, symbol, as_of)` — next scheduled earnings date on/after
  `as_of`, or `None`.
- `is_within_earnings_window(symbol, d, calendar, buffer_days)` — **pure**,
  given an in-memory calendar DataFrame. Used by S2's universe builder (T11)
  to exclude stocks within `earnings_buffer_sessions` (= 2,
  `config/universe.yaml`) trading sessions of a result.

## Test summary

228/228 passing as of T06 completion (`python -m pytest -q` from
`tradingbot/` with `.venv` activated).
