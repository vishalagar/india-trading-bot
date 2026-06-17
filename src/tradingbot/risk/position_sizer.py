"""Position sizing — Section 3.2 (T13). Pure: no I/O, clock reads, or env vars.

Converts an ENTRY `Signal` into a quantity, or vetoes the trade outright, given
the account's current equity and `risk.yaml`'s settings. Cash-equity
instruments (S2) and futures instruments (S1, S3) follow different formulas;
the discriminator is `signal.instrument.instrument_type`.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from tradingbot.core.config import RiskSettings
from tradingbot.core.enums import InstrumentType
from tradingbot.core.models import Signal

# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SizingResult:
    """Outcome of `size_position`.

    `approved=False` means the trade is skipped entirely (Section 3.2's "skip
    the trade" edge cases — zero/negative per-unit risk, lot floor to zero,
    capped size too small) — `qty` is 0 and `reason` explains why.
    """

    approved: bool
    qty: int
    reason: str = ""


# ---------------------------------------------------------------------------
# Sizing
# ---------------------------------------------------------------------------


def _floor_div(numerator: Decimal, denominator: Decimal) -> Decimal:
    return (numerator / denominator).to_integral_value(rounding=ROUND_FLOOR)


def _dec(value: float) -> Decimal:
    """Convert a `RiskSettings` float fraction (e.g. 0.01) to `Decimal` via `str`.

    `Decimal(str(value))` avoids binary-float artifacts (e.g.
    `Decimal(0.01) == Decimal("0.01000000000000000020816...")`).
    """
    return Decimal(str(value))


def size_position(signal: Signal, *, equity: Decimal, risk: RiskSettings) -> SizingResult:
    """Size an ENTRY signal per Section 3.2.

    `equity` is the account's current equity (cash + positions MTM, Section
    3 preamble) — supplied by the caller (portfolio, T16, not yet built).
    """
    if signal.stop_price is None:
        return SizingResult(approved=False, qty=0, reason="signal has no stop_price")

    per_unit_risk = abs(signal.ref_price - signal.stop_price)
    if per_unit_risk <= 0:
        return SizingResult(approved=False, qty=0, reason="per_unit_risk <= 0")

    risk_amount = _dec(risk.risk_per_trade_pct) * equity

    if signal.instrument.instrument_type == InstrumentType.FUTURES:
        return _size_futures(signal, per_unit_risk, risk_amount)
    return _size_cash_equity(signal, per_unit_risk, risk_amount, equity, risk)


def _size_futures(signal: Signal, per_unit_risk: Decimal, risk_amount: Decimal) -> SizingResult:
    """S1/S3: `lots = floor(risk_amount / (per_unit_risk * lot_size))`.

    If `lots == 0`, skip the trade — never "round up to 1 lot" (Section 3.2).
    """
    lot_size = Decimal(signal.instrument.lot_size)
    lots = _floor_div(risk_amount, per_unit_risk * lot_size)
    if lots <= 0:
        return SizingResult(approved=False, qty=0, reason="lots == 0 (never round up to 1 lot)")
    return SizingResult(approved=True, qty=int(lots * lot_size))


def _size_cash_equity(
    signal: Signal,
    per_unit_risk: Decimal,
    risk_amount: Decimal,
    equity: Decimal,
    risk: RiskSettings,
) -> SizingResult:
    """S2: `qty = floor(risk_amount / per_unit_risk)`, capped at 10% of equity notional.

    If the capped qty's risk is below `min_risk_fraction` of `risk_amount`,
    the trade is "too small to matter" and is skipped (Section 3.2).
    """
    qty = _floor_div(risk_amount, per_unit_risk)
    if qty <= 0:
        return SizingResult(approved=False, qty=0, reason="qty == 0 from risk_amount / per_unit_risk")

    notional_cap = _dec(risk.single_stock_notional_cap_pct) * equity
    capped_qty = min(qty, _floor_div(notional_cap, signal.ref_price))
    if capped_qty <= 0:
        return SizingResult(approved=False, qty=0, reason="qty == 0 after single-stock notional cap")

    min_risk = _dec(risk.min_risk_fraction) * risk_amount
    if capped_qty * per_unit_risk < min_risk:
        return SizingResult(
            approved=False,
            qty=0,
            reason="capped qty too small (< min_risk_fraction of risk_amount)",
        )

    return SizingResult(approved=True, qty=int(capped_qty))
