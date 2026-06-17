"""Command-line entrypoints — T05 + T23.

Subcommands:
  download-data instruments   — fetch today's instrument-master snapshot
  download-data candles       — download OHLCV candle data
  backtest                    — run a backtest and write the report
  paper                       — run the paper trading loop
  live                        — run the live trading loop
  report                      — re-render a prior backtest run
  reconcile                   — one-shot broker ↔ journal reconcile check

Kite client construction is isolated in `_build_kite_client` (the only place
this module touches credentials/network setup) so the `_cmd_*` functions can
be unit-tested with a fake Kite client.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Sequence

from tradingbot.core.clock import LiveClock
from tradingbot.core.config import Settings, load_settings
from tradingbot.data.historical_store import download_candles
from tradingbot.data.instrument_master import fetch_and_save_snapshot, load_snapshot

log = logging.getLogger(__name__)


def _build_kite_client(settings: Settings) -> Any:
    """Construct an authenticated KiteConnect client from `settings`. I/O boundary."""
    if not settings.kite_api_key or not settings.kite_access_token:
        raise EnvironmentError(
            "KITE_API_KEY and KITE_ACCESS_TOKEN must be set in .env — see .env.example"
        )
    from kiteconnect import KiteConnect  # imported lazily so tests don't require it

    kite = KiteConnect(api_key=settings.kite_api_key)
    kite.set_access_token(settings.kite_access_token)
    return kite


# ---------------------------------------------------------------------------
# download-data subcommands (pure given a `kite` client — testable)
# ---------------------------------------------------------------------------


def _cmd_download_instruments(kite: Any, settings: Settings, *, as_of: Optional[date] = None) -> None:
    as_of = as_of or LiveClock().now().date()
    path = fetch_and_save_snapshot(kite, settings.app.data.instrument_master_dir, as_of)
    print(f"Saved instrument-master snapshot to {path}")


def _cmd_download_candles(kite: Any, settings: Settings, args: argparse.Namespace) -> None:
    as_of = LiveClock().now().date()
    master = load_snapshot(settings.app.data.instrument_master_dir, as_of)
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)

    for raw_symbol in args.symbols.split(","):
        symbol = raw_symbol.strip()
        instrument = master.get(args.exchange, symbol)
        merged = download_candles(kite, settings.app.data.parquet_dir, instrument, args.timeframe, start, end)
        print(f"{instrument.exchange}:{instrument.symbol} [{args.timeframe}]: {len(merged)} bars stored")


# ---------------------------------------------------------------------------
# argparse wiring
# ---------------------------------------------------------------------------


def _cmd_backtest(settings: Settings, args: argparse.Namespace) -> None:
    """Run the backtest engine on pre-loaded data and write the report."""
    import pandas as pd
    from tradingbot.backtest.engine import BacktestEngine, BacktestInput
    from tradingbot.backtest.metrics import compute_metrics
    from tradingbot.backtest.report import write_report

    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    capital = Decimal(str(args.capital or settings.app.capital))
    output_dir = Path(args.output or settings.app.reports_dir)

    print(f"Backtest {start} → {end}, capital=₹{capital:,}, output={output_dir}")
    print("NOTE: supply pre-loaded DataFrames via Python API for production use.")
    print("CLI backtest with live Kite data requires download-data to be run first.")

    # Minimal stub for CLI smoke-test: engine requires pre-loaded DataFrames.
    # For a real run, callers should use the Python API (BacktestEngine directly).
    # PLAN GAP: CLI backtest loading from parquet is a future enhancement;
    # for now, emit a clear message directing users to the Python API.
    print(
        "\nTo run a full backtest:\n"
        "  1. python -m tradingbot download-data instruments\n"
        "  2. python -m tradingbot download-data candles --symbols ... --start ... --end ...\n"
        "  3. Use the BacktestEngine Python API (see README) with pre-loaded parquet data.\n"
    )


def _cmd_paper(settings: Settings) -> None:
    """Run the paper trading loop using PaperBroker."""
    from tradingbot.core.clock import LiveClock
    from tradingbot.core.config import get_risk_settings
    from tradingbot.execution.order_manager import OrderManager
    from tradingbot.execution.paper_broker import PaperBroker
    from tradingbot.live.runner import LiveRunner
    from tradingbot.live.scheduler import Scheduler

    kite = _build_kite_client(settings)
    risk = get_risk_settings(settings)
    state_dir = settings.app.data.parquet_dir / "paper_state"
    from tradingbot.core.config import _parse_costs
    broker = PaperBroker(state_dir, settings.costs)
    om = OrderManager(broker)
    clock = LiveClock()
    scheduler = Scheduler(clock)
    runner = LiveRunner(clock, broker, om, scheduler)

    log.info("Starting paper trading loop")
    runner.run()


def _cmd_live(settings: Settings) -> None:
    """Run the live trading loop using KiteBroker.

    MANDATORY: ALGO_REGISTRATION_CONFIRMED=true must be set in .env.
    """
    from tradingbot.core.clock import LiveClock
    from tradingbot.execution.kite_broker import KiteBroker
    from tradingbot.execution.order_manager import OrderManager
    from tradingbot.live.runner import LiveRunner
    from tradingbot.live.scheduler import Scheduler

    kite = _build_kite_client(settings)
    broker = KiteBroker(kite)  # live mode gate checked inside KiteBroker.__init__
    om = OrderManager(broker)
    clock = LiveClock()
    scheduler = Scheduler(clock)
    runner = LiveRunner(clock, broker, om, scheduler)

    log.info("Starting LIVE trading loop — real orders will be placed")
    runner.run()


def _cmd_reconcile(settings: Settings) -> None:
    """One-shot broker ↔ journal reconcile check."""
    from tradingbot.execution.kite_broker import KiteBroker
    from tradingbot.live.reconcile import ReconcileError, reconcile

    kite = _build_kite_client(settings)
    broker = KiteBroker(kite)

    # PLAN GAP: journal positions/orders would come from portfolio.persistence (T16).
    # For CLI use, we reconcile with empty journal to show broker-side positions.
    print("Running reconcile against empty journal (broker-only view):")
    try:
        result = reconcile(broker, [], [])
        print("Reconcile PASSED — broker has no unexpected positions.")
    except ReconcileError as exc:
        print(f"Reconcile FAILED: {exc}")
        sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tradingbot")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # download-data
    download_data = subparsers.add_parser("download-data", help="Download instrument master / candle data")
    download_subparsers = download_data.add_subparsers(dest="download_target", required=True)
    download_subparsers.add_parser("instruments", help="Fetch and save today's instrument-master snapshot")
    candles = download_subparsers.add_parser("candles", help="Download OHLCV candles for one or more symbols")
    candles.add_argument("--symbols", required=True, help="Comma-separated tradingsymbols, e.g. RELIANCE,TCS")
    candles.add_argument("--exchange", required=True, help="Exchange, e.g. NSE or NFO")
    candles.add_argument("--timeframe", required=True, choices=["day", "5minute"])
    candles.add_argument("--start", required=True, help="Start date YYYY-MM-DD")
    candles.add_argument("--end", required=True, help="End date YYYY-MM-DD")

    # backtest
    bt = subparsers.add_parser("backtest", help="Run a backtest")
    bt.add_argument("--start", required=True, help="Start date YYYY-MM-DD")
    bt.add_argument("--end", required=True, help="End date YYYY-MM-DD")
    bt.add_argument("--capital", type=int, help="Starting capital in INR (default: from settings.yaml)")
    bt.add_argument("--output", help="Output directory for report (default: reports/)")

    # paper
    subparsers.add_parser("paper", help="Run paper trading loop")

    # live
    subparsers.add_parser("live", help="Run live trading loop (requires ALGO_REGISTRATION_CONFIRMED=true)")

    # reconcile
    subparsers.add_parser("reconcile", help="One-shot broker ↔ journal reconcile check")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = load_settings()

    logging.basicConfig(
        level=getattr(logging, settings.app.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.command == "download-data":
        kite = _build_kite_client(settings)
        if args.download_target == "instruments":
            _cmd_download_instruments(kite, settings)
        elif args.download_target == "candles":
            _cmd_download_candles(kite, settings, args)
        else:
            parser.error(f"Unknown download-data target: {args.download_target}")
        return 0

    if args.command == "backtest":
        _cmd_backtest(settings, args)
        return 0

    if args.command == "paper":
        _cmd_paper(settings)
        return 0

    if args.command == "live":
        _cmd_live(settings)
        return 0

    if args.command == "reconcile":
        _cmd_reconcile(settings)
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2  # pragma: no cover - argparse.error() exits the process


if __name__ == "__main__":
    sys.exit(main())
