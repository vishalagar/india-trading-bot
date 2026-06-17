"""Tests for portfolio/portfolio.py (T16)."""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from tradingbot.core.enums import ExitReason, InstrumentType, ProductType, Side
from tradingbot.core.models import CostBreakdown, Fill, Instrument, Position
from tradingbot.portfolio.portfolio import Portfolio

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ts(hour: int = 9, minute: int = 30) -> datetime:
    return datetime(2025, 6, 2, hour, minute, tzinfo=IST)


def make_futures_inst(symbol: str = "NIFTY25JUNFUT") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=75,
        tick_size=Decimal("0.05"),
    )


def make_equity_inst(symbol: str = "RELIANCE") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=2,
        instrument_type=InstrumentType.EQUITY,
        exchange="NSE",
        lot_size=1,
        tick_size=Decimal("0.05"),
    )


def make_fill(
    instrument: Instrument,
    side: Side,
    qty: int,
    price: float,
    cost_total: float = 100.0,
    slippage_bps: float | None = 2.0,
    ts: datetime | None = None,
    strategy: str = "TEST",
    product: ProductType = ProductType.NRML,
) -> Fill:
    cost = CostBreakdown(
        brokerage=Decimal("20"),
        stt=Decimal(str(cost_total - 20 - 5 - 1)),
        exchange_txn=Decimal("5"),
        sebi_charges=Decimal("1"),
        stamp_duty=Decimal("0"),
        gst=Decimal("0"),
        dp_charge=Decimal("0"),
    )
    return Fill(
        fill_id=str(uuid.uuid4()),
        order_id=str(uuid.uuid4()),
        instrument=instrument,
        side=side,
        qty=qty,
        fill_price=Decimal(str(price)),
        ts=ts or _ts(),
        strategy_name=strategy,
        product=product,
        slippage_bps=Decimal(str(slippage_bps)) if slippage_bps is not None else None,
        cost_breakdown=cost,
    )


# ---------------------------------------------------------------------------
# open_position
# ---------------------------------------------------------------------------


class TestOpenPosition:
    CAPITAL = Decimal("1000000")

    def test_opens_position(self):
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000, cost_total=100)
        p.open_position(fill, initial_stop_price=Decimal("24900"))
        assert p.has_position("NIFTY25JUNFUT")
        pos = p.position("NIFTY25JUNFUT")
        assert pos.avg_entry_price == Decimal("25000")
        assert pos.qty == 75
        assert pos.initial_stop_price == Decimal("24900")
        assert pos.current_stop_price == Decimal("24900")

    def test_cash_reduced_by_cost_only(self):
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000, cost_total=100)
        p.open_position(fill, Decimal("24900"))
        assert p.cash == self.CAPITAL - Decimal("100")

    def test_duplicate_position_raises(self):
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000)
        p.open_position(fill, Decimal("24900"))
        fill2 = make_fill(inst, Side.BUY, 75, 25100)
        with pytest.raises(ValueError, match="already exists"):
            p.open_position(fill2, Decimal("25000"))

    def test_target_price_stored(self):
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000)
        p.open_position(fill, Decimal("24900"), target_price=Decimal("25200"))
        assert p.position("NIFTY25JUNFUT").target_price == Decimal("25200")

    def test_equity_unchanged_at_entry_price(self):
        """equity = cash + unrealized_pnl; at entry, unrealized_pnl = 0."""
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000, cost_total=100)
        p.open_position(fill, Decimal("24900"))
        p.update_mtm("NIFTY25JUNFUT", Decimal("25000"))
        # unrealized_pnl = 0 at entry price → equity = CAPITAL - 100
        assert p.equity == self.CAPITAL - Decimal("100")


# ---------------------------------------------------------------------------
# close_position
# ---------------------------------------------------------------------------


