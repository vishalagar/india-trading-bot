"""Margin, exposure, and circuit-breaker checks — Section 3.2-3.4 (T13).

Pure: no I/O, clock reads, or env vars. Each check returns a `LimitResult`
(approved/veto + reason) rather than raising — callers (risk_manager.py,
not yet built) compose these with `position_sizer.size_position` to produce
`ApprovedOrder | Veto` (Section 2.5: RiskManager may resize down or veto, never
resize up).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Mapping, Optional

from tradingbot.core.config import RiskSettings
from tradingbot.core.models import Position, Signal

# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LimitResult:
    approved: bool
    reason: str = ""


_APPROVED = LimitResult(approved=True)


def _dec(value: float) -> Decimal:
    """Convert a `RiskSettings` float fraction (e.g. 0.01) to `Decimal` via `str`.

    `Decimal(str(value))` avoids binary-float artifacts (e.g.
    `Decimal(0.01) == Decimal("0.01000000000000000020816...")`).
    """
    return Decimal(str(value))


# ---------------------------------------------------------------------------
# Margin checks (Section 3.2)
# ---------------------------------------------------------------------------


def check_margin(
    *,
    order_margin_required: Decimal,
    free_margin: Decimal,
    projected_margin_used: Decimal,
    total_margin_available: Decimal,
    projected_gross_futures_notional: Decimal,
    equity: Decimal,
    risk: RiskSettings,
) -> LimitResult:
    """Margin gates for a candidate order (Section 3.2, last paragraph).

    All "projected_*" inputs are the post-trade figures *including* this
    order, computed by the caller (portfolio, T16, not yet built) from
    broker-reported margins. Any breach -> veto.
    """
    margin_per_order_limit = _dec(risk.margin_per_order_pct) * free_margin
    if order_margin_required > margin_per_order_limit:
        return LimitResult(
            approved=False,
            reason=(
                f"order margin {order_margin_required} exceeds "
                f"{risk.margin_per_order_pct:.0%} of free margin ({margin_per_order_limit})"
            ),
        )

    utilisation_limit = _dec(risk.margin_utilisation_max_pct) * total_margin_available
    if projected_margin_used > utilisation_limit:
        return LimitResult(
            approved=False,
            reason=(
                f"post-trade margin utilisation {projected_margin_used} exceeds "
                f"{risk.margin_utilisation_max_pct:.0%} of total margin ({utilisation_limit})"
            ),
        )

    notional_limit = _dec(risk.futures_notional_max_multiple) * equity
    if projected_gross_futures_notional > notional_limit:
        return LimitResult(
            approved=False,
            reason=(
                f"projected gross futures notional {projected_gross_futures_notional} exceeds "
                f"{risk.futures_notional_max_multiple}x equity ({notional_limit})"
            ),
        )

    return _APPROVED


# ---------------------------------------------------------------------------
# Concurrency and exposure caps (Section 3.4)
# ---------------------------------------------------------------------------

# PLAN GAP: Section 3.4's S1/S2/S3 sub-caps are keyed by strategy, and
# risk.yaml's comments name the strategy that owns each sub-cap
# (max_positions_s1 -> ORB_15, max_positions_s2 -> RSI2_REVERSION,
# max_positions_s3 -> EMA_TREND). No config file formally records this
# strategy -> bucket mapping (strategies.yaml deliberately hides risk.yaml
# from strategies, and risk.yaml has no strategy-name keys other than these
# comments) — hardcoded here as the single source of truth. Review if a
# fourth strategy is ever added.
_STRATEGY_BUCKET: dict[str, str] = {
    "ORB_15": "S1",
    "RSI2_REVERSION": "S2",
    "EMA_TREND": "S3",
}

_SUB_CAP_ATTR: dict[str, str] = {
    "S1": "max_positions_s1",
    "S2": "max_positions_s2",
    "S3": "max_positions_s3",
}


def _instrument_key(position_or_signal: Position | Signal) -> str:
    """Identity used for the one-position-per-instrument rule.

    Futures contracts roll monthly (different `symbol`/`kite_token` per
    contract month) but represent the same underlying exposure, so the key
    is `underlying` when set, falling back to `symbol` for cash equity.
    """
    instrument = position_or_signal.instrument
    return instrument.underlying or instrument.symbol


def check_exposure_caps(
    signal: Signal,
    *,
    open_positions: tuple[Position, ...],
    risk: RiskSettings,
    sector_map: Optional[Mapping[str, str]] = None,
) -> LimitResult:
    """Concurrency/exposure caps for a candidate ENTRY signal (Section 3.4).

    `sector_map` maps a cash-equity symbol to its NSE sector, for the S2
    sector-concentration cap. Symbols absent from `sector_map` are treated as
    having no sector (never counted toward, or blocked by, the sector cap).

    CONFLICT and the sub-caps are evaluated only against `open_positions` —
    not against other signals from this same evaluation batch. A caller
    (risk_manager.py, not yet built) that approves multiple signals from one
    scan before any of them become open positions must either serialize
    calls and fold each approval into `open_positions` for the next call, or
    pre-filter same-instrument duplicates itself; otherwise two same-bucket
    or same-instrument signals could both pass.

    # PLAN GAP: no sector-classification data source exists yet (T11's
    # universe builder does not capture sector). `sector_map` defaults to
    # `{}`, which disables the sector cap entirely until that data source is
    # built — review once available.
    """
    sector_map = sector_map or {}

    if len(open_positions) >= risk.max_positions_total:
        return LimitResult(approved=False, reason=f"max_positions_total ({risk.max_positions_total}) reached")

    signal_key = _instrument_key(signal)
    for position in open_positions:
        if _instrument_key(position) == signal_key:
            return LimitResult(
                approved=False,
                reason=f"CONFLICT: position already open in {signal_key} ({position.strategy_name})",
            )

    bucket = _STRATEGY_BUCKET.get(signal.strategy_name)
    if bucket is None:
        # Sole exception to this module's "return LimitResult, never raise"
        # contract: an unregistered strategy_name is a config/registration
        # bug (strategies.yaml + _STRATEGY_BUCKET out of sync), not a
        # runtime veto condition — fail fast rather than silently passing.
        raise ValueError(f"Unknown strategy '{signal.strategy_name}' — not in _STRATEGY_BUCKET")

    bucket_positions = [p for p in open_positions if _STRATEGY_BUCKET.get(p.strategy_name) == bucket]
    sub_cap = getattr(risk, _SUB_CAP_ATTR[bucket])
    if len(bucket_positions) >= sub_cap:
        return LimitResult(approved=False, reason=f"max_positions_{bucket.lower()} ({sub_cap}) reached")

    if bucket == "S2":
        sector = sector_map.get(signal.instrument.symbol)
        if sector is not None:
            same_sector = [p for p in bucket_positions if sector_map.get(p.instrument.symbol) == sector]
            if len(same_sector) >= risk.max_sector_positions_s2:
                return LimitResult(
                    approved=False,
                    reason=f"max_sector_positions_s2 ({risk.max_sector_positions_s2}) reached for sector '{sector}'",
                )

    return _APPROVED


# ---------------------------------------------------------------------------
# Circuit-breaker state machine (Section 3.3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CircuitBreakerState:
    """Latching daily/weekly/monthly circuit-breaker flags.

    Persisted/restored by the caller (portfolio/persistence, T16, not yet
    built) so halts survive process restarts. Breakers latch independently
    and never auto-reset intraday (Section 3.3).
    """

    daily_halted: bool = False
    weekly_halted: bool = False
    monthly_halted: bool = False


def evaluate_circuit_breakers(
    state: CircuitBreakerState,
    *,
    day_pnl_pct: Decimal,
    week_pnl_pct: Decimal,
    month_pnl_pct: Decimal,
    risk: RiskSettings,
) -> CircuitBreakerState:
    """Check P&L percentages against thresholds and latch any new breaches.

    P&L percentages are signed fractions of start-of-period equity (e.g.
    -0.04 for -4%), broker-reported realized+unrealized (Section 3.3). An
    already-tripped breaker stays tripped regardless of the current
    percentages (latching — no auto-reset intraday).
    """
    return replace(
        state,
        daily_halted=state.daily_halted or day_pnl_pct <= _dec(risk.circuit_breaker_daily_pct),
        weekly_halted=state.weekly_halted or week_pnl_pct <= _dec(risk.circuit_breaker_weekly_pct),
        monthly_halted=state.monthly_halted or month_pnl_pct <= _dec(risk.circuit_breaker_monthly_pct),
    )


def is_trading_halted(state: CircuitBreakerState) -> bool:
    return state.daily_halted or state.weekly_halted or state.monthly_halted


def reset_daily_halt(state: CircuitBreakerState) -> CircuitBreakerState:
    """Clear the daily halt at the start of a new session (Section 3.3: "halt until next session")."""
    return replace(state, daily_halted=False)


def reset_weekly_halt(state: CircuitBreakerState) -> CircuitBreakerState:
    """Clear the weekly halt at the start of a new week (Section 3.3: "halt until next Monday")."""
    return replace(state, weekly_halted=False)


def reset_monthly_halt(state: CircuitBreakerState) -> CircuitBreakerState:
    """Clear the monthly halt.

    # PLAN GAP: Section 3.3 requires this to happen only after a human
    # manually deletes a `HALT_MONTH` flag file. That file-existence check is
    # an I/O boundary belonging to risk/risk_manager.py (not yet built),
    # which should call this only after confirming the flag file is gone.
    # This function performs no I/O and trusts the caller.
    """
    return replace(state, monthly_halted=False)
