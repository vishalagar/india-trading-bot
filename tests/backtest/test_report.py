"""Tests for backtest/report.py (T18)."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tradingbot.backtest.engine import BacktestResults
from tradingbot.backtest.metrics import BacktestMetrics, StrategyMetrics, compute_metrics
from tradingbot.backtest.report import write_report
from tradingbot.core.enums import ExitReason, ProductType, Side
from tradingbot.core.models import Instrument, InstrumentType, Trade

IST = ZoneInfo("Asia/Kolkata")
_D0 = date(2024, 1, 15)


def _instr() -> Instrument:
    return Instrument(
        symbol="NIFTY",
        exchange="NSE",
        instrument_type=InstrumentType.FUTURES,
        lot_size=50,
        tick_size=Decimal("0.05"),
        kite_token=12345,
    )


def _trade(net_pnl: Decimal = Decimal("100")) -> Trade:
    d = _D0
    return Trade(
        trade_id=str(uuid.uuid4()),
        strategy_name="ORB_15",
        instrument=_instr(),
        side=Side.BUY,
        product=ProductType.MIS,
        qty=1,
        entry_price=Decimal("20000"),
        exit_price=Decimal("20100"),
        entry_ts=datetime(d.year, d.month, d.day, 9, 30, tzinfo=IST),
        exit_ts=datetime(d.year, d.month, d.day, 10, 0, tzinfo=IST),
        exit_reason=ExitReason.TAKE_PROFIT,
        gross_pnl=net_pnl + Decimal("10"),
        total_cost=Decimal("10"),
        net_pnl=net_pnl,
        initial_stop_price=Decimal("19800"),
    )


def _results(trades: list[Trade]) -> BacktestResults:
    eq = [(date(2024, 1, 15 + i), Decimal("100000") + Decimal(str(i * 100))) for i in range(len(trades) + 1)]
    return BacktestResults(trades=trades, equity_curve=eq, fills=[], vetoed_signals=[], circuit_events=[])


class TestWriteReport:
    def test_creates_trades_csv(self, tmp_path: Path):
        r = _results([_trade()])
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        assert (tmp_path / "trades.csv").exists()

    def test_creates_equity_curve_csv(self, tmp_path: Path):
        r = _results([_trade()])
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        assert (tmp_path / "equity_curve.csv").exists()

    def test_creates_metrics_json(self, tmp_path: Path):
        r = _results([_trade()])
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        assert (tmp_path / "metrics.json").exists()

    def test_trades_csv_row_count(self, tmp_path: Path):
        r = _results([_trade(), _trade(Decimal("-50"))])
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        lines = (tmp_path / "trades.csv").read_text().strip().splitlines()
        assert len(lines) == 3  # header + 2 data rows

    def test_equity_csv_row_count(self, tmp_path: Path):
        trades = [_trade()]
        r = _results(trades)
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        lines = (tmp_path / "equity_curve.csv").read_text().strip().splitlines()
        assert len(lines) == len(r.equity_curve) + 1  # header + data rows

    def test_metrics_json_valid(self, tmp_path: Path):
        r = _results([_trade()])
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        data = json.loads((tmp_path / "metrics.json").read_text())
        assert "total_trades" in data
        assert data["total_trades"] == 1

    def test_metrics_json_has_strategy_breakdown(self, tmp_path: Path):
        r = _results([_trade()])
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        data = json.loads((tmp_path / "metrics.json").read_text())
        assert "by_strategy" in data
        assert "ORB_15" in data["by_strategy"]

    def test_empty_results_no_crash(self, tmp_path: Path):
        r = BacktestResults(trades=[], equity_curve=[], fills=[], vetoed_signals=[], circuit_events=[])
        m = compute_metrics(r, Decimal("100000"))
        write_report(r, m, tmp_path)
        assert (tmp_path / "metrics.json").exists()