class TestClosePosition:
    CAPITAL = Decimal("1000000")

    def setup_method(self):
        self.p = Portfolio(self.CAPITAL)
        self.inst = make_futures_inst()
        entry = make_fill(self.inst, Side.BUY, 75, 25000, cost_total=100)
        self.p.open_position(entry, Decimal("24900"))
        self.entry_fill = entry

    def test_close_creates_trade(self):
        exit_fill = make_fill(self.inst, Side.SELL, 75, 25500, cost_total=120, ts=_ts(15, 0))
        trade = self.p.close_position(exit_fill, ExitReason.TAKE_PROFIT)
        assert trade is not None
        assert not self.p.has_position("NIFTY25JUNFUT")

    def test_gross_pnl_correct(self):
        # Long 75 @ 25000, exit @ 25500 → gross = (25500 - 25000) × 75 = 37,500
        exit_fill = make_fill(self.inst, Side.SELL, 75, 25500, cost_total=120, ts=_ts(15, 0))
        trade = self.p.close_position(exit_fill, ExitReason.TAKE_PROFIT)
        assert trade.gross_pnl == Decimal("37500")

    def test_net_pnl_correct(self):
        # net = 37,500 - (100 entry cost + 120 exit cost) = 37,280
        exit_fill = make_fill(self.inst, Side.SELL, 75, 25500, cost_total=120, ts=_ts(15, 0))
        trade = self.p.close_position(exit_fill, ExitReason.TAKE_PROFIT)
        assert trade.net_pnl == Decimal("37280")

    def test_realized_pnl_updated(self):
        exit_fill = make_fill(self.inst, Side.SELL, 75, 25500, cost_total=120, ts=_ts(15, 0))
        self.p.close_position(exit_fill, ExitReason.TAKE_PROFIT)
        assert self.p.realized_pnl == Decimal("37280")

    def test_cash_updated_after_close(self):
        # initial cash = CAPITAL - 100 (entry cost)
        # after exit: cash += 37500 (gross) - 120 (exit cost) = 37380
        # final cash = CAPITAL - 100 + 37380 = CAPITAL + 37280
        exit_fill = make_fill(self.inst, Side.SELL, 75, 25500, cost_total=120, ts=_ts(15, 0))
        self.p.close_position(exit_fill, ExitReason.TAKE_PROFIT)
        expected = self.CAPITAL + Decimal("37280")
        assert self.p.cash == expected

    def test_losing_trade(self):
        # Long 75 @ 25000, exit @ 24900 → gross = (24900 - 25000) × 75 = -7500
        exit_fill = make_fill(self.inst, Side.SELL, 75, 24900, cost_total=120, ts=_ts(15, 0))
        trade = self.p.close_position(exit_fill, ExitReason.STOP_LOSS)
        assert trade.gross_pnl == Decimal("-7500")
        assert trade.net_pnl == Decimal("-7720")  # -7500 - 100 - 120

    def test_r_multiple_computed(self):
        # entry=25000, stop=24900 → per_unit_risk=100, risk_amount=7500
        # net_pnl = 37280 → R = 37280 / 7500 ≈ 4.97
        exit_fill = make_fill(self.inst, Side.SELL, 75, 25500, cost_total=120, ts=_ts(15, 0))
        trade = self.p.close_position(exit_fill, ExitReason.TAKE_PROFIT)
        expected_r = Decimal("37280") / Decimal("7500")
        assert abs(trade.r_multiple - expected_r) <= Decimal("0.001")

    def test_close_no_position_raises(self):
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        exit_fill = make_fill(inst, Side.SELL, 75, 25500, ts=_ts(15, 0))
        with pytest.raises(KeyError):
            p.close_position(exit_fill)

    def test_short_position_profit(self):
        """Short: sell 75 @ 25000, buy back @ 24500."""
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        entry = make_fill(inst, Side.SELL, 75, 25000, cost_total=100)
        p.open_position(entry, Decimal("25200"))  # stop above entry for short
        exit_fill = make_fill(inst, Side.BUY, 75, 24500, cost_total=80, ts=_ts(15, 0))
        trade = p.close_position(exit_fill, ExitReason.SIGNAL_EXIT)
        # direction = -1; gross = -1 × (24500 - 25000) × 75 = 37,500
        assert trade.gross_pnl == Decimal("37500")


# ---------------------------------------------------------------------------
# update_mtm and equity
# ---------------------------------------------------------------------------


