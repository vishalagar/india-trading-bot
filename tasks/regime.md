# Architecture — Regime Engine (T08)

Reference doc for `src/tradingbot/regime/regime_engine.py`. See
`tasks/architecture.md` for the core layer, `tasks/data_layer.md` for the
data-layer inputs, `tasks/indicators.md` for `indicators/ta.py`, and
`tasks/state.md` for current progress / what's next.

## `regime/regime_engine.py` (T08, 15 tests)

Pure (Section 2.2) — `compute()` and `expiring_underlyings()` take
already-loaded data and do no network/clock/env access. The caller (live
runner / backtest engine) loads NIFTY daily candles, the latest India VIX
close, the rolling FII flow, the instrument-master snapshot, and
`events.yaml` before calling in.

- `compute(as_of, nifty_daily, vix_close, fii_flow_5d, events,
  expiry_instruments=(), prev_trend_regime=RANGING) -> RegimeState`
  (Section 1.4):
  - `nifty_close` — close of the `as_of` bar in `nifty_daily` (raises
    `ValueError` if no bar dated `as_of`).
  - `nifty_sma200` / `adx_value` — `ta.sma(close, 200)` /
    `ta.adx(df, 14)["adx"]` at `as_of`; `None` during warm-up (NaN).
  - `vix_regime` / `fii_bias` — delegate to `data/vix.vix_regime()` /
    `data/nse_public.fii_bias()` (T06, already implemented).
  - `is_event_blackout` — `events.is_blackout(as_of)` (RBI/Budget/election
    dates from `events.yaml`).
  - `expiry_instruments` — passed through verbatim from the caller (see
    `expiring_underlyings` below).
- `_trend_regime(adx_value, prev) -> TrendRegime` — ADX(14) hysteresis
  (Section 1.4): TRENDING once ADX ≥ 25, reverts to RANGING only once ADX <
  20; in the 20–25 band *and* during ADX warm-up (`adx_value is None`), holds
  `prev` unchanged.
  - PLAN GAP: hysteresis state must persist across runs (T16's SQLite
    journal doesn't exist yet), so `compute()` takes `prev_trend_regime` as
    an injectable parameter (defaults to RANGING). The caller persists
    `RegimeState.trend_regime` and feeds it back in as `prev_trend_regime`
    next session. Revisit once T16 lands.
  - PLAN GAP: `RegimeState.fii_net_flow_5d` is non-`Optional` `Decimal`, but
    `fii_net_flow_5d()` (T06) returns `None` when <5 sessions are cached.
    `compute()` maps `None` → `Decimal("0")`, consistent with the
    `fii_bias(None) == NEUTRAL` degrade-gracefully behaviour.
- `expiring_underlyings(instruments, as_of) -> list[str]` — sorted,
  de-duplicated `underlying`s of FUTURES `Instrument`s whose `expiry` date
  (IST) equals `as_of`. Caller loads `instruments` from
  `data/instrument_master.py` (T04, e.g. `InstrumentMaster` snapshot's
  futures list) — this function is pure given that list.

## Test summary

261/261 passing as of T08 completion (`python -m pytest -q` from
`tradingbot/` with `.venv` activated). `tests/regime/test_regime_engine.py`
adds 15 tests to the 246 from T01–T07.
