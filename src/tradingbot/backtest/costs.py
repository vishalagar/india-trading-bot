"""Transaction cost model (Section 4.1, plan T14).

All amounts are in INR as Decimal. The function is pure — no I/O, no network.
Rates come from costs.yaml via CostConfig which the caller loads at startup.

PLAN GAP (DP charge deduplication): Section 4.1 specifies "₹15.93 per scrip
per sell day". This function adds ₹15.93 on every equity-delivery sell fill.
The backtest engine (T17) must deduplicate by (scrip, trade_date) before
summing DP charges — only one DP charge per scrip per calendar day, even if
there are multiple sell fills (which should not occur in v1 since positions are
entered and exited whole, but the engine must enforce it for correctness).
"""
from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from tradingbot.core.config import (
    CostConfig,
    EquityDeliveryCostConfig,
    EquityIntradayCostConfig,
    FuturesCostConfig,
)
from tradingbot.core.enums import InstrumentType, ProductType, Side
from tradingbot.core.models import CostBreakdown


def _d(v: float | str) -> Decimal:
    return Decimal(str(v))


def _round_stt(amount: Decimal) -> Decimal:
    """STT rounds to the nearest rupee (Section 4.1 implementation notes)."""
    return amount.to_integral_value(rounding=ROUND_HALF_UP)


def _brokerage_capped(rate: float, cap_inr: float, value: Decimal) -> Decimal:
    """min(rate × value, cap) brokerage — per-order cap (Section 4.1)."""
    raw = _d(rate) * value
    return min(raw, _d(cap_inr))


def _equity_delivery_cost(
    side: Side,
    value: Decimal,
    cfg: EquityDeliveryCostConfig,
) -> CostBreakdown:
    brokerage = Decimal("0")  # zero brokerage for delivery (Section 4.1)

    if side == Side.BUY:
        stt = _round_stt(_d(cfg.stt_buy_pct) * value)
        stamp_duty = _d(cfg.stamp_duty_buy_pct) * value
        dp_charge = Decimal("0")
    else:
        stt = _round_stt(_d(cfg.stt_sell_pct) * value)
        stamp_duty = Decimal("0")
        dp_charge = _d(cfg.dp_charge_inr)

    exchange_txn = _d(cfg.exchange_txn_pct) * value
    sebi_charges = _d(cfg.sebi_charges_pct) * value
    gst = _d(cfg.gst_rate) * (brokerage + exchange_txn + sebi_charges)

    return CostBreakdown(
        brokerage=brokerage,
        stt=stt,
        exchange_txn=exchange_txn,
        sebi_charges=sebi_charges,
        stamp_duty=stamp_duty,
        gst=gst,
        dp_charge=dp_charge,
    )


def _equity_intraday_cost(
    side: Side,
    value: Decimal,
    cfg: EquityIntradayCostConfig,
) -> CostBreakdown:
    brokerage = _brokerage_capped(cfg.brokerage_pct, cfg.brokerage_cap_inr, value)

    stt = _round_stt(_d(cfg.stt_sell_pct) * value) if side == Side.SELL else Decimal("0")
    stamp_duty = _d(cfg.stamp_duty_buy_pct) * value if side == Side.BUY else Decimal("0")

    exchange_txn = _d(cfg.exchange_txn_pct) * value
    sebi_charges = _d(cfg.sebi_charges_pct) * value
    gst = _d(cfg.gst_rate) * (brokerage + exchange_txn + sebi_charges)

    return CostBreakdown(
        brokerage=brokerage,
        stt=stt,
        exchange_txn=exchange_txn,
        sebi_charges=sebi_charges,
        stamp_duty=stamp_duty,
        gst=gst,
        dp_charge=Decimal("0"),
    )


def _futures_cost(
    side: Side,
    value: Decimal,
    trade_date: date,
    cfg: FuturesCostConfig,
) -> CostBreakdown:
    brokerage = _brokerage_capped(cfg.brokerage_pct, cfg.brokerage_cap_inr, value)

    if side == Side.SELL:
        stt = _round_stt(_d(cfg.stt_sell_rate(trade_date)) * value)
    else:
        stt = Decimal("0")  # no STT on futures buy

    stamp_duty = _d(cfg.stamp_duty_buy_pct) * value if side == Side.BUY else Decimal("0")

    exchange_txn = _d(cfg.exchange_txn_pct) * value
    sebi_charges = _d(cfg.sebi_charges_pct) * value
    gst = _d(cfg.gst_rate) * (brokerage + exchange_txn + sebi_charges)

    return CostBreakdown(
        brokerage=brokerage,
        stt=stt,
        exchange_txn=exchange_txn,
        sebi_charges=sebi_charges,
        stamp_duty=stamp_duty,
        gst=gst,
        dp_charge=Decimal("0"),
    )


def compute_cost(
    instrument_type: InstrumentType,
    side: Side,
    product: ProductType,
    value: Decimal,
    trade_date: date,
    cost_config: CostConfig,
) -> CostBreakdown:
    """Compute itemised transaction cost for one fill.

    Args:
        instrument_type: EQUITY or FUTURES (INDEX treated as EQUITY).
        side: BUY or SELL.
        product: CNC (delivery), MIS (intraday equity or futures), NRML (futures carry).
        value: Traded value in INR (price × qty for equity; contract value for futures).
        trade_date: Used to select the correct date-dependent STT schedule for futures.
        cost_config: Loaded from costs.yaml.

    Returns:
        CostBreakdown with itemised costs in INR. All values are positive
        (representing deductions from P&L). DP charge is included on every
        delivery-equity sell fill; the backtest engine (T17) must deduplicate
        per (scrip, trade_date) as described in the module docstring.
    """
    if instrument_type == InstrumentType.FUTURES:
        return _futures_cost(side, value, trade_date, cost_config.index_futures)

    if product == ProductType.CNC:
        return _equity_delivery_cost(side, value, cost_config.equity_delivery)

    # Equity intraday (MIS), e.g. any EQUITY+MIS fill
    return _equity_intraday_cost(side, value, cost_config.equity_intraday)
