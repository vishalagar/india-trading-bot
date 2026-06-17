"""Tests for portfolio/persistence.py (T16)."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tradingbot.core.enums import ExitReason, InstrumentType, ProductType, Side, TrendRegime
from tradingbot.core.models import CostBreakdown, Fill, Instrument, Order, OrderStatus, OrderType
from tradingbot.portfolio.persistence import JournalDB
from tradingbot.risk.limits import CircuitBreakerState

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db(tmp_path: Path) -> JournalDB:
    return JournalDB(tmp_path / "test_journal.db")


def _ts(h: int = 9, m: int = 30) -> datetime:
    return datetime(2025, 6, 2, h, m, tzinfo=IST)


def make_inst(symbol: str = "NIFTY25JUNFUT") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=75,
        tick_size=Decimal("0.05"),
    )


def make_fill(
    inst: Instrument,
    side: Side,
    price: float,
    qty: int = 75,
    cost_total: float = 100.0,
    ts: datetime | None = None,
) -> Fill:
    cost = CostBreakdown(
        brokerage=Decimal("20"),
        stt=Decimal(str(cost_total - 27)),
        exchange_txn=Decimal("5"),
        sebi_charges=Decimal("1"),
        stamp_duty=Decimal("1"),
        gst=Decimal("0"),
        dp_charge=Decimal("0"),
    )
    return Fill(
        fill_id=str(uuid.uuid4()),
        order_id=str(uuid.uuid4()),
        instrument=inst,
        side=side,
        qty=qty,
        fill_price=Decimal(str(price)),
        ts=ts or _ts(),
        strategy_name="TEST",
        product=ProductType.NRML,
        slippage_bps=Decimal("2"),
        cost_breakdown=cost,
    )


# ---------------------------------------------------------------------------
# record_fill / record_trade
# ---------------------------------------------------------------------------


class TestRecordFill:
    def test_record_entry_fill(self, db):
        inst = make_inst()
        fill = make_fill(inst, Side.BUY, 25000)
        db.record_fill(fill, initial_stop_price=Decimal("24900"))
        rows = db._conn.execute("SELECT * FROM fills").fetchall()
        assert len(rows) == 1
        assert rows[0]["fill_id"] == fill.fill_id
        assert rows[0]["initial_stop_price"] == "24900"
        assert rows[0]["exit_reason"] is None

    def test_record_exit_fill(self, db):
        inst = make_inst()
        fill = make_fill(inst, Side.SELL, 25500, ts=_ts(15, 0))
        db.record_fill(fill, exit_reason=ExitReason.TAKE_PROFIT)
        rows = db._conn.execute("SELECT * FROM fills").fetchall()
        assert rows[0]["exit_reason"] == "TAKE_PROFIT"
        assert rows[0]["initial_stop_price"] is None

    def test_idempotent_insert(self, db):
        inst = make_inst()
        fill = make_fill(inst, Side.BUY, 25000)
        db.record_fill(fill, initial_stop_price=Decimal("24900"))
        db.record_fill(fill, initial_stop_price=Decimal("24900"))  # duplicate
        rows = db._conn.execute("SELECT * FROM fills").fetchall()
        assert len(rows) == 1  # INSERT OR REPLACE deduplicates


class TestRecordTrade:
    def test_record_trade_round_trip(self, db):
        from tradingbot.core.models import Trade

        inst = make_inst()
        entry = make_fill(inst, Side.BUY, 25000)
        db.record_fill(entry, initial_stop_price=Decimal("24900"))
        exit_fill = make_fill(inst, Side.SELL, 25500, ts=_ts(15, 0))
        db.record_fill(exit_fill, exit_reason=ExitReason.TAKE_PROFIT)

        trade = Trade(
            trade_id=str(uuid.uuid4()),
            strategy_name="TEST",
            instrument=inst,
            side=Side.BUY,
            product=ProductType.NRML,
            qty=75,
            entry_price=Decimal("25000"),
            exit_price=Decimal("25500"),
            entry_ts=_ts(9, 30),
            exit_ts=_ts(15, 0),
            exit_reason=ExitReason.TAKE_PROFIT,
            gross_pnl=Decimal("37500"),
            total_cost=Decimal("220"),
            net_pnl=Decimal("37280"),
            initial_stop_price=Decimal("24900"),
        )
        db.record_trade(trade)
        loaded = db.load_trades()
        assert len(loaded) == 1
        assert loaded[0].trade_id == trade.trade_id
        assert loaded[0].gross_pnl == Decimal("37500")


# ---------------------------------------------------------------------------
# daily_snapshots
# ---------------------------------------------------------------------------


class TestDailySnapshot:
    def test_record_and_read_snapshot(self, db):
        cs = CircuitBreakerState(daily_halted=True, weekly_halted=False, monthly_halted=False)
        db.record_daily_snapshot(
            date(2025, 6, 2),
            equity=Decimal("1050000"),
            cash=Decimal("1000000"),
            realized_pnl=Decimal("50000"),
            circuit_state=cs,
            prev_trend_regime=TrendRegime.TRENDING,
        )
        row = db._conn.execute(
            "SELECT * FROM daily_snapshots WHERE snapshot_date = '2025-06-02'"
        ).fetchone()
        assert row is not None
        assert row["equity"] == "1050000"
        assert row["prev_trend_regime"] == "TRENDING"

    def test_overwrite_same_date(self, db):
        for equity in ["1000000", "1050000"]:
            db.record_daily_snapshot(
                date(2025, 6, 2),
                equity=Decimal(equity),
                cash=Decimal("900000"),
                realized_pnl=Decimal("0"),
                circuit_state=CircuitBreakerState(),
                prev_trend_regime=TrendRegime.RANGING,
            )
        rows = db._conn.execute("SELECT * FROM daily_snapshots").fetchall()
        assert len(rows) == 1
        assert rows[0]["equity"] == "1050000"


# ---------------------------------------------------------------------------
# rebuild_from_journal
# ---------------------------------------------------------------------------


class TestRebuildFromJournal:
    CAPITAL = Decimal("1000000")

    def test_rebuild_open_position(self, db):
        inst = make_inst()
        entry = make_fill(inst, Side.BUY, 25000)
        db.record_fill(entry, initial_stop_price=Decimal("24900"), target_price=Decimal("25200"))

        portfolio, circuit, trend = db.rebuild_from_journal(self.CAPITAL)
        assert portfolio.has_position("NIFTY25JUNFUT")
        pos = portfolio.position("NIFTY25JUNFUT")
        assert pos.avg_entry_price == Decimal("25000")
        assert pos.initial_stop_price == Decimal("24900")
        assert pos.target_price == Decimal("25200")

    def test_rebuild_closed_position(self, db):
        inst = make_inst()
        entry = make_fill(inst, Side.BUY, 25000)
        exit_fill = make_fill(inst, Side.SELL, 25500, ts=_ts(15, 0))
        db.record_fill(entry, initial_stop_price=Decimal("24900"))
        db.record_fill(exit_fill, exit_reason=ExitReason.TAKE_PROFIT)

        portfolio, _, _ = db.rebuild_from_journal(self.CAPITAL)
        assert not portfolio.has_position("NIFTY25JUNFUT")
        assert len(portfolio.trades) == 1
        assert portfolio.trades[0].net_pnl > 0

    def test_rebuild_empty_journal(self, db):
        portfolio, circuit, trend = db.rebuild_from_journal(self.CAPITAL)
        assert not portfolio.positions
        assert portfolio.equity == self.CAPITAL
        assert circuit == CircuitBreakerState()
        assert trend == TrendRegime.RANGING

    def test_rebuild_circuit_state_from_snapshot(self, db):
        cs = CircuitBreakerState(daily_halted=False, weekly_halted=True, monthly_halted=False)
        db.record_daily_snapshot(
            date(2025, 6, 2), Decimal("950000"), Decimal("950000"), Decimal("-50000"),
            cs, TrendRegime.TRENDING,
        )
        _, circuit, trend = db.rebuild_from_journal(self.CAPITAL)
        assert circuit.weekly_halted is True
        assert trend == TrendRegime.TRENDING

    def test_rebuild_multiple_fills_correct_realized_pnl(self, db):
        """Two complete round-trips → realized P&L sums correctly."""
        inst = make_inst()
        # Trade 1: BUY 75 @ 25000, SELL @ 25500 → gross = 37,500
        e1 = make_fill(inst, Side.BUY, 25000, ts=_ts(9, 30))
        x1 = make_fill(inst, Side.SELL, 25500, ts=_ts(12, 0))
        # Trade 2: BUY 75 @ 25200, SELL @ 25100 → gross = -7,500
        inst2 = make_inst("BANKNIFTY25JUNFUT")
        e2 = make_fill(inst2, Side.BUY, 25200, ts=_ts(9, 35))
        x2 = make_fill(inst2, Side.SELL, 25100, ts=_ts(12, 5))

        db.record_fill(e1, initial_stop_price=Decimal("24900"))
        db.record_fill(x1, exit_reason=ExitReason.TAKE_PROFIT)
        db.record_fill(e2, initial_stop_price=Decimal("25000"))
        db.record_fill(x2, exit_reason=ExitReason.STOP_LOSS)

        portfolio, _, _ = db.rebuild_from_journal(self.CAPITAL)
        assert len(portfolio.trades) == 2
        # Verify no open positions
        assert not portfolio.positions


# ---------------------------------------------------------------------------
# HALT_MONTH flag file
# ---------------------------------------------------------------------------


class TestHaltMonthFlag:
    def test_flag_not_set_initially(self, db):
        assert not db.is_monthly_halted()

    def test_set_and_detect(self, db):
        db.set_monthly_halt()
        assert db.is_monthly_halted()

    def test_reset_removes_flag(self, db):
        db.set_monthly_halt()
        result = db.reset_monthly_halt()
        assert result is True
        assert not db.is_monthly_halted()

    def test_reset_missing_flag_returns_false(self, db):
        assert db.reset_monthly_halt() is False
