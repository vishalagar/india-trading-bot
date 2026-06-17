# India Trading Bot

Three-strategy algorithmic trading system for NSE: ORB intraday breakout (S1),
RSI2-dip mean reversion on NIFTY 100 equities (S2), and EMA-trend positional
futures (S3). Backtest → Paper → Live pipeline with full cost modelling,
circuit breakers, and SEBI retail-algo compliance.

> **This is an engineering artifact, not investment advice.** Losses are possible.
> Complete the SEBI/broker registration steps before enabling live mode.

---

## One-Command Setup

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

---

## Environment Variables

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

| Variable | Where to get it |
|---|---|
| `KITE_API_KEY` | [kite.zerodha.com/api](https://kite.zerodha.com/api) — create an app, copy API key |
| `KITE_API_SECRET` | Same app page — copy the secret |
| `KITE_ACCESS_TOKEN` | Generated daily via the Kite login flow (see below) |
| `KITE_USER_ID` | Your Zerodha client ID (e.g. `AB1234`) |
| `TELEGRAM_BOT_TOKEN` | Create a bot via [@BotFather](https://t.me/BotFather) |
| `TELEGRAM_CHAT_ID` | Your numeric chat ID (send a message to [@userinfobot](https://t.me/userinfobot)) |

### Kite Access Token (daily)

The Kite access token expires at ~06:00 IST and must be regenerated each morning:

```bash
# The Kite Connect SDK provides a login URL generator:
python -c "
from kiteconnect import KiteConnect
kite = KiteConnect(api_key='YOUR_API_KEY')
print(kite.login_url())
"
# Open the URL, log in, and copy the request_token from the redirect URL.
# Then exchange it:
python -c "
from kiteconnect import KiteConnect
kite = KiteConnect(api_key='YOUR_API_KEY')
data = kite.generate_session('REQUEST_TOKEN_HERE', api_secret='YOUR_SECRET')
print('KITE_ACCESS_TOKEN=' + data['access_token'])
"
# Paste the output into your .env file.
```

---

## SEBI Algo Registration (MANDATORY before live mode)

Under SEBI's retail algo framework (circular Feb-2025), any API-placed order
above the exchange order-rate threshold must run as a **registered algo** with
a tagged Algo ID from a static IP.

Complete all three steps before setting `ALGO_REGISTRATION_CONFIRMED=true`:

1. **Register the algo with your broker (Zerodha):** Log in to the Kite Connect
   developer portal, go to API settings, and register the algo strategy. You
   will receive an Algo ID.
2. **Static IP:** Ensure the server running the bot has a fixed, routable IP
   address. Zerodha requires this for algo orders.
3. **Algo ID in `.env`:** Set `ALGO_ID=<your-registered-algo-id>` in `.env`.

Only then set `ALGO_REGISTRATION_CONFIRMED=true` in `.env`. The bot will refuse
to start in live mode without this flag.

---

## Running the Bot

### Download Data

```bash
# Fetch today's instrument master
python -m tradingbot download-data instruments

# Download 5-min NIFTY futures candles (2019–present)
python -m tradingbot download-data candles \
    --symbols NIFTY24JANFUT \
    --exchange NFO \
    --timeframe 5minute \
    --start 2019-01-01 \
    --end 2024-01-31
```

### Backtest

For a full backtest, use the Python API directly (the CLI provides a smoke-test
wrapper; production backtests load pre-downloaded parquet data):

```python
from datetime import date
from decimal import Decimal
from tradingbot.backtest.engine import BacktestEngine, BacktestInput

inp = BacktestInput(
    candles_5min={"NIFTY": df_5min},       # load from historical_store
    candles_daily={"NIFTY": df_daily, "VIX": df_vix, ...},
    vix_daily=vix_series,
    fii_flows_daily=fii_series,
    instrument_map={"NIFTY": nifty_instrument},
    next_month_instrument_map={},
    nifty100_candidates=frozenset([...]),
    settings=load_settings(),
    start_date=date(2019, 1, 1),
    end_date=date(2026, 1, 1),
    initial_capital=Decimal("1000000"),
)
results = BacktestEngine(inp).run()
```

### Paper Trading (≥ 20 days before going live)

```bash
python -m tradingbot paper
```

Paper mode uses live Kite market data but simulates fills locally. No real
orders are placed. Run for at least 20 consecutive trading days with zero
reconcile mismatches before proceeding to live.

### Live Trading (half-caps for first month)

```bash
# Ensure ALGO_REGISTRATION_CONFIRMED=true is set in .env
python -m tradingbot live
```

**First-month caps:** halve all Section 3 risk caps in `config/risk.yaml` for
the first month of live operation. Restore to full caps only after 20+ live
days with no circuit-breaker trips and zero reconcile errors.

### One-Shot Reconcile

```bash
python -m tradingbot reconcile
```

---

## Build Order (do not skip)

```
Backtest (T01–T18) → Paper ≥ 20 days → Live at half-caps (first month)
```

This order is mandatory. Running live without a stable backtest and paper phase
risks capital loss from undetected strategy bugs.

---

## Running Tests

```bash
source .venv/bin/activate
python -m pytest -q                  # all 657 tests
python -m pytest --cov=src -q        # with coverage report
```

### Golden E2E Test

`tests/integration/test_golden.py` runs the full backtest engine on a frozen
3-day fixture and asserts that `trades.csv` matches `tests/fixtures/golden_trades.csv`
byte-for-byte. Any code change that alters backtest results must consciously
update the golden file:

```bash
rm tests/fixtures/golden_trades.csv
python -m pytest tests/integration/test_golden.py  # regenerates golden file
git add tests/fixtures/golden_trades.csv
git commit -m "chore: update golden file — <explain what changed>"
```

---

## Configuration Files

| File | Purpose |
|---|---|
| `config/settings.yaml` | Mode (backtest/paper/live), capital, timezone, paths |
| `config/strategies.yaml` | Enable/disable strategies, per-strategy params |
| `config/risk.yaml` | All risk numbers (position caps, circuit breakers, stop rules) |
| `config/costs.yaml` | Transaction cost rates (date-aware STT switchovers) |
| `config/events.yaml` | RBI/Budget/election dates (manually updated) |
| `config/universe.yaml` | NIFTY 100 membership fallback + liquidity thresholds |

---

## Architecture

```
Strategies (S1 ORB, S2 RSI2, S3 EMA)
    ↓ Signal
RiskManager (validate → Order or Veto)
    ↓ approved Order
OrderManager (rate-limit, sole Broker holder)
    ↓
Broker [BacktestBroker | PaperBroker | KiteBroker]
```

Strategies never import `execution.*` or `risk.*` — enforced by the
`import-linter` contract in `pyproject.toml`. Run `python -m importlinter` to
verify.