class TestEquity:
    CAPITAL = Decimal("1000000")

    def test_equity_with_unrealized_gain(self):
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000, cost_total=100)
        p.open_position(fill, Decimal("24900"))
        p.update_mtm("NIFTY25JUNFUT", Decimal("25200"))
        # unrealized = (25200 - 25000) × 75 = 15,000
        # cash = CAPITAL - 100
        # equity = CAPITAL - 100 + 15,000 = CAPITAL + 14,900
        assert p.equity == self.CAPITAL + Decimal("14900")

    def test_equity_with_unrealized_loss(self):
        p = Portfolio(self.CAPITAL)
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000, cost_total=100)
        p.open_position(fill, Decimal("24900"))
        p.update_mtm("NIFTY25JUNFUT", Decimal("24900"))
        # unrealized = (24900 - 25000) × 75 = -7,500
        # equity = CAPITAL - 100 + (-7,500) = CAPITAL - 7,600
        assert p.equity == self.CAPITAL - Decimal("7600")

    def test_update_mtm_no_position_noop(self):
        p = Portfolio(self.CAPITAL)
        p.update_mtm("NONEXISTENT", Decimal("100"))  # should not raise

    def test_equity_no_positions(self):
        p = Portfolio(self.CAPITAL)
        assert p.equity == self.CAPITAL

    def test_equity_multiple_positions(self):
        p = Portfolio(self.CAPITAL)
        n = make_futures_inst("NIFTY25JUNFUT")
        b = Instrument(
            symbol="BANKNIFTY25JUNFUT", kite_token=2,
            instrument_type=InstrumentType.FUTURES, exchange="NFO",
            lot_size=35, tick_size=Decimal("0.05"),
        )
        p.open_position(make_fill(n, Side.BUY, 75, 25000, cost_total=100), Decimal("24900"))
        p.open_position(make_fill(b, Side.BUY, 35, 53000, cost_total=80), Decimal("52800"))
        p.update_mtm("NIFTY25JUNFUT", Decimal("25100"))     # +7500
        p.update_mtm("BANKNIFTY25JUNFUT", Decimal("52800")) # -7000
        # cash = CAPITAL - 100 - 80 = CAPITAL - 180
        # unrealized = 7500 + (-7000) = 500
        # equity = CAPITAL - 180 + 500 = CAPITAL + 320
        assert p.equity == self.CAPITAL + Decimal("320")


# ---------------------------------------------------------------------------
# update_stop / record_start_of_day
# ---------------------------------------------------------------------------


class TestUpdateStop:
    def test_stop_updated(self):
        p = Portfolio(Decimal("1000000"))
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000)
        p.open_position(fill, Decimal("24900"))
        p.update_stop("NIFTY25JUNFUT", Decimal("25000"))  # breakeven
        assert p.position("NIFTY25JUNFUT").current_stop_price == Decimal("25000")

    def test_initial_stop_unchanged_on_current_stop_update(self):
        p = Portfolio(Decimal("1000000"))
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000)
        p.open_position(fill, Decimal("24900"))
        p.update_stop("NIFTY25JUNFUT", Decimal("25000"))
        pos = p.position("NIFTY25JUNFUT")
        assert pos.initial_stop_price == Decimal("24900")  # unchanged
        assert pos.current_stop_price == Decimal("25000")  # updated

    def test_record_start_of_day(self):
        p = Portfolio(Decimal("1000000"))
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000, cost_total=100)
        p.open_position(fill, Decimal("24900"))
        p.update_mtm("NIFTY25JUNFUT", Decimal("25200"))
        p.record_start_of_day()
        # start_of_day_equity = current equity
        expected = p.equity
        assert p.start_of_day_equity == expected

    def test_update_stop_no_position_noop(self):
        p = Portfolio(Decimal("1000000"))
        p.update_stop("NONEXISTENT", Decimal("100"))  # should not raise


# ---------------------------------------------------------------------------
# positions / trades accessors return copies
# ---------------------------------------------------------------------------


class TestAccessors:
    def test_positions_is_copy(self):
        p = Portfolio(Decimal("1000000"))
        inst = make_futures_inst()
        fill = make_fill(inst, Side.BUY, 75, 25000)
        p.open_position(fill, Decimal("24900"))
        snapshot = p.positions
        snapshot.pop("NIFTY25JUNFUT")
        assert p.has_position("NIFTY25JUNFUT")  # original unaffected

    def test_trades_is_copy(self):
        p = Portfolio(Decimal("1000000"))
        inst = make_futures_inst()
        entry = make_fill(inst, Side.BUY, 75, 25000, cost_total=100)
        p.open_position(entry, Decimal("24900"))
        exit_fill = make_fill(inst, Side.SELL, 75, 25500, cost_total=120, ts=_ts(15, 0))
        p.close_position(exit_fill, ExitReason.TAKE_PROFIT)
        trades = p.trades
        trades.clear()
        assert len(p.trades) == 1  # original unaffected
