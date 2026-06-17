"""Tests for backtest/slippage.py (T15)."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from tradingbot.backtest.slippage import (
    LiquidityRejectError,
    SlippageBucket,
    apply_slippage,
    bps_for_bucket,
    check_volume,
    classify_instrument,
    fill_at_open,
    fill_stop,
    fill_tp_limit,
)
from tradingbot.core.enums import InstrumentType, Side
from tradingbot.core.models import Candle, Instrument

IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def make_candle(
    symbol: str,
    open_: float,
    high: float,
    low: float,
    close: float,
    volume: int = 10000,
    ts: datetime | None = None,
) -> Candle:
    if ts is None:
        ts = datetime(2025, 6, 2, 9, 15, tzinfo=IST)
    return Candle(
        symbol=symbol,
        ts=ts,
        open=Decimal(str(open_)),
        high=Decimal(str(high)),
        low=Decimal(str(low)),
        close=Decimal(str(close)),
        volume=volume,
    )


def make_futures_instrument(symbol: str = "NIFTY25JUNFUT") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=1,
        instrument_type=InstrumentType.FUTURES,
        exchange="NFO",
        lot_size=75,
        tick_size=Decimal("0.05"),
    )


def make_equity_instrument(symbol: str = "RELIANCE") -> Instrument:
    return Instrument(
        symbol=symbol,
        kite_token=2,
        instrument_type=InstrumentType.EQUITY,
        exchange="NSE",
        lot_size=1,
        tick_size=Decimal("0.05"),
    )


# ---------------------------------------------------------------------------
# classify_instrument
# ---------------------------------------------------------------------------


class TestClassifyInstrument:
    def test_futures_always_futures_bucket(self):
        inst = make_futures_instrument()
        assert classify_instrument(inst, frozenset()) == SlippageBucket.FUTURES

    def test_equity_in_top10(self):
        inst = make_equity_instrument("RELIANCE")
        assert classify_instrument(inst, frozenset(["RELIANCE"])) == SlippageBucket.TOP10

    def test_equity_not_in_top10(self):
        inst = make_equity_instrument("YESBANK")
        assert classify_instrument(inst, frozenset(["RELIANCE"])) == SlippageBucket.STANDARD

    def test_equity_empty_top10(self):
        inst = make_equity_instrument("RELIANCE")
        assert classify_instrument(inst, frozenset()) == SlippageBucket.STANDARD


# ---------------------------------------------------------------------------
# bps_for_bucket
# ---------------------------------------------------------------------------


def test_bps_futures():
    assert bps_for_bucket(SlippageBucket.FUTURES) == Decimal("2")


def test_bps_top10():
    assert bps_for_bucket(SlippageBucket.TOP10) == Decimal("5")


def test_bps_standard():
    assert bps_for_bucket(SlippageBucket.STANDARD) == Decimal("10")


# ---------------------------------------------------------------------------
# apply_slippage
# ---------------------------------------------------------------------------


class TestApplySlippage:
    def test_buy_increases_price(self):
        # price=1000, BUY, 2 bps → 1000 × 1.0002 = 1000.20
        result = apply_slippage(Decimal("1000"), Side.BUY, SlippageBucket.FUTURES)
        assert abs(result - Decimal("1000.20")) <= Decimal("0.001")

    def test_sell_decreases_price(self):
        # price=1000, SELL, 2 bps → 1000 × 0.9998 = 999.80
        result = apply_slippage(Decimal("1000"), Side.SELL, SlippageBucket.FUTURES)
        assert abs(result - Decimal("999.80")) <= Decimal("0.001")

    def test_top10_buy_5bps(self):
        # price=500, BUY, 5 bps → 500 × 1.0005 = 500.25
        result = apply_slippage(Decimal("500"), Side.BUY, SlippageBucket.TOP10)
        assert abs(result - Decimal("500.25")) <= Decimal("0.001")

    def test_standard_sell_10bps(self):
        # price=200, SELL, 10 bps → 200 × 0.9990 = 199.80
        result = apply_slippage(Decimal("200"), Side.SELL, SlippageBucket.STANDARD)
        assert abs(result - Decimal("199.80")) <= Decimal("0.001")


# ---------------------------------------------------------------------------
# check_volume
# ---------------------------------------------------------------------------


class TestCheckVolume:
    def test_passes_within_limit(self):
        check_volume(499, 10000)  # 499 < 500 = 5% of 10000

    def test_passes_at_boundary(self):
        check_volume(500, 10000)  # exactly 5% — should pass (not strictly greater)

    def test_fails_over_limit(self):
        with pytest.raises(LiquidityRejectError):
            check_volume(501, 10000)  # 501 > 500

    def test_fails_zero_volume(self):
        with pytest.raises(LiquidityRejectError):
            check_volume(1, 0)

    def test_fails_large_order_small_volume(self):
        with pytest.raises(LiquidityRejectError):
            check_volume(1000, 100)  # 1000 > 5


# ---------------------------------------------------------------------------
# fill_at_open (MARKET order)
# ---------------------------------------------------------------------------


class TestFillAtOpen:
    BAR = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24900, close=25100, volume=5000)

    def test_buy_fills_at_open_plus_slippage(self):
        # 25000 × (1 + 2/10000) = 25000 × 1.0002 = 25005
        price = fill_at_open(self.BAR, 75, Side.BUY, SlippageBucket.FUTURES)
        assert abs(price - Decimal("25005")) <= Decimal("0.01")

    def test_sell_fills_at_open_minus_slippage(self):
        # 25000 × (1 - 2/10000) = 25000 × 0.9998 = 24995
        price = fill_at_open(self.BAR, 75, Side.SELL, SlippageBucket.FUTURES)
        assert abs(price - Decimal("24995")) <= Decimal("0.01")

    def test_liquidity_reject(self):
        with pytest.raises(LiquidityRejectError):
            fill_at_open(self.BAR, 260, Side.BUY, SlippageBucket.FUTURES)  # 260 > 5% of 5000=250


# ---------------------------------------------------------------------------
# fill_stop
# ---------------------------------------------------------------------------


class TestFillStop:
    """Section 4.2 stop-loss fill scenarios."""

    def test_sell_stop_normal_trigger(self):
        """Bar.low crosses SELL stop trigger — fills at trigger + slippage."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25100, low=24800, close=24850)
        trigger = Decimal("24900")
        price = fill_stop(bar, 75, Side.SELL, trigger, SlippageBucket.FUTURES)
        # trigger × (1 - 2 bps) = 24900 × 0.9998 = 24895.02
        assert price is not None
        assert abs(price - Decimal("24895.02")) <= Decimal("0.01")

    def test_sell_stop_not_triggered(self):
        """Bar.low does not cross trigger — no fill."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25100, low=24950, close=25000)
        trigger = Decimal("24900")
        assert fill_stop(bar, 75, Side.SELL, trigger, SlippageBucket.FUTURES) is None

    def test_sell_stop_gap_through(self):
        """Bar opens below SELL stop trigger — gap-through, fills at open + slippage."""
        bar = make_candle("NIFTY25JUNFUT", open_=24800, high=24900, low=24750, close=24850)
        trigger = Decimal("24900")  # gap opened below trigger
        price = fill_stop(bar, 75, Side.SELL, trigger, SlippageBucket.FUTURES)
        # open × (1 - 2 bps) = 24800 × 0.9998 = 24795.04
        assert price is not None
        assert abs(price - Decimal("24795.04")) <= Decimal("0.01")

    def test_buy_stop_normal_trigger(self):
        """Bar.high crosses BUY stop trigger (protecting short)."""
        bar = make_candle("NIFTY25JUNFUT", open_=24900, high=25100, low=24850, close=25050)
        trigger = Decimal("25000")
        price = fill_stop(bar, 75, Side.BUY, trigger, SlippageBucket.FUTURES)
        # trigger × (1 + 2 bps) = 25000 × 1.0002 = 25005
        assert price is not None
        assert abs(price - Decimal("25005")) <= Decimal("0.01")

    def test_buy_stop_gap_through(self):
        """Bar opens above BUY stop trigger — gap-through."""
        bar = make_candle("NIFTY25JUNFUT", open_=25100, high=25200, low=25050, close=25150)
        trigger = Decimal("25000")
        price = fill_stop(bar, 75, Side.BUY, trigger, SlippageBucket.FUTURES)
        # open × (1 + 2 bps) = 25100 × 1.0002 = 25105.02
        assert price is not None
        assert abs(price - Decimal("25105.02")) <= Decimal("0.01")

    def test_stop_liquidity_reject(self):
        bar = make_candle("NIFTY25JUNFUT", open_=24800, high=24900, low=24750, close=24850, volume=100)
        with pytest.raises(LiquidityRejectError):
            fill_stop(bar, 10, Side.SELL, Decimal("24900"), SlippageBucket.FUTURES)

    def test_sell_stop_at_exact_trigger(self):
        """Bar.low exactly equals trigger → triggers (≤ for SELL stops)."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25100, low=24900, close=24950)
        trigger = Decimal("24900")
        price = fill_stop(bar, 75, Side.SELL, trigger, SlippageBucket.FUTURES)
        assert price is not None


