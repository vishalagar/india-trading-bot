"""Backtest performance metrics (T18).

Computes BacktestMetrics from BacktestResults. Pure: no I/O, no side effects.

Metrics (Section 4.4):
  CAGR — calendar-year annualised return: (final/initial)^(365.25/days) - 1
  Sharpe — annualised: (mean_daily_ret - rf_daily) / std_daily_ret * sqrt(252)
           risk-free = 6.5% per annum (India 10-yr benchmark)
  Max drawdown — peak-to-trough decline on the equity curve
  Win rate — trades with net_pnl > 0 / total trades
  Avg R-multiple — mean of Trade.r_multiple (trades with non-None value only)
  Profit factor — sum(winning net_pnl) / abs(sum(losing net_pnl))
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

_RISK_FREE_ANNUAL = Decimal("0.065")  # 6.5% p.a.
_TRADING_DAYS_PER_YEAR = Decimal("252")
_CALENDAR_DAYS_PER_YEAR = Decimal("365.25")


@dataclass(frozen=True)
class StrategyMetrics:
    strategy_name: str
    trade_count: int
    win_count: int
    win_rate: Optional[Decimal]
    avg_r_multiple: Optional[Decimal]
    net_pnl: Decimal
    profit_factor: Optional[Decimal]


@dataclass(frozen=True)
class BacktestMetrics:
    initial_capital: Decimal
    final_equity: Decimal
    net_pnl: Decimal
    cagr: Optional[Decimal]
    sharpe: Optional[Decimal]
    max_drawdown_pct: Optional[Decimal]
    total_trades: int
    win_count: int
    win_rate: Optional[Decimal]
    avg_r_multiple: Optional[Decimal]
    profit_factor: Optional[Decimal]
    by_strategy: dict[str, StrategyMetrics] = field(default_factory=dict)


def compute_metrics(results, initial_capital: Decimal) -> BacktestMetrics:
    """Compute BacktestMetrics from BacktestResults.

    `results` is a BacktestResults instance (imported lazily to avoid circular
    import; BacktestResults is a plain dataclass so duck-typing is fine).
    """
    from tradingbot.backtest.engine import BacktestResults  # local to avoid circular
    assert isinstance(results, BacktestResults)

    trades = results.trades
    equity_curve = results.equity_curve  # list[tuple[date, Decimal]]

    final_equity = equity_curve[-1][1] if equity_curve else initial_capital
    net_pnl = final_equity - initial_capital

    cagr = _compute_cagr(equity_curve, initial_capital, final_equity)
    sharpe = _compute_sharpe(equity_curve, initial_capital)
    max_dd = _compute_max_drawdown(equity_curve)

    total = len(trades)
    win_count = sum(1 for t in trades if t.net_pnl > 0)
    win_rate = Decimal(str(win_count)) / Decimal(str(total)) if total > 0 else None
    avg_r = _compute_avg_r(trades)
    pf = _compute_profit_factor(trades)

    by_strategy = _compute_per_strategy(trades)

    return BacktestMetrics(
        initial_capital=initial_capital,
        final_equity=final_equity,
        net_pnl=net_pnl,
        cagr=cagr,
        sharpe=sharpe,
        max_drawdown_pct=max_dd,
        total_trades=total,
        win_count=win_count,
        win_rate=win_rate,
        avg_r_multiple=avg_r,
        profit_factor=pf,
        by_strategy=by_strategy,
    )


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _compute_cagr(
    equity_curve: list[tuple[date, Decimal]],
    initial_capital: Decimal,
    final_equity: Decimal,
) -> Optional[Decimal]:
    if len(equity_curve) < 2:
        return None
    start_date, _ = equity_curve[0]
    end_date, _ = equity_curve[-1]
    calendar_days = (end_date - start_date).days
    if calendar_days < 1:
        return None
    if initial_capital <= 0:
        return None
    years = Decimal(str(calendar_days)) / _CALENDAR_DAYS_PER_YEAR
    ratio = final_equity / initial_capital
    if ratio <= 0:
        return None
    exponent = float(Decimal("1") / years)
    cagr = Decimal(str(float(ratio) ** exponent - 1))
    return cagr.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _compute_sharpe(
    equity_curve: list[tuple[date, Decimal]],
    initial_capital: Decimal,
) -> Optional[Decimal]:
    if len(equity_curve) < 2:
        return None
    # Build daily equity series including initial capital on the day before the first entry
    equities = [initial_capital] + [eq for _, eq in equity_curve]
    if len(equities) < 3:
        return None
    daily_returns = [
        (equities[i] - equities[i - 1]) / equities[i - 1]
        for i in range(1, len(equities))
        if equities[i - 1] > 0
    ]
    if len(daily_returns) < 2:
        return None
    n = len(daily_returns)
    mean_ret = sum(daily_returns) / Decimal(str(n))
    rf_daily = _RISK_FREE_ANNUAL / _TRADING_DAYS_PER_YEAR
    excess = mean_ret - rf_daily
    variance = sum((r - mean_ret) ** 2 for r in daily_returns) / Decimal(str(n - 1))
    if variance <= 0:
        return None
    std = Decimal(str(math.sqrt(float(variance))))
    sharpe = excess / std * Decimal(str(math.sqrt(float(_TRADING_DAYS_PER_YEAR))))
    return sharpe.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _compute_max_drawdown(
    equity_curve: list[tuple[date, Decimal]],
) -> Optional[Decimal]:
    if not equity_curve:
        return None
    peak = equity_curve[0][1]
    max_dd = Decimal("0")
    for _, eq in equity_curve:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (peak - eq) / peak
            if dd > max_dd:
                max_dd = dd
    return max_dd.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _compute_avg_r(trades: list) -> Optional[Decimal]:
    r_values = [t.r_multiple for t in trades if t.r_multiple is not None]
    if not r_values:
        return None
    total = sum(r_values, Decimal("0"))
    avg = total / Decimal(str(len(r_values)))
    return avg.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _compute_profit_factor(trades: list) -> Optional[Decimal]:
    gross_profit = sum(t.net_pnl for t in trades if t.net_pnl > 0)
    gross_loss = sum(abs(t.net_pnl) for t in trades if t.net_pnl < 0)
    if gross_loss == 0:
        return None  # infinite PF (no losses) — represented as None
    return (gross_profit / gross_loss).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _compute_per_strategy(trades: list) -> dict[str, StrategyMetrics]:
    by_name: dict[str, list] = {}
    for t in trades:
        by_name.setdefault(t.strategy_name, []).append(t)

    result: dict[str, StrategyMetrics] = {}
    for name, strat_trades in by_name.items():
        total = len(strat_trades)
        wins = sum(1 for t in strat_trades if t.net_pnl > 0)
        win_rate = Decimal(str(wins)) / Decimal(str(total)) if total > 0 else None
        net_pnl = sum((t.net_pnl for t in strat_trades), Decimal("0"))
        avg_r = _compute_avg_r(strat_trades)
        pf = _compute_profit_factor(strat_trades)
        result[name] = StrategyMetrics(
            strategy_name=name,
            trade_count=total,
            win_count=wins,
            win_rate=win_rate,
            avg_r_multiple=avg_r,
            net_pnl=net_pnl,
            profit_factor=pf,
        )
    return result
