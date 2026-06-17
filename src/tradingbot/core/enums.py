"""Shared enums for the trading bot.

These enums are deliberately small and closed: they describe broker- and
domain-level concepts (order lifecycle, sides, regimes) that do not change
when a new strategy is added. Strategy *names* are plain strings (see
strategies/registry.py) so that adding a strategy never requires editing
this file.
"""
from __future__ import annotations

from enum import Enum


class Side(str, Enum):
    """Transaction direction for an order/position/fill."""

    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    """Broker order types.

    SL_M (stop-loss market) is included for completeness only — Section 3.5
    forbids its use ("never SL-M on options — moot in v1, but keep the
    rule"). Risk/order-manager code must never emit SL_M in v1.
    """

    MARKET = "MARKET"
    LIMIT = "LIMIT"
    SL = "SL"
    SL_M = "SL-M"


class ProductType(str, Enum):
    """Broker product/margin type.

    CNC = cash-and-carry delivery (S2), MIS = intraday margin (S1),
    NRML = normal carry-forward F&O (S3).
    """

    CNC = "CNC"
    MIS = "MIS"
    NRML = "NRML"


class OrderStatus(str, Enum):
    """Order lifecycle states.

    PARTIALLY_FILLED and TRIGGER_PENDING reflect real broker order states
    (Kite reports both) even though strategy-level logic in this plan never
    relies on partial fills.
    # PLAN GAP: chose to include PARTIALLY_FILLED/TRIGGER_PENDING because the
    # kite_broker (T20) and reconcile (T21) modules must be able to map real
    # broker order states without losing information; downstream policy
    # treats an unexpected PARTIALLY_FILLED as an anomaly to reconcile, not a
    # normal flow state — review if behaviour is wrong.
    """

    PENDING = "PENDING"
    OPEN = "OPEN"
    TRIGGER_PENDING = "TRIGGER_PENDING"
    COMPLETE = "COMPLETE"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class SignalKind(str, Enum):
    """Intent expressed by a Strategy via a Signal (Section 2.4)."""

    ENTRY = "ENTRY"
    EXIT = "EXIT"
    MODIFY = "MODIFY"


class InstrumentType(str, Enum):
    """Broad instrument category, used by the cost model (Section 4.1)."""

    EQUITY = "EQUITY"
    INDEX = "INDEX"
    FUTURES = "FUTURES"


class Mode(str, Enum):
    """Run mode — selects the Broker implementation (Section 2.4)."""

    BACKTEST = "BACKTEST"
    PAPER = "PAPER"
    LIVE = "LIVE"


class VixRegime(str, Enum):
    """India VIX regime buckets (Section 1.4).

    LOW < 13; NORMAL 13-20; HIGH 20.01-28; PANIC > 28.
    """

    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    PANIC = "PANIC"


class TrendRegime(str, Enum):
    """NIFTY ADX(14) trend regime with hysteresis (Section 1.4)."""

    TRENDING = "TRENDING"
    RANGING = "RANGING"


class FiiBias(str, Enum):
    """Rolling 5-session FII net cash-equity flow bias (Section 1.4)."""

    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"
    NEUTRAL = "NEUTRAL"


class ExitReason(str, Enum):
    """Why a Trade/Position was closed — used in trades.csv (Section 4.4)."""

    STOP_LOSS = "STOP_LOSS"
    TAKE_PROFIT = "TAKE_PROFIT"
    TIME_EXIT = "TIME_EXIT"
    SIGNAL_EXIT = "SIGNAL_EXIT"
    EOD_SQUAREOFF = "EOD_SQUAREOFF"
    ROLLOVER = "ROLLOVER"
    CIRCUIT_EXIT = "CIRCUIT_EXIT"
    CIRCUIT_BREAKER = "CIRCUIT_BREAKER"
    KILL_SWITCH = "KILL_SWITCH"
