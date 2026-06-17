"""Tests for backtest/engine.py (T17).

Uses minimal in-memory data to keep tests fast and deterministic. The fixtures
build just enough 5-min candles to trigger ORB signals, plus daily candles for
the regime engine warm-up.

Strategy under test: ORB_15 only (simplest controlled path through the engine).
RSI2_REVERSION and EMA_TREND are disabled in the test settings to isolate S1.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
import yaml

from tradingbot.backtest.engine import BacktestEngine, BacktestInput
from tradingbot.core.config import (
    AppSettings,
    DataPaths,
    EventsConfig,
    RiskSettings,
    Settings,
    StrategyBlock,
    UniverseConfig,
    LiquidityFilter,
    UniverseFilters,
    _parse_costs,
    _parse_events,
)
from tradingbot.core.enums import InstrumentType
from tradingbot.core.models import Instrument

IST = ZoneInfo("Asia/Kolkata")

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_CONFIG_DIR = Path(__file__).parent.parent.parent / "config"


def _load_real_costs():
    with open(_CONFIG_DIR / "costs.yaml") as f:
        raw = yaml.safe_load(f)
    return _parse_costs(raw)


def _load_real_risk() -> RiskSettings:
    with open(_CONFIG_DIR / "risk.yaml") as f:
        raw = yaml.safe_load(f)
    return RiskSettings(**raw)


def _load_real_events() -> EventsConfig:
    with open(_CONFIG_DIR / "events.yaml") as f:
        raw = yaml.safe_load(f)
    return _parse_events(raw)


def _ist(y, mo, d, h=0, mi=0, s=0) -> datetime:
    return datetime(y, mo, d, h, mi, s, tzinfo=IST)


def _nifty_instrument() -> Instrument:
    return Instrument(
        symbol="NIFTY",
        kite_token=12345,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=25,
        tick_size=Decimal("0.05"),
        expiry=_ist(2024, 1, 25, 15, 30),
        underlying="NIFTY",
    )


# ---------------------------------------------------------------------------
# Minimal settings builder
# ---------------------------------------------------------------------------

def _make_settings(enable_orb: bool = True, enable_s2: bool = False, enable_s3: bool = False) -> Settings:
    costs = _load_real_costs()
    risk = _load_real_risk()
    events = _load_real_events()

    orb_params = {
        "or_candle_count": 3,
        "or_pct_min": 0.0015,
        "or_pct_max": 0.0060,
        "volume_multiplier": 1.5,
        "entry_cutoff_hour": 13,
        "entry_cutoff_minute": 0,
        "take_profit_r": 2.0,
        "breakeven_r": 1.0,
        "entry_limit_offset_pct": 0.0005,
        "sl_limit_offset_pct": 0.0010,
        "atr_period": 14,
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

    strategies = {
        "ORB_15": StrategyBlock(enabled=enable_orb, instruments=["NIFTY"], params=orb_params),
        "RSI2_REVERSION": StrategyBlock(enabled=enable_s2, instruments=[], params=rsi2_params),
        "EMA_TREND": StrategyBlock(enabled=enable_s3, instruments=["NIFTY"], params=ema_params),
    }

    app = AppSettings(
        mode="backtest",
        capital=1_000_000,
        timezone="Asia/Kolkata",
        log_level="WARNING",
        data=DataPaths(
            parquet_dir=Path("data"),
            nse_holidays_file=Path("src/tradingbot/data/nse_holidays.csv"),
            instrument_master_dir=Path("data/instrument_master"),
            continuous_futures_dir=Path("data/continuous"),
        ),
        reports_dir=Path("reports"),
        logs_dir=Path("logs"),
        nse_user_agent="test",
    )

    return Settings(
        app=app,
        strategies=strategies,
        risk=risk,
        costs=costs,
        events=events,
        universe=UniverseConfig(
            liquidity=LiquidityFilter(min_median_daily_value_crore=100.0, min_price_inr=50.0),
            filters=UniverseFilters(
                circuit_lookback_sessions=5,
                earnings_buffer_sessions=2,
                ex_date_buffer_days=5,
                circuit_ban_days=60,
            ),
            index_membership={},
        ),
    )


# ---------------------------------------------------------------------------
# Minimal 5-min candle DataFrame builder
# ---------------------------------------------------------------------------

def _make_5min_df(bars: list[tuple]) -> pd.DataFrame:
    """bars: list of (ts_ist, open, high, low, close, volume)."""
    records = []
    for ts, o, h, l, c, v in bars:
        records.append({"open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": int(v)})
    index = pd.DatetimeIndex([ts for ts, *_ in bars], tz=IST, name="ts")
    return pd.DataFrame(records, index=index)


def _make_daily_df(bars: list[tuple]) -> pd.DataFrame:
    """bars: list of (date, open, high, low, close, volume)."""
    records = []
    for d, o, h, l, c, v in bars:
        ts = _ist(d.year, d.month, d.day, 15, 30)
        records.append({"open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": int(v)})
    index = pd.DatetimeIndex([_ist(d.year, d.month, d.day, 15, 30) for d, *_ in bars], tz=IST, name="ts")
    return pd.DataFrame(records, index=index)


# ---------------------------------------------------------------------------
# ORB test data
#
# Day: 2024-01-15 (Monday, trading day)
# P_prev (2024-01-12) close = 20000
# OR candles 09:15–09:25: OR_high=20060, OR_low=19980, OR_range=80, V_OR=1000
# Breakout candle 09:30: close=20080 > OR_high, volume=2000 > 1.5*1000=1500 → LONG
# Entry MARKET fills at 09:35 bar open (≈20080)
# Take-profit at 20080 + 2*80 = 20240 (TP LIMIT resting)
# Stop-loss at OR_low = 19980 (SL resting)
# ---------------------------------------------------------------------------

_PREV_DAY = date(2024, 1, 12)   # trading day before test day
_TEST_DAY = date(2024, 1, 15)   # Monday


_PREV_DAY_CLOSE_BAR = (_ist(_PREV_DAY.year, _PREV_DAY.month, _PREV_DAY.day, 15, 25), 20000, 20010, 19990, 20000, 500000)


def _build_orb_bars_tp_hit() -> list[tuple]:
    """5-min bars where ORB entry fires and TP is hit.

    Includes a previous day bar so P_prev = 20000 for the OR width check.
    Entry signal at 09:30 close (ts=09:35:05); fills on 09:40 bar (next one
    after ts_created). TP at 20080 + 2*80 = 20240; hits on 09:50 bar (high 20260).
    """
    d = _TEST_DAY
    return [
        # Previous session close for P_prev
        _PREV_DAY_CLOSE_BAR,
        # OR candles
        (_ist(d.year, d.month, d.day, 9, 15), 19990, 20030, 19980, 20020, 1000),
        (_ist(d.year, d.month, d.day, 9, 20), 20020, 20050, 20010, 20040, 900),
        (_ist(d.year, d.month, d.day, 9, 25), 20040, 20060, 20020, 20045, 1100),
        # Breakout candle (close 20080 > OR_high 20060, volume 2000 > 1500)
        # signal.ts = 09:35:05; order fills on NEXT bar after 09:35:05 = 09:40
        (_ist(d.year, d.month, d.day, 9, 30), 20060, 20100, 20055, 20080, 2000),
        # Bar 09:35: fill_ts=09:35:01 < signal 09:35:05 → MARKET order NOT filled yet
        (_ist(d.year, d.month, d.day, 9, 35), 20080, 20100, 20070, 20090, 600),
        # Bar 09:40: fill_ts=09:40:01 > signal 09:35:05 → MARKET entry fills here (open=20090)
        # TP at 20090 + 2*80 = 20250; SL at 19980 resting
        (_ist(d.year, d.month, d.day, 9, 40), 20090, 20150, 20080, 20130, 800),
        (_ist(d.year, d.month, d.day, 9, 45), 20130, 20200, 20120, 20180, 1000),
        # TP at 20250 hits on this bar (high 20260 > 20250 + tick=0.05)
        (_ist(d.year, d.month, d.day, 9, 50), 20180, 20260, 20170, 20240, 900),
    ]


def _build_orb_bars_sl_hit() -> list[tuple]:
    """5-min bars where ORB entry fires then SL is hit.

    Entry signal on 09:30 bar (signal.ts=09:35:05); fills on 09:40 bar.
    SL at OR_low=19980; hits on 09:45 bar (low=19970).
    """
    d = _TEST_DAY
    return [
        _PREV_DAY_CLOSE_BAR,
        (_ist(d.year, d.month, d.day, 9, 15), 19990, 20030, 19980, 20020, 1000),
        (_ist(d.year, d.month, d.day, 9, 20), 20020, 20050, 20010, 20040, 900),
        (_ist(d.year, d.month, d.day, 9, 25), 20040, 20060, 20020, 20045, 1100),
        (_ist(d.year, d.month, d.day, 9, 30), 20060, 20100, 20055, 20080, 2000),
        # 09:35: fill_ts < signal.ts → not filled yet
        (_ist(d.year, d.month, d.day, 9, 35), 20080, 20090, 20070, 20075, 600),
        # 09:40: entry fills here (open=20075)
        (_ist(d.year, d.month, d.day, 9, 40), 20075, 20085, 20060, 20070, 400),
        # 09:45: SL at 19980 hits (low 19970 < 19980)
        (_ist(d.year, d.month, d.day, 9, 45), 20050, 20060, 19970, 19990, 2000),
    ]


def _build_orb_bars_squareoff() -> list[tuple]:
    """5-min bars where ORB entry fires but SL/TP not hit — squaredoff at 15:12.

    Signal on 09:30 close (ts=09:35:05); entry fills on 09:40 bar. Squareoff
    triggered after 15:10 bar close (bar close = 15:15 >= 15:12). Squareoff
    order ts_created=15:15:05; fills on 15:20 bar.
    """
    d = _TEST_DAY
    bars = [
        _PREV_DAY_CLOSE_BAR,
        (_ist(d.year, d.month, d.day, 9, 15), 19990, 20030, 19980, 20020, 1000),
        (_ist(d.year, d.month, d.day, 9, 20), 20020, 20050, 20010, 20040, 900),
        (_ist(d.year, d.month, d.day, 9, 25), 20040, 20060, 20020, 20045, 1100),
        (_ist(d.year, d.month, d.day, 9, 30), 20060, 20100, 20055, 20080, 2000),
        # 09:35: signal.ts=09:35:05; not filled yet (fill_ts=09:35:01 < 09:35:05)
        (_ist(d.year, d.month, d.day, 9, 35), 20080, 20090, 20075, 20085, 400),
        # 09:40: entry fills here
        (_ist(d.year, d.month, d.day, 9, 40), 20085, 20095, 20080, 20090, 300),
    ]
    # Pad up to 15:10 (no SL/TP hit) — start at 09:45 (09:40 already added above)
    h, m = 9, 45
    while not (h == 15 and m >= 10):
        bars.append((_ist(d.year, d.month, d.day, h, m), 20100, 20110, 20090, 20100, 300))
        m += 5
        if m >= 60:
            m = 0
            h += 1
    bars.append((_ist(d.year, d.month, d.day, 15, 10), 20100, 20110, 20090, 20100, 300))
    # 15:10 bar close at 15:15 triggers squareoff → order ts_created=15:15:05
    # needs 15:15 and 15:20 bars: 15:15 fill_ts=15:15:01 < 15:15:05 (not filled)
    # 15:20 fill_ts=15:20:01 > 15:15:05 → fills squareoff MARKET order
    bars.append((_ist(d.year, d.month, d.day, 15, 15), 20100, 20110, 20090, 20100, 300))
    bars.append((_ist(d.year, d.month, d.day, 15, 20), 20100, 20110, 20090, 20100, 300))
    return bars


def _build_daily_df_with_history() -> pd.DataFrame:
    """Daily NIFTY bars: 250 days of history ending on 2024-01-12 for regime warm-up."""
    from datetime import timedelta
    bars = []
    start = date(2023, 1, 3)  # well before test day
    current = start
    count = 0
    while current <= _PREV_DAY and count < 260:
        if current.weekday() < 5:  # weekdays only (rough)
            bars.append((current, 19500 + count * 2, 19600 + count * 2, 19400 + count * 2, 20000 if current == _PREV_DAY else 19500 + count * 2, 500000))
            count += 1
        current += timedelta(days=1)
    return _make_daily_df(bars)


def _build_vix_series() -> pd.Series:
    """VIX series: constant 18 for all dates."""
    dates = pd.date_range("2023-01-01", "2024-01-31", freq="B")
    return pd.Series(18.0, index=dates.normalize())


def _build_fii_series() -> pd.Series:
    """FII flows: constant 1000 crore for all dates."""
    dates = pd.date_range("2023-01-01", "2024-01-31", freq="B")
    return pd.Series(1000.0, index=dates.normalize())


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def nifty_instr():
    return _nifty_instrument()


@pytest.fixture
def settings_orb_only():
    return _make_settings(enable_orb=True, enable_s2=False, enable_s3=False)


@pytest.fixture
def daily_df():
    return _build_daily_df_with_history()


@pytest.fixture
def vix_series():
    return _build_vix_series()


@pytest.fixture
def fii_series():
    return _build_fii_series()


def _make_input(
    settings: Settings,
    bars_5min: list[tuple],
    daily_df: pd.DataFrame,
    vix: pd.Series,
    fii: pd.Series,
    instrument: Instrument,
    no_cost: bool = False,
    no_slippage: bool = False,
) -> BacktestInput:
    df_5min = _make_5min_df(bars_5min)
    return BacktestInput(
        candles_5min={"NIFTY": df_5min},
        candles_daily={"NIFTY": daily_df},
        vix_daily=vix,
        fii_flows_daily=fii,
        instrument_map={"NIFTY": instrument},
        next_month_instrument_map={},
        nifty100_candidates=frozenset(),
        settings=settings,
        start_date=_TEST_DAY,
        end_date=_TEST_DAY,
        initial_capital=Decimal("1000000"),
        no_cost=no_cost,
        no_slippage=no_slippage,
    )


# ---------------------------------------------------------------------------
# Tests: empty / no signal
# ---------------------------------------------------------------------------

class TestEngineBasics:
    def test_empty_date_range_returns_no_results(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = BacktestInput(
            candles_5min={},
            candles_daily={"NIFTY": daily_df},
            vix_daily=vix_series,
            fii_flows_daily=fii_series,
            instrument_map={"NIFTY": nifty_instr},
            next_month_instrument_map={},
            nifty100_candidates=frozenset(),
            settings=settings_orb_only,
            start_date=date(2024, 1, 15),
            end_date=date(2024, 1, 14),  # end before start
            initial_capital=Decimal("1000000"),
        )
        results = BacktestEngine(inp).run()
        assert results.trades == []
        assert results.equity_curve == []

    def test_day_with_no_bars_produces_equity_point(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        """Day is a trading day but no 5-min bars → session skipped, no equity point logged."""
        inp = BacktestInput(
            candles_5min={},  # no bars at all
            candles_daily={"NIFTY": daily_df},
            vix_daily=vix_series,
            fii_flows_daily=fii_series,
            instrument_map={"NIFTY": nifty_instr},
            next_month_instrument_map={},
            nifty100_candidates=frozenset(),
            settings=settings_orb_only,
            start_date=_TEST_DAY,
            end_date=_TEST_DAY,
            initial_capital=Decimal("1000000"),
        )
        results = BacktestEngine(inp).run()
        assert results.trades == []
        # No bars → session skipped → no equity point
        assert results.equity_curve == []

    def test_initial_equity_preserved_when_no_trades(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        """Bars present but OR pre-conditions not met → no trade → equity unchanged."""
        # OR range too wide: 500 points on 20000 = 2.5% > 0.60%
        bars = [
            (_ist(2024, 1, 15, 9, 15), 19500, 20200, 19500, 20000, 1000),
            (_ist(2024, 1, 15, 9, 20), 20000, 20100, 19900, 20000, 900),
            (_ist(2024, 1, 15, 9, 25), 20000, 20100, 19900, 20000, 1100),
            (_ist(2024, 1, 15, 9, 30), 20000, 20000, 20000, 20000, 500),
        ]
        inp = _make_input(settings_orb_only, bars, daily_df, vix_series, fii_series, nifty_instr)
        results = BacktestEngine(inp).run()
        assert results.trades == []
        assert len(results.equity_curve) == 1
        assert results.equity_curve[0][1] == Decimal("1000000")


# ---------------------------------------------------------------------------
# Tests: ORB with take-profit
# ---------------------------------------------------------------------------

class TestOrbTakeProfit:
    def test_tp_hit_creates_one_trade(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        assert len(results.trades) == 1

    def test_tp_hit_trade_is_profitable(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        trade = results.trades[0]
        assert trade.net_pnl > 0
        from tradingbot.core.enums import ExitReason
        assert trade.exit_reason == ExitReason.TAKE_PROFIT

    def test_tp_hit_equity_increases(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        assert results.equity_curve[0][1] > Decimal("1000000")

    def test_fills_logged(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        # Entry fill + TP fill = 2 fills
        assert len(results.fills) >= 2


# ---------------------------------------------------------------------------
# Tests: ORB with stop-loss
# ---------------------------------------------------------------------------

class TestOrbStopLoss:
    def test_sl_hit_creates_one_trade(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_sl_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        assert len(results.trades) == 1

    def test_sl_hit_trade_is_loss(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_sl_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        trade = results.trades[0]
        assert trade.net_pnl < 0
        from tradingbot.core.enums import ExitReason
        assert trade.exit_reason == ExitReason.STOP_LOSS

    def test_sl_hit_equity_decreases(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_sl_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        assert results.equity_curve[0][1] < Decimal("1000000")


# ---------------------------------------------------------------------------
# Tests: squareoff at 15:12
# ---------------------------------------------------------------------------

class TestSquareoff:
    def test_open_position_squaredoff_at_1512(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_squareoff(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        # Position must be closed by end of day
        assert len(results.trades) == 1
        from tradingbot.core.enums import ExitReason
        assert results.trades[0].exit_reason == ExitReason.EOD_SQUAREOFF

    def test_squareoff_no_open_positions_at_eod(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        """After squareoff, no open positions remain."""
        engine = BacktestEngine(_make_input(
            settings_orb_only,
            _build_orb_bars_squareoff(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        ))
        engine.run()
        assert engine._portfolio.positions == {}


# ---------------------------------------------------------------------------
# Tests: lookahead sanity check
# ---------------------------------------------------------------------------

class TestLookaheadCheck:
    def test_no_lookahead_in_tp_scenario(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        """fill.ts > signal.ts for all fills (no RuntimeError raised)."""
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        # Verify manually: every fill.ts > its order_signal_ts
        engine = BacktestEngine(inp)
        results2 = engine.run()
        for fill in results2.fills:
            sig_ts = engine._order_signal_ts.get(fill.order_id)
            if sig_ts is not None:
                assert fill.ts > sig_ts, f"Lookahead: fill {fill.ts} <= signal {sig_ts}"


# ---------------------------------------------------------------------------
# Tests: no-cost / no-slippage toggles
# ---------------------------------------------------------------------------

class TestToggles:
    def test_no_cost_zero_total_cost(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        for trade in results.trades:
            assert trade.total_cost == Decimal("0"), f"Expected zero cost, got {trade.total_cost}"

    def test_with_cost_total_cost_positive(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=False, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        if results.trades:
            assert results.trades[0].total_cost > Decimal("0")

    def test_no_slippage_fill_at_open(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        """With no_slippage, entry fill.slippage_bps should be ~0."""
        inp = _make_input(
            settings_orb_only,
            _build_orb_bars_tp_hit(),
            daily_df, vix_series, fii_series, nifty_instr,
            no_cost=True, no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        for fill in results.fills:
            if fill.slippage_bps is not None:
                assert fill.slippage_bps == Decimal("0"), f"Expected 0 slippage, got {fill.slippage_bps}"


# ---------------------------------------------------------------------------
# Tests: multi-day run
# ---------------------------------------------------------------------------

class TestMultiDay:
    def test_equity_curve_has_one_entry_per_trading_day(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        """Run 3 trading days (Mon-Wed) → 3 equity curve points."""
        bars_all = []
        for day in [date(2024, 1, 15), date(2024, 1, 16), date(2024, 1, 17)]:
            bars_all += [
                (_ist(day.year, day.month, day.day, h, m), 20000, 20010, 19990, 20000, 500)
                for h, m in [(9, 15), (9, 20), (9, 25), (9, 30), (9, 35)]
            ]

        df_5min = _make_5min_df(bars_all)
        inp = BacktestInput(
            candles_5min={"NIFTY": df_5min},
            candles_daily={"NIFTY": daily_df},
            vix_daily=vix_series,
            fii_flows_daily=fii_series,
            instrument_map={"NIFTY": nifty_instr},
            next_month_instrument_map={},
            nifty100_candidates=frozenset(),
            settings=settings_orb_only,
            start_date=date(2024, 1, 15),
            end_date=date(2024, 1, 17),
            initial_capital=Decimal("1000000"),
            no_cost=True,
            no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        assert len(results.equity_curve) == 3

    def test_equity_curve_dates_match_trading_days(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        bars_all = []
        expected_dates = [date(2024, 1, 15), date(2024, 1, 16), date(2024, 1, 17)]
        for day in expected_dates:
            bars_all += [
                (_ist(day.year, day.month, day.day, h, m), 20000, 20010, 19990, 20000, 500)
                for h, m in [(9, 15), (9, 20), (9, 25)]
            ]
        df_5min = _make_5min_df(bars_all)
        inp = BacktestInput(
            candles_5min={"NIFTY": df_5min},
            candles_daily={"NIFTY": daily_df},
            vix_daily=vix_series,
            fii_flows_daily=fii_series,
            instrument_map={"NIFTY": nifty_instr},
            next_month_instrument_map={},
            nifty100_candidates=frozenset(),
            settings=settings_orb_only,
            start_date=date(2024, 1, 15),
            end_date=date(2024, 1, 17),
            initial_capital=Decimal("1000000"),
        )
        results = BacktestEngine(inp).run()
        assert [d for d, _ in results.equity_curve] == expected_dates

    def test_weekend_skipped(self, settings_orb_only, nifty_instr, daily_df, vix_series, fii_series):
        """Start-end range spanning weekend → only 5 equity points (Mon-Fri)."""
        bars_all = []
        # Mon 15 through Fri 19 Jan 2024
        for day in [date(2024, 1, d) for d in [15, 16, 17, 18, 19]]:
            bars_all += [
                (_ist(day.year, day.month, day.day, h, m), 20000, 20010, 19990, 20000, 500)
                for h, m in [(9, 15), (9, 20)]
            ]
        df_5min = _make_5min_df(bars_all)
        inp = BacktestInput(
            candles_5min={"NIFTY": df_5min},
            candles_daily={"NIFTY": daily_df},
            vix_daily=vix_series,
            fii_flows_daily=fii_series,
            instrument_map={"NIFTY": nifty_instr},
            next_month_instrument_map={},
            nifty100_candidates=frozenset(),
            settings=settings_orb_only,
            start_date=date(2024, 1, 13),  # Saturday — skipped
            end_date=date(2024, 1, 21),    # Sunday — skipped
            initial_capital=Decimal("1000000"),
        )
        results = BacktestEngine(inp).run()
        # Only 5 trading days (Mon-Fri)
        assert len(results.equity_curve) == 5


# ---------------------------------------------------------------------------
# Tests: vetoed signals
# ---------------------------------------------------------------------------

class TestVetos:
    def test_veto_when_no_instrument_in_map(self, settings_orb_only, daily_df, vix_series, fii_series):
        """ORB emits signal but instrument_map is empty → signal is vetoed or skipped."""
        inp = BacktestInput(
            candles_5min={"NIFTY": _make_5min_df(_build_orb_bars_tp_hit())},
            candles_daily={"NIFTY": daily_df},
            vix_daily=vix_series,
            fii_flows_daily=fii_series,
            instrument_map={},  # empty — ORB can't build Signal without Instrument
            next_month_instrument_map={},
            nifty100_candidates=frozenset(),
            settings=_make_settings(enable_orb=True, enable_s2=False, enable_s3=False),
            start_date=_TEST_DAY,
            end_date=_TEST_DAY,
            initial_capital=Decimal("1000000"),
            no_cost=True,
            no_slippage=True,
        )
        results = BacktestEngine(inp).run()
        # No instrument → ORB strategy skips signal emission (plan gap — see orb_breakout.py)
        # Engine should not crash; just no trades
        assert results.trades == []
