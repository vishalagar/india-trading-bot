"""Backtest report writer (T18).

Writes three files to a caller-supplied output directory:
  trades.csv         — one row per Trade
  equity_curve.csv   — one row per (date, equity) point
  metrics.json       — BacktestMetrics as a flat JSON object

Pure I/O adapter: all computation lives in metrics.py.
"""
from __future__ import annotations

import csv
import json
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any


def write_report(results: Any, metrics: Any, output_dir: Path) -> None:
    """Write trades.csv, equity_curve.csv, and metrics.json to output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_trades_csv(results.trades, output_dir / "trades.csv")
    _write_equity_csv(results.equity_curve, output_dir / "equity_curve.csv")
    _write_metrics_json(metrics, output_dir / "metrics.json")


def _write_trades_csv(trades: list, path: Path) -> None:
    fieldnames = [
        "trade_id", "strategy_name", "symbol", "side", "product",
        "qty", "entry_price", "exit_price", "entry_ts", "exit_ts",
        "exit_reason", "gross_pnl", "total_cost", "net_pnl",
        "initial_stop_price", "r_multiple", "holding_bars",
    ]
    with path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for t in trades:
            writer.writerow({
                "trade_id": t.trade_id,
                "strategy_name": t.strategy_name,
                "symbol": t.instrument.symbol,
                "side": t.side.value,
                "product": t.product.value,
                "qty": t.qty,
                "entry_price": str(t.entry_price),
                "exit_price": str(t.exit_price),
                "entry_ts": t.entry_ts.isoformat(),
                "exit_ts": t.exit_ts.isoformat(),
                "exit_reason": t.exit_reason.value,
                "gross_pnl": str(t.gross_pnl),
                "total_cost": str(t.total_cost),
                "net_pnl": str(t.net_pnl),
                "initial_stop_price": str(t.initial_stop_price),
                "r_multiple": str(t.r_multiple) if t.r_multiple is not None else "",
                "holding_bars": str(t.holding_bars) if t.holding_bars is not None else "",
            })


def _write_equity_csv(equity_curve: list, path: Path) -> None:
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["date", "equity"])
        for d, eq in equity_curve:
            writer.writerow([d.isoformat(), str(eq)])


def _write_metrics_json(metrics: Any, path: Path) -> None:
    def _to_json(obj: Any) -> Any:
        if isinstance(obj, Decimal):
            return float(obj)
        if isinstance(obj, dict):
            return {k: _to_json(v) for k, v in obj.items()}
        return obj

    data: dict[str, Any] = {
        "initial_capital": _to_json(metrics.initial_capital),
        "final_equity": _to_json(metrics.final_equity),
        "net_pnl": _to_json(metrics.net_pnl),
        "cagr": _to_json(metrics.cagr),
        "sharpe": _to_json(metrics.sharpe),
        "max_drawdown_pct": _to_json(metrics.max_drawdown_pct),
        "total_trades": metrics.total_trades,
        "win_count": metrics.win_count,
        "win_rate": _to_json(metrics.win_rate),
        "avg_r_multiple": _to_json(metrics.avg_r_multiple),
        "profit_factor": _to_json(metrics.profit_factor),
        "by_strategy": {
            name: {
                "trade_count": sm.trade_count,
                "win_count": sm.win_count,
                "win_rate": _to_json(sm.win_rate),
                "avg_r_multiple": _to_json(sm.avg_r_multiple),
                "net_pnl": _to_json(sm.net_pnl),
                "profit_factor": _to_json(sm.profit_factor),
            }
            for name, sm in metrics.by_strategy.items()
        },
    }
    path.write_text(json.dumps(data, indent=2))
