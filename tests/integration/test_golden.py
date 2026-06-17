"""Golden end-to-end backtest test (plan T23).

Runs the complete BacktestEngine on a frozen 3-day fixture dataset and checks
that the output `trades.csv` matches the checked-in golden file byte-for-byte.

GOLDEN FILE PROTOCOL:
- On first run (golden file absent): the engine runs and the output is written
  as the golden file. The test passes with a notice.
- On subsequent runs: the output is compared byte-for-byte. Any change to
  strategy logic, costs, slippage, sizing, or the engine itself that alters
  trade results must be accompanied by a conscious golden-file update.

To update the golden file intentionally:
    DELETE tests/fixtures/golden_trades.csv
    Run the test once — it will regenerate and pass.
    Commit the new golden file with an explanation of what changed and why.

This test intentionally fails on accidental result changes — that is by design,
not a bug.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
import yaml

from tradingbot.backtest.engine import BacktestEngine, BacktestInput
from tradingbot.backtest.metrics import compute_metrics
from tradingbot.backtest.report import write_report
from tradingbot.core.config import (
    AppSettings,
    DataPaths,
    EventsConfig,
    LiquidityFilter,
    RiskSettings,
    Settings,
    StrategyBlock,
    UniverseConfig,
    UniverseFilters,
    _parse_costs,
    _parse_events,
)
from tradingbot.core.enums import InstrumentType
from tradingbot.core.models import Instrument

IST = ZoneInfo("Asia/Kolkata")

_CONFIG_DIR = Path(__file__).parent.parent.parent / "config"
_FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"
_GOLDEN_FILE = _FIXTURES_DIR / "golden_trades.csv"


# ---------------------------------------------------------------------------
# Fixture data builders (3-day frozen dataset)
#
# Day 1: 2024-01-15 (Monday) — ORB signal, TP hit
# Day 2: 2024-01-16 (Tuesday) — ORB signal, SL hit
# Day 3: 2024-01-17 (Wednesday) — ORB signal, squareoff at 15:12
# ---------------------------------------------------------------------------

def _ist(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=IST)


def _make_5min_df(bars: list[tuple]) -> pd.DataFrame:
    records = [
        {"open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": int(v)}
        for _, o, h, l, c, v in bars
    ]
    index = pd.DatetimeIndex([ts for ts, *_ in bars], tz=IST, name="ts")
    return pd.DataFrame(records, index=index)


def _make_daily_df(bars: list[tuple]) -> pd.DataFrame:
    records = [
        {"open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": int(v)}
        for _, o, h, l, c, v in bars
    ]
    index = pd.DatetimeIndex([ts for ts, *_ in bars], tz=IST, name="ts")
    return pd.DataFrame(records, index=index)


def _build_3day_bars() -> list[tuple]:
    """
    3-day ORB fixture:

    Day 0 prev (2024-01-12): close=20000 (P_prev for Day 1)
    Day 1 (2024-01-15): TP hit at 20080+2*80=20240
    Day 2 (2024-01-16): SL hit at 19980
    Day 3 (2024-01-17): squareoff at 15:12
    """
    bars: list[tuple] = []
    # Prev-day close bar
    bars.append((_ist(2024, 1, 12, 15, 25), 20000, 20010, 19990, 20000, 500000))

    # --- Day 1: TP hit ---
    d1 = date(2024, 1, 15)
    bars += [
        (_ist(d1.year, d1.month, d1.day, 9, 15), 19990, 20030, 19980, 20020, 1000),
        (_ist(d1.year, d1.month, d1.day, 9, 20), 20020, 20050, 20010, 20040, 900),
        (_ist(d1.year, d1.month, d1.day, 9, 25), 20040, 20060, 20020, 20045, 1100),
        (_ist(d1.year, d1.month, d1.day, 9, 30), 20060, 20100, 20055, 20080, 2000),
        (_ist(d1.year, d1.month, d1.day, 9, 35), 20080, 20100, 20070, 20090, 600),
        (_ist(d1.year, d1.month, d1.day, 9, 40), 20090, 20150, 20080, 20130, 800),
        (_ist(d1.year, d1.month, d1.day, 9, 45), 20130, 20200, 20120, 20180, 1000),
        (_ist(d1.year, d1.month, d1.day, 9, 50), 20180, 20260, 20170, 20240, 900),
    ]

    # --- Day 2: SL hit ---
    d2 = date(2024, 1, 16)
    bars += [
        (_ist(d2.year, d2.month, d2.day, 9, 15), 19990, 20030, 19980, 20020, 1000),
        (_ist(d2.year, d2.month, d2.day, 9, 20), 20020, 20050, 20010, 20040, 900),
        (_ist(d2.year, d2.month, d2.day, 9, 25), 20040, 20060, 20020, 20045, 1100),
        (_ist(d2.year, d2.month, d2.day, 9, 30), 20060, 20100, 20055, 20080, 2000),
        (_ist(d2.year, d2.month, d2.day, 9, 35), 20080, 20090, 20070, 20075, 600),
        (_ist(d2.year, d2.month, d2.day, 9, 40), 20075, 20085, 20060, 20070, 400),
        (_ist(d2.year, d2.month, d2.day, 9, 45), 20050, 20060, 19970, 19990, 2000),
    ]

    # --- Day 3: squareoff ---
    d3 = date(2024, 1, 17)
    bars += [
        (_ist(d3.year, d3.month, d3.day, 9, 15), 19990, 20030, 19980, 20020, 1000),
        (_ist(d3.year, d3.month, d3.day, 9, 20), 20020, 20050, 20010, 20040, 900),
        (_ist(d3.year, d3.month, d3.day, 9, 25), 20040, 20060, 20020, 20045, 1100),
        (_ist(d3.year, d3.month, d3.day, 9, 30), 20060, 20100, 20055, 20080, 2000),
        (_ist(d3.year, d3.month, d3.day, 9, 35), 20080, 20090, 20075, 20085, 400),
        (_ist(d3.year, d3.month, d3.day, 9, 40), 20085, 20095, 20080, 20090, 300),
    ]
    # Pad to 15:15 (no SL/TP hit)
    h, m = 9, 45
    while not (h == 15 and m >= 15):
        bars.append((_ist(d3.year, d3.month, d3.day, h, m), 20100, 20110, 20090, 20100, 300))
        m += 5
        if m >= 60:
            m = 0
            h += 1
    bars.append((_ist(d3.year, d3.month, d3.day, 15, 20), 20100, 20110, 20090, 20100, 300))

    return bars


def _build_daily_history() -> list[tuple]:
    """250 daily bars ending on 2024-01-17 for regime warm-up."""
    daily: list[tuple] = []
    start = date(2023, 1, 3)
    current = start
    count = 0
    while current <= date(2024, 1, 17) and count < 280:
        if current.weekday() < 5:
            close = 20000 if current >= date(2024, 1, 12) else 19500 + count * 2
            daily.append(
                (_ist(current.year, current.month, current.day, 15, 30),
                 close - 100, close + 100, close - 150, close, 500000)
            )
            count += 1
        current += timedelta(days=1)
    return daily


def _build_settings() -> Settings:
    with open(_CONFIG_DIR / "costs.yaml") as f:
        costs = _parse_costs(yaml.safe_load(f))
    with open(_CONFIG_DIR / "risk.yaml") as f:
        risk = RiskSettings(**yaml.safe_load(f))
    with open(_CONFIG_DIR / "events.yaml") as f:
        events = _parse_events(yaml.safe_load(f))

    orb_params = {
        "or_candle_count": 3, "or_pct_min": 0.0015, "or_pct_max": 0.0060,
        "volume_multiplier": 1.5, "entry_cutoff_hour": 13, "entry_cutoff_minute": 0,
        "take_profit_r": 2.0, "breakeven_r": 1.0,
        "entry_limit_offset_pct": 0.0005, "sl_limit_offset_pct": 0.0010, "atr_period": 14,
    }
    rsi2_params = {
        "rsi_period": 2, "rsi_entry_threshold": 10, "sma_trend": 200, "sma_exit": 5,
        "atr_period": 14, "atr_stop_multiplier": 2.5, "consecutive_down_closes": 2,
        "vix_max": 24, "max_concurrent_positions": 5, "holding_days_max": 7,
        "entry_limit_offset_pct": 0.001,
    }
    ema_params = {
        "ema_fast": 20, "ema_slow": 50, "adx_period": 14, "adx_min_threshold": 22,
        "atr_period": 14, "atr_stop_multiplier": 2.0, "supertrend_period": 10,
        "supertrend_multiplier": 3.0, "cross_lookback_sessions": 3,
        "rollover_hour": 14, "rollover_minute": 30, "entry_limit_offset_pct": 0.0005,
        "sl_limit_offset_pct": 0.001,
    }

    return Settings(
        app=AppSettings(
            mode="backtest", capital=1_000_000, timezone="Asia/Kolkata",
            log_level="WARNING",
            data=DataPaths(
                parquet_dir=Path("data"),
                nse_holidays_file=Path("src/tradingbot/data/nse_holidays.csv"),
                instrument_master_dir=Path("data/instrument_master"),
                continuous_futures_dir=Path("data/continuous"),
            ),
            reports_dir=Path("reports"), logs_dir=Path("logs"), nse_user_agent="test",
        ),
        strategies={
            "ORB_15": StrategyBlock(enabled=True, instruments=["NIFTY"], params=orb_params),
            "RSI2_REVERSION": StrategyBlock(enabled=False, instruments=[], params=rsi2_params),
            "EMA_TREND": StrategyBlock(enabled=False, instruments=["NIFTY"], params=ema_params),
        },
        risk=risk,
        costs=costs,
        events=events,
        universe=UniverseConfig(
            liquidity=LiquidityFilter(min_median_daily_value_crore=100.0, min_price_inr=50.0),
            filters=UniverseFilters(
                circuit_lookback_sessions=5, earnings_buffer_sessions=2,
                ex_date_buffer_days=5, circuit_ban_days=60,
            ),
            index_membership={},
        ),
    )


# ---------------------------------------------------------------------------
# Golden test
# ---------------------------------------------------------------------------

def _run_engine_and_get_trades_csv(output_dir: Path) -> str:
    """Run the backtest and return trades.csv content."""
    bars = _build_3day_bars()
    daily_bars = _build_daily_history()
    df_5min = _make_5min_df(bars)
    df_daily = _make_daily_df(daily_bars)
    dates = pd.date_range("2023-01-01", "2024-02-01", freq="B")
    vix = pd.Series(18.0, index=dates.normalize())
    fii = pd.Series(1000.0, index=dates.normalize())

    nifty = Instrument(
        symbol="NIFTY",
        kite_token=12345,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=25,
        tick_size=Decimal("0.05"),
        expiry=_ist(2024, 1, 25, 15, 30),
        underlying="NIFTY",
    )
    settings = _build_settings()

    inp = BacktestInput(
        candles_5min={"NIFTY": df_5min},
        candles_daily={"NIFTY": df_daily},
        vix_daily=vix,
        fii_flows_daily=fii,
        instrument_map={"NIFTY": nifty},
        next_month_instrument_map={},
        nifty100_candidates=frozenset(),
        settings=settings,
        start_date=date(2024, 1, 15),
        end_date=date(2024, 1, 17),
        initial_capital=Decimal("1000000"),
    )

    results = BacktestEngine(inp).run()
    metrics = compute_metrics(results, Decimal("1000000"))
    write_report(results, metrics, output_dir)

    trades_csv = output_dir / "trades.csv"
    return trades_csv.read_text(encoding="utf-8")


def test_golden_backtest(tmp_path: Path) -> None:
    """Full backtest on 3-day frozen fixture — trades.csv must match golden file.

    On first run: golden file is written; test passes (bootstrap).
    On subsequent runs: output must match byte-for-byte.
    """
    _FIXTURES_DIR.mkdir(exist_ok=True)
    current_output = _run_engine_and_get_trades_csv(tmp_path / "report")

    if not _GOLDEN_FILE.exists():
        # Bootstrap: write the golden file and pass
        _GOLDEN_FILE.write_text(current_output, encoding="utf-8")
        print(
            f"\nGolden file created at {_GOLDEN_FILE}.\n"
            "Commit this file. Future runs will compare against it.\n"
            "To update intentionally: delete the golden file and re-run."
        )
        return  # first run always passes

    expected = _GOLDEN_FILE.read_text(encoding="utf-8")
    if current_output != expected:
        # Produce a helpful diff summary (first 5 differing lines)
        current_lines = current_output.splitlines()
        expected_lines = expected.splitlines()
        diffs = [
            f"Line {i+1}: expected={e!r}  got={c!r}"
            for i, (e, c) in enumerate(zip(expected_lines, current_lines))
            if e != c
        ][:5]
        if len(current_lines) != len(expected_lines):
            diffs.append(
                f"Line count: expected={len(expected_lines)} got={len(current_lines)}"
            )
        diff_summary = "\n  ".join(diffs) or "(unknown diff)"
        pytest.fail(
            f"trades.csv does not match golden file {_GOLDEN_FILE}.\n"
            f"  {diff_summary}\n\n"
            "To update intentionally: delete tests/fixtures/golden_trades.csv and re-run."
        )
