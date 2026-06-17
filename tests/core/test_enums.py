"""Unit tests for core/enums.py."""
import pytest

from tradingbot.core.enums import (
    ExitReason,
    FiiBias,
    InstrumentType,
    Mode,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
    SignalKind,
    TrendRegime,
    VixRegime,
)


class TestSide:
    def test_values(self):
        assert Side.BUY.value == "BUY"
        assert Side.SELL.value == "SELL"

    def test_str_subclass(self):
        assert Side.BUY == "BUY"
        assert Side.SELL == "SELL"

    def test_membership(self):
        assert Side("BUY") is Side.BUY
        with pytest.raises(ValueError):
            Side("INVALID")


class TestOrderType:
    def test_all_values_present(self):
        assert {o.value for o in OrderType} == {"MARKET", "LIMIT", "SL", "SL-M"}

    def test_sl_m_exists_for_completeness(self):
        # SL-M must exist in enum even though Section 3.5 forbids its use in v1
        assert OrderType.SL_M.value == "SL-M"


class TestProductType:
    def test_cnc_mis_nrml(self):
        assert ProductType.CNC.value == "CNC"
        assert ProductType.MIS.value == "MIS"
        assert ProductType.NRML.value == "NRML"


class TestOrderStatus:
    def test_all_statuses_present(self):
        expected = {"PENDING", "OPEN", "TRIGGER_PENDING", "COMPLETE", "PARTIALLY_FILLED", "CANCELLED", "REJECTED"}
        assert {s.value for s in OrderStatus} == expected


class TestSignalKind:
    def test_entry_exit_modify(self):
        assert SignalKind.ENTRY.value == "ENTRY"
        assert SignalKind.EXIT.value == "EXIT"
        assert SignalKind.MODIFY.value == "MODIFY"


class TestInstrumentType:
    def test_three_types(self):
        assert {t.value for t in InstrumentType} == {"EQUITY", "INDEX", "FUTURES"}


class TestMode:
    def test_three_modes(self):
        assert {m.value for m in Mode} == {"BACKTEST", "PAPER", "LIVE"}


class TestVixRegime:
    def test_four_buckets(self):
        assert {v.value for v in VixRegime} == {"LOW", "NORMAL", "HIGH", "PANIC"}


class TestTrendRegime:
    def test_two_states(self):
        assert {t.value for t in TrendRegime} == {"TRENDING", "RANGING"}


class TestFiiBias:
    def test_three_biases(self):
        assert {f.value for f in FiiBias} == {"POSITIVE", "NEGATIVE", "NEUTRAL"}


class TestExitReason:
    def test_all_reasons_present(self):
        expected = {
            "STOP_LOSS", "TAKE_PROFIT", "TIME_EXIT", "SIGNAL_EXIT",
            "EOD_SQUAREOFF", "ROLLOVER", "CIRCUIT_EXIT", "CIRCUIT_BREAKER", "KILL_SWITCH",
        }
        assert {r.value for r in ExitReason} == expected
