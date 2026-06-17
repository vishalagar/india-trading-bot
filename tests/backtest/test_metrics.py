"""Tests for backtest/metrics.py (T18)."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from tradingbot.backtest.engine import BacktestResults, VetoedSignal
from tradingbot.backtest.metrics import BacktestMetrics, StrategyMetrics, compute_metrics
from tradingbot.core.enums import ExitReason, ProductType, Side
from tradingbot.core.models import Instrument, InstrumentType, Trade

IST = ZoneInfo("Asia/Kolkata")
_D0 = date(2024, 1, 15)


def _instr(symbol: str = "NIFTY") -> Instrument:
    return Instrument(
        symbol=symbol,
        exchange="NSE",
        instrument_type=InstrumentType.FUTURES,
        lot_size=50,
        tick_size=Decimal("0.05"),
        kite_token=12345,
    )


def _ts(d: date, h: int, m: int) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


def _trade(
    *,
    net_pnl: Decimal,
    strategy_name: str = "ORB_15",
    r_multiple: Decimal | None = None,
    exit_reason: ExitReason = ExitReason.TAKE_PROFIT,
    entry_date: date = _D0,
) -> Trade:
    entry_ts = _ts(entry_date, 9, 30)
    exit_ts = _ts(entry_date, 10, 0)
    return Trade(
        trade_id=str(uuid.uuid4()),
        strategy_name=strategy_name,
        instrument=_instr(),
        side=Side.BUY,
        product=ProductType.MIS,
        qty=1,
        entry_price=Decimal("20000"),
        exit_price=Decimal("20100") if net_pnl >= 0 else Decimal("19900"),
        entry_ts=entry_ts,
        exit_ts=exit_ts,
        exit_reason=exit_reason,
        gross_pnl=net_pnl + Decimal("10"),
        total_cost=Decimal("10"),
        net_pnl=net_pnl,
        initial_stop_price=Decimal("19800"),
        r_multiple=r_multiple,
    )


def _empty_results() -> BacktestResults:
    return BacktestResults(trades=[], equity_curve=[], fills=[], vetoed_signals=[], circuit_events=[])


def _results_with(
    trades: list[Trade],
    equity_curve: list[tuple[date, Decimal]],
) -> BacktestResults:
    return BacktestResults(
        trades=trades,
        equity_curve=equity_curve,
        fills=[],
        vetoed_signals=[],
        circuit_events=[],
    )


class TestEmptyResults:
    def test_empty_results_returns_metrics(self):
        m = compute_metrics(_empty_results(), Decimal("100000"))
        assert isinstance(m, BacktestMetrics)

    def test_empty_total_trades_zero(self):
        m = compute_metrics(_empty_results(), Decimal("100000"))
        assert m.total_trades == 0

    def test_empty_cagr_none(self):
        m = compute_metrics(_empty_results(), Decimal("100000"))
        assert m.cagr is None

    def test_empty_sharpe_none(self):
        m = compute_metrics(_empty_results(), Decimal("100000"))
        assert m.sharpe is None

    def test_empty_max_drawdown_none(self):
        m = compute_metrics(_empty_results(), Decimal("100000"))
        assert m.max_drawdown_pct is None

    def test_empty_profit_factor_none(self):
        m = compute_metrics(_empty_results(), Decimal("100000"))
        assert m.profit_factor is None

    def test_empty_by_strategy_empty(self):
        m = compute_metrics(_empty_results(), Decimal("100000"))
        assert m.by_strategy == {}


class TestWinRate:
    def test_all_wins(self):
        trades = [_trade(net_pnl=Decimal("100")) for _ in range(3)]
        eq = [(date(2024, 1, 15 + i), Decimal("100000") + Decimal(str(i * 100))) for i in range(4)]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        assert m.win_count == 3
        assert m.win_rate == Decimal("1")

    def test_all_losses(self):
        trades = [_trade(net_pnl=Decimal("-100")) for _ in range(2)]
        eq = [(date(2024, 1, 15 + i), Decimal("100000") - Decimal(str(i * 100))) for i in range(3)]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        assert m.win_count == 0
        assert m.win_rate == Decimal("0")

    def test_mixed_win_rate(self):
        trades = [
            _trade(net_pnl=Decimal("100")),
            _trade(net_pnl=Decimal("-50")),
            _trade(net_pnl=Decimal("200")),
            _trade(net_pnl=Decimal("-30")),
        ]
        eq = [(date(2024, 1, 15 + i), Decimal("100000")) for i in range(5)]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        assert m.win_count == 2
        assert m.total_trades == 4
        assert m.win_rate == Decimal("0.5")


class TestRMultiple:
    def test_avg_r_multiple_single(self):
        trades = [_trade(net_pnl=Decimal("100"), r_multiple=Decimal("2"))]
        eq = [(date(2024, 1, 15), Decimal("100000"))]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        assert m.avg_r_multiple == Decimal("2")

    def test_avg_r_multiple_multiple(self):
        trades = [
            _trade(net_pnl=Decimal("100"), r_multiple=Decimal("3")),
            _trade(net_pnl=Decimal("-50"), r_multiple=Decimal("-1")),
        ]
        eq = [(date(2024, 1, 15 + i), Decimal("100000")) for i in range(3)]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        # avg = (3 + -1) / 2 = 1.0
        assert m.avg_r_multiple == Decimal("1")

    def test_avg_r_multiple_none_when_no_r(self):
        trades = [_trade(net_pnl=Decimal("100"), r_multiple=None)]
        eq = [(date(2024, 1, 15), Decimal("100000"))]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        assert m.avg_r_multiple is None


class TestProfitFactor:
    def test_profit_factor_basic(self):
        trades = [
            _trade(net_pnl=Decimal("200")),
            _trade(net_pnl=Decimal("-100")),
        ]
        eq = [(date(2024, 1, 15 + i), Decimal("100000")) for i in range(3)]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        # gross_profit=200, gross_loss=100, pf=2.0
        assert m.profit_factor == Decimal("2")

    def test_profit_factor_none_when_no_losses(self):
        trades = [_trade(net_pnl=Decimal("100"))]
        eq = [(date(2024, 1, 15), Decimal("100000"))]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        assert m.profit_factor is None  # infinite PF → None

    def test_profit_factor_zero_when_no_wins(self):
        trades = [_trade(net_pnl=Decimal("-100"))]
        eq = [(date(2024, 1, 15), Decimal("100000"))]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))
        assert m.profit_factor == Decimal("0")


class TestMaxDrawdown:
    def test_max_drawdown_basic(self):
        eq = [
            (date(2024, 1, 15), Decimal("100000")),
            (date(2024, 1, 16), Decimal("110000")),
            (date(2024, 1, 17), Decimal("99000")),
            (date(2024, 1, 18), Decimal("105000")),
        ]
        m = compute_metrics(_results_with([], eq), Decimal("100000"))
        # Peak=110000, trough=99000, dd=(110000-99000)/110000 ≈ 10%
        expected = (Decimal("110000") - Decimal("99000")) / Decimal("110000")
        assert m.max_drawdown_pct is not None
        assert abs(m.max_drawdown_pct - expected) < Decimal("0.0001")

    def test_max_drawdown_monotone_up(self):
        eq = [
            (date(2024, 1, 15), Decimal("100000")),
            (date(2024, 1, 16), Decimal("105000")),
            (date(2024, 1, 17), Decimal("110000")),
        ]
        m = compute_metrics(_results_with([], eq), Decimal("100000"))
        assert m.max_drawdown_pct == Decimal("0")

    def test_single_equity_point_no_drawdown(self):
        eq = [(date(2024, 1, 15), Decimal("100000"))]
        m = compute_metrics(_results_with([], eq), Decimal("100000"))
        assert m.max_drawdown_pct == Decimal("0")


class TestCAGR:
    def test_cagr_approx_one_year(self):
        # Equity grows from 100k to 110k over ~365 days
        start = date(2024, 1, 2)
        end = date(2025, 1, 2)  # ~365 days
        eq = [(start, Decimal("100000")), (end, Decimal("110000"))]
        m = compute_metrics(_results_with([], eq), Decimal("100000"))
        assert m.cagr is not None
        # CAGR ≈ (110000/100000)^(1/1) - 1 = 0.10
        assert abs(m.cagr - Decimal("0.10")) < Decimal("0.005")

    def test_cagr_none_single_point(self):
        eq = [(date(2024, 1, 15), Decimal("100000"))]
        m = compute_metrics(_results_with([], eq), Decimal("100000"))
        assert m.cagr is None


class TestPerStrategy:
    def test_per_strategy_breakdown(self):
        trades = [
            _trade(net_pnl=Decimal("100"), strategy_name="ORB_15"),
            _trade(net_pnl=Decimal("-50"), strategy_name="ORB_15"),
            _trade(net_pnl=Decimal("200"), strategy_name="RSI2_REVERSION"),
        ]
        eq = [(date(2024, 1, 15 + i), Decimal("100000")) for i in range(4)]
        m = compute_metrics(_results_with(trades, eq), Decimal("100000"))

        assert "ORB_15" in m.by_strategy
        assert "RSI2_REVERSION" in m.by_strategy

        orb = m.by_strategy["ORB_15"]
        assert orb.trade_count == 2
        assert orb.win_count == 1
        assert orb.net_pnl == Decimal("50")

        rsi = m.by_strategy["RSI2_REVERSION"]
        assert rsi.trade_count == 1
        assert rsi.win_count == 1
        assert rsi.net_pnl == Decimal("200")
