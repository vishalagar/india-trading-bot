# Architecture — Indicators (T07)

Reference doc for `src/tradingbot/indicators/ta.py`. See `tasks/architecture.md`
for the core layer, `tasks/data_layer.md` for the data layer these functions
consume, and `tasks/state.md` for current progress / what's next.

## `indicators/ta.py` (T07, 18 tests)

Pure, vectorised functions over the float64 OHLCV candle DataFrames produced
by `data/historical_store.py` (tz-aware IST `DatetimeIndex` named `"ts"`,
columns `open`/`high`/`low`/`close`/`volume`). No network, no clock reads, no
env vars (Section 2.2) — every function is a straight DataFrame/Series in,
DataFrame/Series out.

### Moving averages

- `sma(series, period)` — simple moving average. NaN for the first
  `period - 1` bars (`rolling(window=period, min_periods=period)`).
- `ema(series, period)` — exponential moving average, **SMA(period)-seeded**
  (TA-Lib convention: seed = mean of the first `period` values, then
  `ewm(alpha=2/(period+1), adjust=False)` from there). NaN for the same first
  `period - 1` bars as `sma`, so the two share warm-up length — important for
  S3's EMA20/EMA50 cross detection (no spurious early crosses from
  differing warm-ups).

### Wilder-smoothed indicators

All three share `_wilder_smoothing(series, period, alpha)`: finds the first
`period` non-NaN values of `series` (skipping leading NaNs from `.diff()`/
true-range), seeds with their mean, then `ewm(alpha=alpha, adjust=False)`.
`ema` reuses this helper with `alpha=2/(period+1)`; the indicators below use
`alpha=1/period` (Wilder's constant) — **do not confuse the two alphas**.

- `rsi(close, period=14)` — Wilder RSI. `avg_loss == 0` (including the
  fully-flat-price case where `avg_gain` is also 0) → RSI = 100 by
  convention. # PLAN GAP: documented in the docstring; unreachable for S2's
  RSI2 < 10 entry threshold either way.
- `true_range(df)` — `max(H-L, |H-Cprev|, |L-Cprev|)`. NaN for bar 0 (no
  `Cprev`).
- `atr(df, period=14)` — Wilder ATR = `_wilder_smoothing(true_range(df), period, 1/period)`.
- `adx(df, period=14)` → DataFrame with columns `plus_di`, `minus_di`, `adx`.
  +DM/-DM/TR are each Wilder-smoothed before forming the DI ratios; `adx` is
  the Wilder-smoothed DX. `plus_di`/`minus_di` first valid at index `period`;
  `adx` first valid at index `2*period - 1` (needs `period` valid DX values
  before its own SMA seed). Cross-checked in tests against an independent
  sum-based Wilder reimplementation — the mean-based recursion here and
  Wilder's original sum-based recursion are mathematically equivalent (the
  `period` scaling factor cancels out of the +DI/-DI ratio).

### Supertrend

- `supertrend(df, period=10, multiplier=3.0)` → DataFrame with columns
  `supertrend` (the line value) and `direction` (`+1` = uptrend, line is
  support below price; `-1` = downtrend, line is resistance above price).
  ATR(period) is computed vectorised first; the final-band/flip recursion
  (each bar's final upper/lower band and direction depend on the previous
  bar's) is a Python loop running only over the post-warm-up range
  (`atr_series.first_valid_index()` onward). Golden test includes a
  direction-flip case (down→up) to cover the flip branches.
- S3 consumes `supertrend` directly as the trailing-stop candidate (Section
  1.3: "the stop is the Supertrend(10,3) line ... whichever of {initial
  stop, Supertrend} is tighter ... the stop never loosens" — the
  never-loosens invariant is enforced by the caller, not by this function).

### VWAP

- `vwap(df)` — session-anchored: typical price `(H+L+C)/3` weighted by
  volume, cumulative within each IST calendar day (`df.index.normalize()`
  groups), reset at the start of each session. Used for 5-minute intraday
  data (S1); resets correctly across a multi-day DataFrame.

### Errors

All `period`-taking functions raise `ValueError` if `period < 1`. Series
shorter than `period` return all-NaN (`sma`/`ema`) or propagate all-NaN
through the Wilder helper (`rsi`/`atr`/`adx`/`supertrend`).

## Test summary

246/246 passing as of T07 completion (`python -m pytest -q` from
`tradingbot/` with `.venv` activated). `tests/indicators/test_ta.py` adds 18
tests to the 228 from T01–T06.
