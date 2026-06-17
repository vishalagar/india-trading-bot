"""RiskManager — Signal → approved Order or Veto (plan T20 dependency, Section 2.5).

Composes position_sizer and limits checks with caller-supplied portfolio state to
produce Risk-approved Orders. Generates the `risk_approval_token` UUID that
OrderManager requires on every Order before it will call the Broker.

Watchdog responsibilities (circuit-breaker trips, 15:12 squareoff, kill-switch)
are handled by the live runner (T21) which calls `risk_manager.evaluate_circuit_state`
and `order_manager.flatten_all`.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Mapping, Optional

from tradingbot.core.config import RiskSettings
from tradingbot.core.enums import (
    ExitReason,
    OrderStatus,
    OrderType,
    ProductType,
    Side,
    SignalKind,
)
from tradingbot.core.models import Instrument, Order, Position, Signal
from tradingbot.risk.limits import (
    CircuitBreakerState,
    LimitResult,
    check_exposure_caps,
    check_margin,
    evaluate_circuit_breakers,
)
from tradingbot.risk.position_sizer import size_position

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Veto
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Veto:
    """Signal rejected by RiskManager with a reason."""

    signal: Signal
    reason: str


# ---------------------------------------------------------------------------
# Product-type mapping
# ---------------------------------------------------------------------------

_STRATEGY_PRODUCT: dict[str, ProductType] = {
    "ORB_15": ProductType.MIS,          # S1: intraday
    "RSI2_REVERSION": ProductType.CNC,  # S2: delivery
    "EMA_TREND": ProductType.NRML,      # S3: carry-forward F&O
}


def _product_for(strategy_name: str) -> ProductType:
    """Return the correct product type for a strategy (Section 2.4)."""
    if strategy_name not in _STRATEGY_PRODUCT:
        raise ValueError(
            f"Unknown strategy '{strategy_name}' — add to _STRATEGY_PRODUCT map"
        )
    return _STRATEGY_PRODUCT[strategy_name]


# ---------------------------------------------------------------------------
# RiskManager
# ---------------------------------------------------------------------------


class RiskManager:
    """Validates Signals against risk rules and produces approved Orders.

    `validate` is the only public API for normal signal processing.
    `evaluate_circuit_state` and `circuit_state` are used by the live runner
    to check and update the circuit-breaker state machine.
    """

    def __init__(
        self,
        risk: RiskSettings,
        *,
        algo_id: Optional[str] = None,
    ) -> None:
        self._risk = risk
        self._algo_id = algo_id

    def validate(
        self,
        signal: Signal,
        *,
        equity: Decimal,
        open_positions: list[Position],
        free_margin: Decimal = Decimal("0"),
        projected_margin_used: Decimal = Decimal("0"),
        total_margin_available: Decimal = Decimal("0"),
        gross_futures_notional: Decimal = Decimal("0"),
        sector_map: Optional[Mapping[str, str]] = None,
    ) -> Order | Veto:
        """Validate a Signal and return a Risk-approved Order or a Veto.

        For ENTRY signals: runs position sizer, exposure caps, and margin checks.
        For EXIT/MODIFY signals: passes through with approval (no sizing needed).

        Section 2.5: RiskManager.validate() may resize downward or veto — never
        resizes upward.
        """
        if signal.kind == SignalKind.ENTRY:
            return self._validate_entry(
                signal,
                equity=equity,
                open_positions=open_positions,
                free_margin=free_margin,
                projected_margin_used=projected_margin_used,
                total_margin_available=total_margin_available,
                gross_futures_notional=gross_futures_notional,
                sector_map=sector_map,
            )
        # EXIT and MODIFY pass through — no sizing required
        return self._approve(signal, qty=1)

    def _validate_entry(
        self,
        signal: Signal,
        *,
        equity: Decimal,
        open_positions: list[Position],
        free_margin: Decimal,
        projected_margin_used: Decimal,
        total_margin_available: Decimal,
        gross_futures_notional: Decimal,
        sector_map: Optional[Mapping[str, str]],
    ) -> Order | Veto:
        sizing = size_position(signal, equity=equity, risk=self._risk)
        if not sizing.approved:
            log.info("VETO sizing %s %s: %s", signal.strategy_name, signal.instrument.symbol, sizing.reason)
            return Veto(signal=signal, reason=f"sizing: {sizing.reason}")

        exposure = check_exposure_caps(
            signal,
            open_positions=open_positions,
            risk=self._risk,
            sector_map=sector_map or {},
        )
        if not exposure.approved:
            log.info("VETO exposure %s %s: %s", signal.strategy_name, signal.instrument.symbol, exposure.reason)
            return Veto(signal=signal, reason=f"exposure: {exposure.reason}")

        margin = check_margin(
            order_margin_required=free_margin * Decimal("0.25"),
            free_margin=free_margin,
            projected_margin_used=projected_margin_used,
            total_margin_available=total_margin_available,
            gross_futures_notional=gross_futures_notional,
            risk=self._risk,
        )
        if not margin.approved:
            log.info("VETO margin %s %s: %s", signal.strategy_name, signal.instrument.symbol, margin.reason)
            return Veto(signal=signal, reason=f"margin: {margin.reason}")

        return self._approve(signal, qty=sizing.qty)

    def _approve(self, signal: Signal, qty: int) -> Order:
        """Construct an approved Order with a freshly minted risk_approval_token."""
        token = str(uuid.uuid4())
        return Order(
            order_id=str(uuid.uuid4()),
            strategy_name=signal.strategy_name,
            instrument=signal.instrument,
            side=signal.side,
            order_type=OrderType.MARKET,  # OrderManager/strategies refine this
            product=_product_for(signal.strategy_name),
            qty=qty,
            price=None,
            trigger_price=signal.stop_price if signal.kind == SignalKind.ENTRY else None,
            status=OrderStatus.PENDING,
            risk_approval_token=token,
            algo_id=self._algo_id,
            ts_created=signal.ts,
        )

    # ------------------------------------------------------------------
    # Circuit-breaker evaluation (used by live runner / watchdog)
    # ------------------------------------------------------------------

    def check_circuit_breakers(
        self,
        state: CircuitBreakerState,
        *,
        day_pnl_pct: float,
        week_pnl_pct: float,
        month_pnl_pct: float,
    ) -> CircuitBreakerState:
        """Evaluate circuit breakers and return the (possibly tripped) new state.

        Delegates to `risk.limits.evaluate_circuit_breakers` — pure, testable.
        The live runner calls this every 60 s during market hours (Section 3.3).
        """
        return evaluate_circuit_breakers(
            state,
            day_pnl_pct=day_pnl_pct,
            week_pnl_pct=week_pnl_pct,
            month_pnl_pct=month_pnl_pct,
            risk=self._risk,
        )
