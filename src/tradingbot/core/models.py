"""Core domain models for the trading bot.

All models are immutable (frozen Pydantic models). Timestamps are always
timezone-aware IST (Asia/Kolkata, UTC+5:30). Prices use Python Decimal
throughout — never float — to avoid accumulated FP errors in P&L accounting.

Tick rounding: use `round_to_tick(price, tick_size)` to snap any price to the
nearest valid exchange tick.
"""
from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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

IST = ZoneInfo("Asia/Kolkata")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def round_to_tick(price: Decimal, tick_size: Decimal) -> Decimal:
    """Round *price* to the nearest *tick_size* toward the exchange passive side.

    The plan specifies tick_size = ₹0.05 for futures (Section 3.7). This helper
    is pure and used wherever an order price is built from a signal reference price.
    """
    if tick_size <= 0:
        raise ValueError(f"tick_size must be positive, got {tick_size}")
    ticks = (price / tick_size).to_integral_value(rounding=ROUND_HALF_UP)
    return ticks * tick_size


def ist_now() -> datetime:
    """Return the current wall-clock time in IST.

    Do NOT call this in strategy or indicator code — use the Clock abstraction
    (core/clock.py) there. This helper is for I/O-layer code only.
    # NOTE: specified in plan section 2.2 — strategies must never call datetime.now()
    """
    return datetime.now(tz=IST)


# ---------------------------------------------------------------------------
# Candle
# ---------------------------------------------------------------------------


