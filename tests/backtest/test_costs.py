"""Tests for backtest/costs.py (T14).

All expected values are computed by hand from the Section 4.1 formulas and the
rates in config/costs.yaml. Straddling dates are included for the two STT
step-change boundaries:
  - 30-Sep-2024 / 01-Oct-2024  (0.0125% → 0.02%)
  - 31-Mar-2026 / 01-Apr-2026  (0.02%   → 0.05%)
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
import yaml

from tradingbot.backtest.costs import compute_cost
from tradingbot.core.config import _parse_costs
from tradingbot.core.enums import InstrumentType, ProductType, Side
from tradingbot.core.models import CostBreakdown

# ---------------------------------------------------------------------------
# Shared fixture: load CostConfig from the real costs.yaml
# ---------------------------------------------------------------------------

COSTS_YAML = (
    __file__
    .replace("tests/backtest/test_costs.py", "config/costs.yaml")
    .replace("tests\\backtest\\test_costs.py", "config\\costs.yaml")
)


@pytest.fixture(scope="module")
def cost_cfg():
    with open(COSTS_YAML) as f:
        raw = yaml.safe_load(f)
    return _parse_costs(raw)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _d(v: str) -> Decimal:
    return Decimal(v)


def assert_breakdown_close(actual: CostBreakdown, expected: CostBreakdown, tol: str = "0.001") -> None:
    """Assert each field matches within ±tol INR."""
    t = _d(tol)
    assert abs(actual.brokerage - expected.brokerage) <= t, f"brokerage {actual.brokerage} != {expected.brokerage}"
    assert abs(actual.stt - expected.stt) <= t, f"stt {actual.stt} != {expected.stt}"
    assert abs(actual.exchange_txn - expected.exchange_txn) <= t, f"exchange_txn {actual.exchange_txn} != {expected.exchange_txn}"
    assert abs(actual.sebi_charges - expected.sebi_charges) <= t, f"sebi_charges {actual.sebi_charges} != {expected.sebi_charges}"
    assert abs(actual.stamp_duty - expected.stamp_duty) <= t, f"stamp_duty {actual.stamp_duty} != {expected.stamp_duty}"
    assert abs(actual.gst - expected.gst) <= t, f"gst {actual.gst} != {expected.gst}"
    assert abs(actual.dp_charge - expected.dp_charge) <= t, f"dp_charge {actual.dp_charge} != {expected.dp_charge}"
    assert abs(actual.total - expected.total) <= t, f"total {actual.total} != {expected.total}"


# ===========================================================================
# Equity Delivery (S2, CNC)
# ===========================================================================

class TestEquityDelivery:
    """Section 4.1 equity delivery cost profile.

    V = ₹1,00,000
    brokerage:    0
    stt (buy):    round(0.001 × 100000) = 100
    stt (sell):   round(0.001 × 100000) = 100
    exchange_txn: 0.0000297 × 100000 = 2.97
    sebi:         0.000001  × 100000 = 0.10
    stamp (buy):  0.00015   × 100000 = 15.00
    stamp (sell): 0
    gst:          0.18 × (0 + 2.97 + 0.10) = 0.18 × 3.07 = 0.5526
    dp (sell):    15.93
    """

    VALUE = _d("100000")
    DATE = date(2024, 6, 1)

    def test_delivery_buy(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.CNC,
            self.VALUE, self.DATE, cost_cfg,
        )
        expected = CostBreakdown(
            brokerage=_d("0"),
            stt=_d("100"),
            exchange_txn=_d("2.97"),
            sebi_charges=_d("0.10"),
            stamp_duty=_d("15.00"),
            gst=_d("0.5526"),
            dp_charge=_d("0"),
        )
        assert_breakdown_close(result, expected)

    def test_delivery_sell(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.SELL, ProductType.CNC,
            self.VALUE, self.DATE, cost_cfg,
        )
        expected = CostBreakdown(
            brokerage=_d("0"),
            stt=_d("100"),
            exchange_txn=_d("2.97"),
            sebi_charges=_d("0.10"),
            stamp_duty=_d("0"),
            gst=_d("0.5526"),
            dp_charge=_d("15.93"),
        )
        assert_breakdown_close(result, expected)

    def test_delivery_sell_total(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.SELL, ProductType.CNC,
            self.VALUE, self.DATE, cost_cfg,
        )
        # total = 0 + 100 + 2.97 + 0.10 + 0 + 0.5526 + 15.93 = 119.5526
        assert abs(result.total - _d("119.5526")) <= _d("0.001")

    def test_delivery_buy_no_dp_charge(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.CNC,
            self.VALUE, self.DATE, cost_cfg,
        )
        assert result.dp_charge == _d("0")

    def test_delivery_buy_no_stamp_duty_on_sell(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.SELL, ProductType.CNC,
            self.VALUE, self.DATE, cost_cfg,
        )
        assert result.stamp_duty == _d("0")

    def test_stt_rounds_to_nearest_rupee_buy(self, cost_cfg):
        # V = ₹50,001 → raw STT = 0.001 × 50001 = 50.001 → rounds to 50
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.CNC,
            _d("50001"), self.DATE, cost_cfg,
        )
        assert result.stt == _d("50")

    def test_stt_rounds_half_up(self, cost_cfg):
        # V = ₹50,500 → raw STT = 0.001 × 50500 = 50.5 → rounds HALF_UP to 51
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.CNC,
            _d("50500"), self.DATE, cost_cfg,
        )
        assert result.stt == _d("51")


# ===========================================================================
# Equity Intraday (MIS)
# ===========================================================================

class TestEquityIntraday:
    """Section 4.1 equity intraday cost profile.

    V = ₹1,00,000
    brokerage:    min(0.0003 × 100000, 20) = min(30, 20) = 20
    stt (buy):    0
    stt (sell):   round(0.00025 × 100000) = round(25) = 25
    exchange_txn: 0.0000297 × 100000 = 2.97
    sebi:         0.000001  × 100000 = 0.10
    stamp (buy):  0.00003   × 100000 = 3.00
    stamp (sell): 0
    gst:          0.18 × (20 + 2.97 + 0.10) = 0.18 × 23.07 = 4.1526
    dp:           0
    """

    VALUE = _d("100000")
    DATE = date(2024, 6, 1)

    def test_intraday_buy(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.MIS,
            self.VALUE, self.DATE, cost_cfg,
        )
        expected = CostBreakdown(
            brokerage=_d("20"),
            stt=_d("0"),
            exchange_txn=_d("2.97"),
            sebi_charges=_d("0.10"),
            stamp_duty=_d("3.00"),
            gst=_d("4.1526"),
            dp_charge=_d("0"),
        )
        assert_breakdown_close(result, expected)

    def test_intraday_sell(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.SELL, ProductType.MIS,
            self.VALUE, self.DATE, cost_cfg,
        )
        expected = CostBreakdown(
            brokerage=_d("20"),
            stt=_d("25"),
            exchange_txn=_d("2.97"),
            sebi_charges=_d("0.10"),
            stamp_duty=_d("0"),
            gst=_d("4.1526"),
            dp_charge=_d("0"),
        )
        assert_breakdown_close(result, expected)

    def test_intraday_buy_no_stt(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.MIS,
            self.VALUE, self.DATE, cost_cfg,
        )
        assert result.stt == _d("0")

    def test_brokerage_cap_small_value(self, cost_cfg):
        # V = ₹5,000 → 0.03% × 5000 = 1.5 < 20, so brokerage = 1.5
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.MIS,
            _d("5000"), self.DATE, cost_cfg,
        )
        assert abs(result.brokerage - _d("1.5")) <= _d("0.001")

    def test_brokerage_cap_large_value(self, cost_cfg):
        # V = ₹1,00,000 → 0.03% × 100000 = 30 > 20, so brokerage = 20
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.MIS,
            _d("100000"), self.DATE, cost_cfg,
        )
        assert result.brokerage == _d("20")

    def test_no_dp_charge(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.SELL, ProductType.MIS,
            self.VALUE, self.DATE, cost_cfg,
        )
        assert result.dp_charge == _d("0")


# ===========================================================================
# Index Futures (S1/S3, FUTURES + MIS or NRML)
# ===========================================================================

class TestIndexFutures:
    """Section 4.1 index futures cost profile, with date-dependent STT.

    STT rates:
      - before 01-Oct-2024:  0.0125% (rate_pct = 0.000125)
      - 01-Oct-2024 to 31-Mar-2026:  0.02% (rate_pct = 0.0002)
      - from 01-Apr-2026:  0.05% (rate_pct = 0.0005)
    """

    VALUE = _d("1000000")  # ₹10,00,000

    # --- pre Oct-2024 ---

    def test_futures_sell_pre_oct2024(self, cost_cfg):
        """STT = round(0.0001250 × 1000000) = round(125) = 125."""
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            self.VALUE, date(2024, 9, 30), cost_cfg,
        )
        assert result.stt == _d("125")

    # --- boundary: 01-Oct-2024 ---

    def test_futures_sell_oct2024_start(self, cost_cfg):
        """STT = round(0.0002 × 1000000) = round(200) = 200."""
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            self.VALUE, date(2024, 10, 1), cost_cfg,
        )
        assert result.stt == _d("200")

    def test_futures_sell_within_oct2024_mar2026(self, cost_cfg):
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.NRML,
            self.VALUE, date(2025, 6, 15), cost_cfg,
        )
        assert result.stt == _d("200")

    # --- boundary: 01-Apr-2026 ---

    def test_futures_sell_mar2026_last_day(self, cost_cfg):
        """STT = round(0.0002 × 1000000) = 200 (not yet 0.05%)."""
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            self.VALUE, date(2026, 3, 31), cost_cfg,
        )
        assert result.stt == _d("200")

    def test_futures_sell_apr2026_start(self, cost_cfg):
        """STT = round(0.0005 × 1000000) = round(500) = 500."""
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            self.VALUE, date(2026, 4, 1), cost_cfg,
        )
        assert result.stt == _d("500")

    def test_futures_sell_current_date(self, cost_cfg):
        """As of 2026-06-16 (today), STT rate is 0.05%."""
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.NRML,
            self.VALUE, date(2026, 6, 16), cost_cfg,
        )
        assert result.stt == _d("500")

    def test_futures_buy_no_stt(self, cost_cfg):
        """No STT on futures buy."""
        result = compute_cost(
            InstrumentType.FUTURES, Side.BUY, ProductType.MIS,
            self.VALUE, date(2026, 6, 16), cost_cfg,
        )
        assert result.stt == _d("0")

    def test_futures_buy_full_breakdown(self, cost_cfg):
        """V = ₹10,00,000, buy, NRML, any date.

        brokerage:    min(0.0003 × 1000000, 20) = min(300, 20) = 20
        stt:          0 (buy)
        exchange_txn: 0.0000173 × 1000000 = 17.30
        sebi:         0.000001  × 1000000 = 1.00
        stamp (buy):  0.00002   × 1000000 = 20.00
        gst:          0.18 × (20 + 17.30 + 1.00) = 0.18 × 38.30 = 6.894
        dp:           0
        total:        20 + 0 + 17.30 + 1.00 + 20 + 6.894 + 0 = 65.194
        """
        result = compute_cost(
            InstrumentType.FUTURES, Side.BUY, ProductType.NRML,
            self.VALUE, date(2026, 6, 16), cost_cfg,
        )
        expected = CostBreakdown(
            brokerage=_d("20"),
            stt=_d("0"),
            exchange_txn=_d("17.30"),
            sebi_charges=_d("1.00"),
            stamp_duty=_d("20.00"),
            gst=_d("6.894"),
            dp_charge=_d("0"),
        )
        assert_breakdown_close(result, expected)
        assert abs(result.total - _d("65.194")) <= _d("0.001")

    def test_futures_sell_full_breakdown_apr2026(self, cost_cfg):
        """V = ₹10,00,000, sell, MIS, 2026-04-01.

        brokerage:    min(300, 20) = 20
        stt:          round(0.0005 × 1000000) = round(500) = 500
        exchange_txn: 0.0000173 × 1000000 = 17.30
        sebi:         0.000001  × 1000000 = 1.00
        stamp:        0 (sell)
        gst:          0.18 × (20 + 17.30 + 1.00) = 6.894
        dp:           0
        total:        20 + 500 + 17.30 + 1.00 + 0 + 6.894 + 0 = 545.194
        """
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            self.VALUE, date(2026, 4, 1), cost_cfg,
        )
        expected = CostBreakdown(
            brokerage=_d("20"),
            stt=_d("500"),
            exchange_txn=_d("17.30"),
            sebi_charges=_d("1.00"),
            stamp_duty=_d("0"),
            gst=_d("6.894"),
            dp_charge=_d("0"),
        )
        assert_breakdown_close(result, expected)
        assert abs(result.total - _d("545.194")) <= _d("0.001")

    def test_futures_brokerage_cap_small_value(self, cost_cfg):
        # V = ₹5,000 → 0.03% × 5000 = 1.5 < 20, so brokerage = 1.5
        result = compute_cost(
            InstrumentType.FUTURES, Side.BUY, ProductType.MIS,
            _d("5000"), date(2024, 6, 1), cost_cfg,
        )
        assert abs(result.brokerage - _d("1.5")) <= _d("0.001")

    def test_futures_no_dp_charge(self, cost_cfg):
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.NRML,
            self.VALUE, date(2024, 6, 1), cost_cfg,
        )
        assert result.dp_charge == _d("0")

    def test_nrml_and_mis_same_cost(self, cost_cfg):
        """ProductType doesn't affect cost calculation for futures — only FUTURES
        instrument type matters (Section 4.1 has no MIS/NRML distinction for futures)."""
        mis = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            self.VALUE, date(2025, 1, 15), cost_cfg,
        )
        nrml = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.NRML,
            self.VALUE, date(2025, 1, 15), cost_cfg,
        )
        assert mis == nrml

    def test_stt_rounding_futures(self, cost_cfg):
        # V = ₹1,001,000, sell, pre-Oct-2024 (rate 0.0001250)
        # raw STT = 0.0001250 × 1001000 = 125.125 → rounds HALF_UP to 125
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            _d("1001000"), date(2024, 9, 30), cost_cfg,
        )
        assert result.stt == _d("125")

    def test_stt_rounding_half_up_futures(self, cost_cfg):
        # V = ₹1,002,000, sell, pre-Oct-2024 (rate 0.0001250)
        # raw STT = 0.0001250 × 1002000 = 125.25 → rounds HALF_UP to 125
        # (still rounds down since .25 < .5)
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            _d("1002000"), date(2024, 9, 30), cost_cfg,
        )
        assert result.stt == _d("125")


# ===========================================================================
# GST composition check — GST is on (brokerage + exchange_txn + sebi), NOT on STT
# ===========================================================================

class TestGstComposition:
    def test_gst_excludes_stt_and_stamp(self, cost_cfg):
        """GST must be 18% of (brokerage + exchange_txn + sebi_charges) only."""
        result = compute_cost(
            InstrumentType.FUTURES, Side.SELL, ProductType.MIS,
            _d("1000000"), date(2026, 4, 1), cost_cfg,
        )
        # brokerage=20, exchange_txn=17.30, sebi=1.00 → gst = 0.18 × 38.30 = 6.894
        expected_gst = _d("0.18") * (result.brokerage + result.exchange_txn + result.sebi_charges)
        assert abs(result.gst - expected_gst) <= _d("0.001")

    def test_gst_delivery_no_brokerage(self, cost_cfg):
        """Delivery equity has zero brokerage — GST on exchange_txn + sebi only."""
        result = compute_cost(
            InstrumentType.EQUITY, Side.BUY, ProductType.CNC,
            _d("100000"), date(2024, 6, 1), cost_cfg,
        )
        expected_gst = _d("0.18") * (result.exchange_txn + result.sebi_charges)
        assert abs(result.gst - expected_gst) <= _d("0.001")


# ===========================================================================
# CostBreakdown.total property sanity
# ===========================================================================

class TestBreakdownTotal:
    def test_total_is_sum_of_components(self, cost_cfg):
        result = compute_cost(
            InstrumentType.EQUITY, Side.SELL, ProductType.CNC,
            _d("250000"), date(2025, 3, 10), cost_cfg,
        )
        expected_total = (
            result.brokerage
            + result.stt
            + result.exchange_txn
            + result.sebi_charges
            + result.stamp_duty
            + result.gst
            + result.dp_charge
        )
        assert result.total == expected_total