# ---------------------------------------------------------------------------
# fill_tp_limit
# ---------------------------------------------------------------------------


class TestFillTpLimit:
    """Section 4.2 take-profit limit fill scenarios."""

    TICK = Decimal("0.05")

    def test_sell_tp_triggered_1_tick_through(self):
        """Bar.high ≥ limit + 1 tick — fills at limit_price, no slippage."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24980, close=25100)
        limit = Decimal("25100")
        # bar.high = 25200 ≥ 25100 + 0.05 = 25100.05
        price = fill_tp_limit(bar, 75, Side.SELL, limit, self.TICK)
        assert price == limit  # no slippage

    def test_sell_tp_exactly_at_limit_not_triggered(self):
        """Bar.high exactly at limit (not 1 tick through) — no fill."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25100, low=24980, close=25050)
        limit = Decimal("25100")
        assert fill_tp_limit(bar, 75, Side.SELL, limit, self.TICK) is None

    def test_sell_tp_below_limit_not_triggered(self):
        """Bar.high below limit — no fill."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25050, low=24980, close=25020)
        limit = Decimal("25100")
        assert fill_tp_limit(bar, 75, Side.SELL, limit, self.TICK) is None

    def test_buy_tp_triggered(self):
        """Bar.low ≤ limit - 1 tick — fills at limit_price (closing short)."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25020, low=24800, close=24850)
        limit = Decimal("24900")
        # bar.low = 24800 ≤ 24900 - 0.05 = 24899.95
        price = fill_tp_limit(bar, 75, Side.BUY, limit, self.TICK)
        assert price == limit

    def test_buy_tp_not_triggered(self):
        """Bar.low exactly at limit (no 1 tick through) — no fill."""
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25020, low=24900, close=24950)
        limit = Decimal("24900")
        assert fill_tp_limit(bar, 75, Side.BUY, limit, self.TICK) is None

    def test_tp_liquidity_reject(self):
        bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24980, close=25100, volume=100)
        with pytest.raises(LiquidityRejectError):
            fill_tp_limit(bar, 10, Side.SELL, Decimal("25100"), self.TICK)

    def test_tp_no_slippage_returned(self):
        """Confirm fill_tp_limit returns exactly limit_price, no slippage adjustment."""
        bar = make_candle("RELIANCE", open_=2800, high=2900, low=2790, close=2850)
        limit = Decimal("2850")
        price = fill_tp_limit(bar, 10, Side.SELL, limit, self.TICK)
        assert price == limit


# ---------------------------------------------------------------------------
# Same-bar SL+TP ambiguity — fill_stop takes priority (tested indirectly
# via the broker; the slippage module itself is stateless)
# ---------------------------------------------------------------------------

def test_both_stop_and_tp_triggered_on_same_bar():
    """Both SL and TP can trigger on the same bar — slippage functions return values
    independently. The broker resolves the conflict (SL first) using these results."""
    bar = make_candle("NIFTY25JUNFUT", open_=25000, high=25200, low=24800, close=25000)
    tick = Decimal("0.05")

    sl_trigger = Decimal("24900")  # bar.low=24800 crosses SELL stop
    tp_limit = Decimal("25100")    # bar.high=25200 is 1+ tick through TP

    sl_price = fill_stop(bar, 75, Side.SELL, sl_trigger, SlippageBucket.FUTURES)
    tp_price = fill_tp_limit(bar, 75, Side.SELL, tp_limit, tick)

    assert sl_price is not None
    assert tp_price is not None  # both triggered — broker must choose SL