class Candle(BaseModel):
    """OHLCV bar for a single instrument and timeframe.

    `ts` is the *open* timestamp of the bar (e.g., 09:15:00 IST for the first
    5-minute bar). All timestamps must be IST-aware; a bare datetime is rejected.
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    ts: datetime  # bar-open timestamp, must be IST-aware
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    @field_validator("ts")
    @classmethod
    def ts_must_be_ist_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Candle.ts must be timezone-aware (IST)")
        return v

    @model_validator(mode="after")
    def ohlc_consistency(self) -> "Candle":
        if self.low > self.high:
            raise ValueError(f"low={self.low} > high={self.high}")
        if not (self.low <= self.open <= self.high):
            raise ValueError(f"OHLC inconsistency: open={self.open} not in [{self.low}, {self.high}]")
        if not (self.low <= self.close <= self.high):
            raise ValueError(f"OHLC inconsistency: close={self.close} not in [{self.low}, {self.high}]")
        if self.volume < 0:
            raise ValueError(f"volume={self.volume} must be non-negative")
        return self


# ---------------------------------------------------------------------------
# Instrument
# ---------------------------------------------------------------------------


class Instrument(BaseModel):
    """Exchange-traded instrument descriptor, sourced from the Kite instrument master.

    Lot size and tick size must come from the daily instrument master (T04) — never
    hardcode them (NSE revises lot sizes periodically — Section 3.7).
    """

    model_config = ConfigDict(frozen=True)

    symbol: str
    kite_token: int
    instrument_type: InstrumentType
    exchange: str  # e.g. "NSE", "NFO"
    lot_size: int = 1  # 1 for equity; futures lot size from instrument master
    tick_size: Decimal = Decimal("0.05")
    expiry: Optional[datetime] = None  # None for equity; IST-aware for futures
    underlying: Optional[str] = None  # e.g. "NIFTY" for NIFTY futures

    @field_validator("expiry")
    @classmethod
    def expiry_must_be_ist_aware_if_set(cls, v: Optional[datetime]) -> Optional[datetime]:
        if v is not None and v.tzinfo is None:
            raise ValueError("Instrument.expiry must be timezone-aware (IST)")
        return v

    @field_validator("lot_size")
    @classmethod
    def lot_size_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError(f"lot_size must be ≥ 1, got {v}")
        return v

    @field_validator("tick_size")
    @classmethod
    def tick_size_positive(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError(f"tick_size must be positive, got {v}")
        return v


# ---------------------------------------------------------------------------
# Signal
# ---------------------------------------------------------------------------


class Signal(BaseModel):
    """Strategy intent — strategies emit Signals, never Orders (Section 2.4).

    The RiskManager validates and may resize or veto a Signal before
    OrderManager converts it to an Order.
    """

    model_config = ConfigDict(frozen=True)

    strategy_name: str
    instrument: Instrument
    side: Side
    kind: SignalKind
    ref_price: Decimal  # price the strategy computed the signal at
    stop_price: Optional[Decimal] = None  # initial stop for ENTRY signals
    target_price: Optional[Decimal] = None  # initial TP for ENTRY signals
    reason: str = ""  # human-readable explanation (logged in orders.csv)
    ts: datetime  # timestamp when signal was generated (must be IST-aware)

    @field_validator("ts")
    @classmethod
    def ts_must_be_ist_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Signal.ts must be timezone-aware (IST)")
        return v

    @model_validator(mode="after")
    def stop_required_for_entry(self) -> "Signal":
        if self.kind == SignalKind.ENTRY and self.stop_price is None:
            raise ValueError("ENTRY signals must include a stop_price")
        return self


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------


class Order(BaseModel):
    """Broker order — produced by OrderManager from a Risk-approved Signal.

    `risk_approval_token` is set by RiskManager.validate(); OrderManager refuses
    any Order that lacks it (Section 2.5).
    """

    model_config = ConfigDict(frozen=True)

    order_id: str  # broker order ID or local UUID for paper/backtest
    strategy_name: str
    instrument: Instrument
    side: Side
    order_type: OrderType
    product: ProductType
    qty: int
    price: Optional[Decimal] = None  # for LIMIT and SL orders
    trigger_price: Optional[Decimal] = None  # for SL orders
    status: OrderStatus = OrderStatus.PENDING
    risk_approval_token: str  # mandatory — set by RiskManager
    algo_id: Optional[str] = None  # SEBI algo-registration tag (live mode — Section 6)
    ts_created: datetime  # IST-aware
    ts_updated: Optional[datetime] = None  # IST-aware; set on status changes

    @field_validator("ts_created")
    @classmethod
    def ts_created_must_be_ist_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Order.ts_created must be timezone-aware (IST)")
        return v

    @field_validator("qty")
    @classmethod
    def qty_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError(f"Order.qty must be ≥ 1, got {v}")
        return v


# ---------------------------------------------------------------------------
# Fill
# ---------------------------------------------------------------------------


class Fill(BaseModel):
    """Execution report for a single order fill.

    Partial fills are modelled as multiple Fill objects against the same order_id.
    The plan treats PARTIALLY_FILLED as an anomaly (OrderStatus enum comment), so
    in normal operation there is at most one Fill per order.
    """

    model_config = ConfigDict(frozen=True)

    fill_id: str
    order_id: str
    instrument: Instrument
    side: Side
    qty: int
    fill_price: Decimal
    ts: datetime  # IST-aware fill timestamp
    strategy_name: str
    product: ProductType
    slippage_bps: Optional[Decimal] = None  # set by backtest broker
    cost_breakdown: Optional[CostBreakdown] = None  # set by backtest cost model

    @field_validator("ts")
    @classmethod
    def ts_must_be_ist_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Fill.ts must be timezone-aware (IST)")
        return v

    @field_validator("qty")
    @classmethod
    def qty_positive(cls, v: int) -> int:
        if v < 1:
            raise ValueError(f"Fill.qty must be ≥ 1, got {v}")
        return v


# ---------------------------------------------------------------------------
# CostBreakdown (forward-referenced by Fill)
# ---------------------------------------------------------------------------


class CostBreakdown(BaseModel):
    """Itemised transaction-cost breakdown for one fill (Section 4.1).

    All amounts are in INR (Decimal). Used in backtest fills and stored in
    trades.csv. Negative = cost deducted from P&L.
    """

    model_config = ConfigDict(frozen=True)

    brokerage: Decimal = Decimal("0")
    stt: Decimal = Decimal("0")
    exchange_txn: Decimal = Decimal("0")
    sebi_charges: Decimal = Decimal("0")
    stamp_duty: Decimal = Decimal("0")
    gst: Decimal = Decimal("0")
    dp_charge: Decimal = Decimal("0")  # equity sell only

    @property
    def total(self) -> Decimal:
        return (
            self.brokerage
            + self.stt
            + self.exchange_txn
            + self.sebi_charges
            + self.stamp_duty
            + self.gst
            + self.dp_charge
        )


# Resolve forward reference in Fill
Fill.model_rebuild()


# ---------------------------------------------------------------------------
# Position
# ---------------------------------------------------------------------------


class Position(BaseModel):
    """Open position snapshot — mutable state tracked by Portfolio.

    NOTE: Unlike other models, Position is NOT frozen because Portfolio updates
    it incrementally (average price, qty, MTM). Portfolio always replaces the
    Position object with a new instance (immutable update pattern) rather than
    mutating fields.
    # PLAN GAP: chose mutable=False with copy-on-write at Portfolio level to
    # honour the immutability rule while allowing incremental updates — review
    # if behaviour is wrong.
    """

    model_config = ConfigDict(frozen=True)

    instrument: Instrument
    side: Side
    qty: int  # net quantity (lots × lot_size for futures)
    avg_entry_price: Decimal
    initial_stop_price: Decimal
    current_stop_price: Decimal  # updated by trailing-stop logic
    target_price: Optional[Decimal] = None
    strategy_name: str
    product: ProductType
    ts_opened: datetime  # IST-aware
    last_mtm_price: Optional[Decimal] = None  # updated on each bar

    @field_validator("ts_opened")
    @classmethod
    def ts_must_be_ist_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Position.ts_opened must be timezone-aware (IST)")
        return v

    @property
    def unrealized_pnl(self) -> Optional[Decimal]:
        if self.last_mtm_price is None:
            return None
        multiplier = Decimal("1") if self.side == Side.BUY else Decimal("-1")
        return multiplier * (self.last_mtm_price - self.avg_entry_price) * self.qty


# ---------------------------------------------------------------------------
# Trade
# ---------------------------------------------------------------------------


class Trade(BaseModel):
    """Completed round-trip trade — one row in trades.csv (Section 4.4).

    Created by Portfolio when a position is fully closed. For S3 rollover,
    two Fills produce one Trade per leg (linked by `rollover_group_id`).
    """

    model_config = ConfigDict(frozen=True)

    trade_id: str
    strategy_name: str
    instrument: Instrument
    side: Side  # direction of the *entry*
    product: ProductType
    qty: int
    entry_price: Decimal
    exit_price: Decimal
    entry_ts: datetime  # IST-aware
    exit_ts: datetime  # IST-aware
    exit_reason: ExitReason
    gross_pnl: Decimal  # (exit - entry) × qty × direction; before costs
    total_cost: Decimal  # sum of all CostBreakdown.total for both legs
    net_pnl: Decimal  # gross_pnl - total_cost
    slippage_entry_bps: Optional[Decimal] = None
    slippage_exit_bps: Optional[Decimal] = None
    initial_stop_price: Decimal
    r_multiple: Optional[Decimal] = None  # net_pnl / (risk_amount per plan 3.1)
    holding_bars: Optional[int] = None  # number of bars held (strategy-timeframe bars)
    rollover_group_id: Optional[str] = None  # S3 rollover linkage

    @field_validator("entry_ts", "exit_ts")
    @classmethod
    def ts_must_be_ist_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("Trade timestamps must be timezone-aware (IST)")
        return v

    @model_validator(mode="after")
    def exit_after_entry(self) -> "Trade":
        if self.exit_ts <= self.entry_ts:
            raise ValueError(
                f"Trade.exit_ts ({self.exit_ts}) must be after entry_ts ({self.entry_ts})"
            )
        return self


# ---------------------------------------------------------------------------
# RegimeState
# ---------------------------------------------------------------------------


class RegimeState(BaseModel):
    """Daily regime snapshot — output of RegimeEngine (Section 1.4).

    Computed once after 18:30 IST from EOD data and consumed the next session
    by all strategies. ADX hysteresis state is serialised here so it persists
    across process restarts (the engine writes it to the SQLite journal).
    """

    model_config = ConfigDict(frozen=True)

    date: datetime  # IST-aware date (time part ignored; convention = 00:00:00 IST)
    vix_regime: VixRegime
    trend_regime: TrendRegime
    fii_bias: FiiBias
    nifty_close: Decimal
    nifty_sma200: Optional[Decimal]  # None during first-200-day warm-up
    adx_value: Optional[Decimal]  # None during warm-up
    vix_close: Decimal
    fii_net_flow_5d: Decimal  # rolling 5-session sum in ₹ crore
    is_event_blackout: bool = False
    expiry_instruments: list[str] = Field(default_factory=list)  # expiring today

    @field_validator("date")
    @classmethod
    def date_must_be_ist_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("RegimeState.date must be timezone-aware (IST)")
        return v
