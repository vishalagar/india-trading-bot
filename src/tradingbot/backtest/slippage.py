"""Slippage model for the backtest broker (Section 4.2, plan T15).

All functions are pure — no I/O, no state. The caller (BacktestBroker)
classifies each instrument into a liquidity bucket and passes bars.

Slippage is *adverse*: BUY fills at a higher price; SELL fills at a lower
price. Applied on both entry and stop fills; NOT on take-profit limit fills
(Section 4.2: "no slippage benefit" for TP).
"""
from __future__ import annotations

from decimal import Decimal
from enum import Enum

from tradingbot.core.enums import InstrumentType, Side
from tradingbot.core.models import Candle, Instrument


class SlippageBucket(str, Enum):
    """Liquidity tier that determines adverse-slippage basis-point add-on."""

    FUTURES = "FUTURES"    # index futures: 2 bps (Section 4.2)
    TOP10 = "TOP10"        # top-10 NIFTY constituents by 20-day median traded value: 5 bps
    STANDARD = "STANDARD"  # remaining NIFTY 100 universe: 10 bps


_BPS: dict[SlippageBucket, Decimal] = {
    SlippageBucket.FUTURES: Decimal("2"),
    SlippageBucket.TOP10: Decimal("5"),
    SlippageBucket.STANDARD: Decimal("10"),
}

_VOLUME_THRESHOLD = Decimal("0.05")  # 5% of fill bar volume (Section 4.2)


class LiquidityRejectError(Exception):
    """Order size exceeds 5% of fill bar volume — LIQUIDITY_REJECT (Section 4.2)."""


def classify_instrument(instrument: Instrument, top10_symbols: frozenset[str]) -> SlippageBucket:
    """Classify instrument into a slippage bucket.

    top10_symbols must be pre-computed by the caller (backtest engine) as the
    top 10 NIFTY constituents by 20-day median daily traded value, refreshed weekly.
    """
    if instrument.instrument_type == InstrumentType.FUTURES:
        return SlippageBucket.FUTURES
    if instrument.symbol in top10_symbols:
        return SlippageBucket.TOP10
    return SlippageBucket.STANDARD


def bps_for_bucket(bucket: SlippageBucket) -> Decimal:
    """Return the adverse-slippage bps for a liquidity bucket."""
    return _BPS[bucket]


def apply_slippage(price: Decimal, side: Side, bucket: SlippageBucket) -> Decimal:
    """Apply adverse slippage: BUY → higher price; SELL → lower price."""
    factor = _BPS[bucket] / Decimal("10000")
    if side == Side.BUY:
        return price * (Decimal("1") + factor)
    return price * (Decimal("1") - factor)


def check_volume(order_qty: int, bar_volume: int) -> None:
    """Raise LiquidityRejectError if order_qty > 5% of bar_volume (Section 4.2).

    Partial fills are not permitted — reject the entire order and log LIQUIDITY_REJECT.
    """
    if bar_volume <= 0:
        raise LiquidityRejectError(
            f"bar volume is {bar_volume} — LIQUIDITY_REJECT (qty={order_qty})"
        )
    if Decimal(str(order_qty)) > Decimal(str(bar_volume)) * _VOLUME_THRESHOLD:
        raise LiquidityRejectError(
            f"order qty {order_qty} exceeds 5% of bar volume {bar_volume} — LIQUIDITY_REJECT"
        )


def fill_at_open(
    bar: Candle,
    order_qty: int,
    side: Side,
    bucket: SlippageBucket,
) -> Decimal:
    """Fill a MARKET order at bar.open + adverse slippage.

    Used for: entry orders and signal-exit orders (Section 4.2 "fill at open of bar T+1").
    Raises LiquidityRejectError if volume constraint breached.
    """
    check_volume(order_qty, bar.volume)
    return apply_slippage(bar.open, side, bucket)


def fill_stop(
    bar: Candle,
    order_qty: int,
    side: Side,
    trigger_price: Decimal,
    bucket: SlippageBucket,
) -> Decimal | None:
    """Attempt to fill a stop-limit order against bar. Returns fill price or None.

    Gap-through: bar opens past trigger → fill at open + slippage.
    Normal: bar range crosses trigger → fill at trigger + slippage.

    For a SELL stop (protecting long): triggers when bar.low ≤ trigger.
    For a BUY stop (protecting short): triggers when bar.high ≥ trigger.

    Raises LiquidityRejectError if volume constraint breached.
    """
    gap = _is_gap_through(bar.open, side, trigger_price)
    crosses = _range_crosses_trigger(bar, side, trigger_price)

    if not gap and not crosses:
        return None

    check_volume(order_qty, bar.volume)
    return apply_slippage(bar.open if gap else trigger_price, side, bucket)


def fill_tp_limit(
    bar: Candle,
    order_qty: int,
    side: Side,
    limit_price: Decimal,
    tick_size: Decimal,
) -> Decimal | None:
    """Attempt to fill a take-profit limit order. Returns limit_price or None.

    Filled only if bar trades through limit_price by ≥ 1 tick (Section 4.2).
    No slippage applied ("no slippage benefit" for TP).

    For SELL TP (closing long): bar.high ≥ limit_price + tick_size.
    For BUY TP (closing short): bar.low ≤ limit_price - tick_size.

    Raises LiquidityRejectError if volume constraint breached.
    """
    if not _bar_through_limit(bar, side, limit_price, tick_size):
        return None
    check_volume(order_qty, bar.volume)
    return limit_price  # no slippage (Section 4.2)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _is_gap_through(open_price: Decimal, side: Side, trigger: Decimal) -> bool:
    """Return True if bar opens past the trigger (gap-through condition)."""
    if side == Side.SELL:
        # SELL stop: triggers when price falls below trigger
        return open_price < trigger
    # BUY stop: triggers when price rises above trigger
    return open_price > trigger


def _range_crosses_trigger(bar: Candle, side: Side, trigger: Decimal) -> bool:
    """Return True if bar's high/low range crosses the trigger (non-gap case)."""
    if side == Side.SELL:
        return bar.low <= trigger
    return bar.high >= trigger


def _bar_through_limit(
    bar: Candle, side: Side, limit_price: Decimal, tick_size: Decimal
) -> bool:
    """Return True if bar trades through limit_price by at least 1 tick."""
    if side == Side.SELL:
        # Closing long — need bar.high to exceed limit by ≥ 1 tick
        return bar.high >= limit_price + tick_size
    # Closing short — need bar.low to fall below limit by ≥ 1 tick
    return bar.low <= limit_price - tick_size
