"""Backtest engine — T17 (Section 4 / task T17).

Bar-by-bar replay across a date range; strategies, risk, and fills are all
wired together here. Pure in the sense of Section 2.2: the engine consumes
pre-loaded DataFrames; all I/O (parquet, Kite, NSE) is the caller's
responsibility (cli.py / tests).

Event ordering per 5-min bar (Section 4, T17 spec):
    data → regime → strategy → risk → fills

Specifically, for each bar B:
    1. broker.process_bar(B) — fills pending MARKET + resting SL/TP from
       previous signals against B's open/range.
    2. Handle fills → portfolio.open_position / close_position.
       After entry fill: place SL + TP resting orders immediately.
    3. Update MTM at bar close.
    4. Evaluate circuit breakers.
    5. Squareoff check: if bar.ts + 5min >= 15:12 IST and S1 positions open,
       cancel SL/TP and place MARKET exit orders (fills next bar open).
    6. Call on_candle for all strategies subscribed to bar.symbol.
    7. Process new signals: size → exposure check → place MARKET (pending for
       next bar) or handle EXIT/MODIFY inline.

Multi-timeframe sync:
    - S1 (ORB_15, 5-min): on_candle called per bar.
    - S2/S3 (RSI2/EMA, daily): on_eod called after the last bar of each day.
      Their pending MARKET orders fill at the next session's first bar.

Lookahead sanity (Section 4.4): the engine verifies fill.ts > order.ts_created
for every fill before returning results.

DP charge deduplication (T14 plan gap): delivery sell fills from the cost model
carry a DP charge per fill; the engine deduplicates by (symbol, trade_date)
so only the first sell per scrip per day is charged ₹15.93.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd

from tradingbot.core.calendar import (
    is_trading_day,
    session_open,
    trading_days_between,
)
from tradingbot.core.clock import SimClock
from tradingbot.core.config import EventsConfig, RiskSettings, Settings
from tradingbot.core.enums import (
    ExitReason,
    OrderType,
    ProductType,
    Side,
    SignalKind,
    TrendRegime,
)
from tradingbot.core.models import (
    CostBreakdown,
    Fill,
    Instrument,
    Order,
    Position,
    RegimeState,
    Signal,
    Trade,
)
from tradingbot.execution.backtest_broker import BacktestBroker
from tradingbot.portfolio.portfolio import Portfolio
from tradingbot.regime.regime_engine import compute as compute_regime
from tradingbot.risk.limits import (
    CircuitBreakerState,
    check_exposure_caps,
    evaluate_circuit_breakers,
    is_trading_halted,
    reset_daily_halt,
    reset_weekly_halt,
)
from tradingbot.risk.position_sizer import size_position
from tradingbot.strategies.base import Strategy, StrategyContext
from tradingbot.strategies.registry import build_strategies

IST = ZoneInfo("Asia/Kolkata")
log = logging.getLogger(__name__)

# S1 hard square-off time: 15:12 IST — any bar whose CLOSE time >= this triggers squareoff
_SQUAREOFF_H = 15
_SQUAREOFF_M = 12

# Strategy name → ProductType mapping (Section 2.4 / enums)
_PRODUCT: dict[str, ProductType] = {
    "ORB_15": ProductType.MIS,
    "RSI2_REVERSION": ProductType.CNC,
    "EMA_TREND": ProductType.NRML,
}

# Strategies whose positions must be closed intraday at 15:12 (S1 only)
_INTRADAY_STRATEGIES: frozenset[str] = frozenset({"ORB_15"})


# ---------------------------------------------------------------------------
# Input / Output types
# ---------------------------------------------------------------------------


@dataclass
class BacktestInput:
    """All data the engine needs; no I/O inside the engine itself.

    candles_5min: 5-min OHLCV DataFrames keyed by instrument symbol
        (format: float64 OHLC + int64 volume, IST DatetimeIndex named "ts").
        Must cover the full backtest range with enough history for warm-up.
        Required for S1 (ORB_15) and for the BacktestBroker's process_bar.

    candles_daily: daily OHLCV DataFrames keyed by symbol.
        Must include NIFTY (for regime), VIX (supplied separately), and all
        S2/S3 instruments.

    vix_daily: pandas Series with daily VIX close values, indexed by date.
        Missing dates are filled forward by the engine.

    fii_flows_daily: pandas Series with daily FII net cash-equity flow
        (₹ crore), indexed by date. None-equivalent missing dates degrade to
        FiiBias.NEUTRAL (via regime_engine).

    instrument_map: current-month futures + equity Instruments keyed by symbol.
        Populated by the caller from the daily instrument master.

    next_month_instrument_map: next-month future Instruments keyed by symbol.
        Required for S3 rollover signals.

    nifty100_candidates: full set of NIFTY 100 symbols from which the weekly
        S2 universe is built. The engine recomputes the live set on each Monday
        using only the liquidity filter (no I/O ban-list or earnings data in
        backtest — those are caller responsibilities; pass pre-filtered set).

    settings: full parsed Settings object (strategies, risk, costs, events).

    start_date / end_date: inclusive date range for the backtest.

    initial_capital: starting equity in INR.

    no_cost: if True, all transaction costs are set to zero (debug toggle).

    no_slippage: if True, fills happen at bar.open / trigger_price (no adverse
        slippage added). Implies no liquidity rejection.

    top10_symbols: NIFTY top-10 by traded value — used by slippage classifier.
    """

    candles_5min: dict[str, pd.DataFrame]
    candles_daily: dict[str, pd.DataFrame]
    vix_daily: pd.Series
    fii_flows_daily: pd.Series
    instrument_map: dict[str, Instrument]
    next_month_instrument_map: dict[str, Instrument]
    nifty100_candidates: frozenset[str]
    settings: Settings
    start_date: date
    end_date: date
    initial_capital: Decimal
    no_cost: bool = False
    no_slippage: bool = False
    top10_symbols: frozenset[str] = field(default_factory=frozenset)


@dataclass
class VetoedSignal:
    signal: Signal
    reason: str
    ts: datetime


@dataclass
class BacktestResults:
    """Output of BacktestEngine.run()."""

    trades: list[Trade]
    equity_curve: list[tuple[date, Decimal]]   # (date, equity) one entry per trading day
    fills: list[Fill]
    vetoed_signals: list[VetoedSignal]
    circuit_events: list[tuple[datetime, str]]  # (ts, description)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class BacktestEngine:
    """Bar-by-bar backtest engine wiring all modules together (T17)."""

    def __init__(self, inp: BacktestInput) -> None:
        self._inp = inp
        self._settings = inp.settings
        self._risk: RiskSettings = inp.settings.risk
        self._events: EventsConfig = inp.settings.events

        self._broker = BacktestBroker(
            inp.settings.costs,
            top10_symbols=inp.top10_symbols,
            zero_slippage=inp.no_slippage,
            zero_cost=inp.no_cost,
        )
        self._portfolio = Portfolio(inp.initial_capital)
        self._strategies: dict[str, Strategy] = build_strategies(inp.settings.strategies)

        # Mutable engine state
        self._prev_trend_regime: TrendRegime = TrendRegime.RANGING
        self._regime: Optional[RegimeState] = None
        self._circuit_state = CircuitBreakerState()
        self._week_start_equity: Decimal = inp.initial_capital
        self._month_start_equity: Decimal = inp.initial_capital

        # Order tracking: symbol → SL/TP order_id (to cancel on exit)
        self._sl_order_ids: dict[str, str] = {}
        self._tp_order_ids: dict[str, str] = {}
        # order_id → signal.ts for lookahead check
        self._order_signal_ts: dict[str, datetime] = {}
        # order_id → (stop_price, target_price) for entry orders
        self._entry_meta: dict[str, tuple[Decimal, Optional[Decimal]]] = {}

        # Results accumulation
        self._all_fills: list[Fill] = []
        self._all_vetoed: list[VetoedSignal] = []
        self._equity_curve: list[tuple[date, Decimal]] = []
        self._circuit_events: list[tuple[datetime, str]] = []

        # DP charge dedup: set of (symbol, trade_date) already charged today
        self._dp_charged: set[tuple[str, date]] = set()

        # Order IDs created by _squareoff_intraday — need EOD_SQUAREOFF exit reason
        self._squareoff_order_ids: set[str] = set()

        # S2 universe (rebuilt each Monday)
        self._current_universe: frozenset[str] = frozenset()
        self._universe_built_for_week: Optional[date] = None

        # Pending EOD signals (from daily strategies): carry to next session
        self._pending_eod_signals: list[tuple[Signal, int]] = []  # (signal, qty)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(self) -> BacktestResults:
        """Execute the full backtest and return results."""
        trading_days = trading_days_between(self._inp.start_date, self._inp.end_date)
        if not trading_days:
            return BacktestResults([], [], [], [], [])

        for i, day in enumerate(trading_days):
            self._process_trading_day(day, i)

        # Lookahead sanity check (Section 4.4)
        self._verify_no_lookahead()

        return BacktestResults(
            trades=self._portfolio.trades,
            equity_curve=self._equity_curve,
            fills=self._all_fills,
            vetoed_signals=self._all_vetoed,
            circuit_events=self._circuit_events,
        )

    # ------------------------------------------------------------------
    # Per-day processing
    # ------------------------------------------------------------------

    def _process_trading_day(self, day: date, day_index: int) -> None:
        # Reset daily circuit breaker at start of each new session
        self._circuit_state = reset_daily_halt(self._circuit_state)
        # Reset weekly on Monday
        if day.weekday() == 0:
            self._circuit_state = reset_weekly_halt(self._circuit_state)
            self._week_start_equity = self._portfolio.equity
        # Reset monthly on first trading day of month
        if day_index == 0 or day.month != _prev_month(day):
            self._month_start_equity = self._portfolio.equity

        self._portfolio.record_start_of_day()
        self._dp_charged.clear()

        # Regime for this session is yesterday's EOD regime
        self._regime = self._compute_regime(day)

        # Rebuild S2 universe on Mondays (or first session)
        if day.weekday() == 0 or self._universe_built_for_week is None:
            self._current_universe = self._build_universe(day)
            self._universe_built_for_week = day

        # Get today's 5-min bars for all instruments
        bars_by_symbol = self._get_todays_5min_bars(day)
        if not bars_by_symbol:
            log.warning("No 5-min bars found for %s — skipping session", day)
            return

        # Build a unified sorted timeline from all bar open timestamps
        all_bar_times = sorted(
            {ts for bars in bars_by_symbol.values() for ts in bars.index}
        )
        if not all_bar_times:
            return

        # Call on_session_start for all strategies (resets per-session state)
        self._on_session_start(day, all_bar_times[0])

        # Process bars in chronological order
        squaredoff = False
        for bar_ts in all_bar_times:
            for symbol, df in bars_by_symbol.items():
                if bar_ts not in df.index:
                    continue
                row = df.loc[bar_ts]
                bar = _row_to_candle(symbol, bar_ts, row, self._inp.instrument_map)
                self._process_bar(bar, squaredoff)

            # Check squareoff after bars close at bar_ts + 5min
            bar_close = bar_ts + timedelta(minutes=5)
            if (
                not squaredoff
                and bar_close.hour * 60 + bar_close.minute >= _SQUAREOFF_H * 60 + _SQUAREOFF_M
            ):
                self._squareoff_intraday(bar_ts)
                squaredoff = True

        # End-of-day processing: call on_eod for all strategies
        eod_ts = datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST)
        self._on_eod(day, eod_ts)

        # Snapshot equity
        self._equity_curve.append((day, self._portfolio.equity))

    def _on_session_start(self, day: date, first_bar_ts: datetime) -> None:
        clock = SimClock(first_bar_ts)
        for name, strategy in self._strategies.items():
            ctx = self._build_ctx(strategy, clock, daily=False, as_of=day)
            try:
                signals = strategy.on_session_start(ctx)
            except Exception:
                log.exception("on_session_start error in %s on %s", name, day)
                signals = []
            if signals:
                self._process_signals(signals, first_bar_ts)

        # Fill any pending EOD signals from previous session's on_eod
        for sig, qty in self._pending_eod_signals:
            self._place_entry_or_exit_order(sig, qty, first_bar_ts)
        self._pending_eod_signals.clear()

    def _on_eod(self, day: date, eod_ts: datetime) -> None:
        clock = SimClock(eod_ts)
        for name, strategy in self._strategies.items():
            ctx = self._build_ctx(strategy, clock, daily=True, as_of=day)
            try:
                signals = strategy.on_eod(ctx)
            except Exception:
                log.exception("on_eod error in %s on %s", name, day)
                signals = []
            for sig in signals:
                self._queue_eod_signal(sig, eod_ts)

    def _queue_eod_signal(self, signal: Signal, eod_ts: datetime) -> None:
        """Size and queue an EOD signal; it will be placed next session open."""
        if signal.kind == SignalKind.ENTRY:
            result = size_position(signal, equity=self._portfolio.equity, risk=self._risk)
            if not result.approved:
                self._veto(signal, eod_ts, f"sizing: {result.reason}")
                return
            # Exposure check now (positions won't change overnight in backtest)
            all_positions = tuple(self._portfolio.positions.values())
            cap = check_exposure_caps(signal, open_positions=all_positions, risk=self._risk)
            if not cap.approved:
                self._veto(signal, eod_ts, f"exposure: {cap.reason}")
                return
            self._pending_eod_signals.append((signal, result.qty))
        elif signal.kind == SignalKind.EXIT:
            self._pending_eod_signals.append((signal, 0))  # qty=0 means "use position qty"
        # MODIFY at EOD: update stop immediately (S3 trailing stop on daily close)
        elif signal.kind == SignalKind.MODIFY:
            self._handle_modify(signal)

    # ------------------------------------------------------------------
    # Per-bar processing
    # ------------------------------------------------------------------

    def _process_bar(self, bar, squaredoff: bool) -> None:
        fill_ts = bar.ts + timedelta(seconds=1)

        # 1. Process resting + pending orders → fills
        fills = self._broker.process_bar(bar, fill_ts)
        for fill in fills:
            self._handle_fill(fill)
            self._all_fills.append(fill)

        # 2. Update MTM at bar close
        self._portfolio.update_mtm(bar.symbol, bar.close)

        # 3. Check circuit breakers
        self._check_circuit_breakers(bar.ts)

        # 4. on_candle for all strategies (S1 only really uses this)
        if not is_trading_halted(self._circuit_state):
            clock = SimClock(bar.ts)
            for name, strategy in self._strategies.items():
                if bar.symbol not in strategy.instruments:
                    continue
                ctx = self._build_ctx(strategy, clock, daily=False, as_of=bar.ts.date())
                try:
                    signals = strategy.on_candle(ctx, bar)
                except Exception:
                    log.exception("on_candle error in %s bar %s", name, bar.ts)
                    signals = []
                if signals:
                    self._process_signals(signals, bar.ts)

    def _process_signals(self, signals: list[Signal], bar_ts: datetime) -> None:
        for sig in signals:
            if sig.kind == SignalKind.ENTRY:
                self._handle_entry_signal(sig, bar_ts)
            elif sig.kind == SignalKind.EXIT:
                self._handle_exit_signal(sig, bar_ts)
            elif sig.kind == SignalKind.MODIFY:
                self._handle_modify(sig)

    def _handle_entry_signal(self, signal: Signal, bar_ts: datetime) -> None:
        if is_trading_halted(self._circuit_state):
            self._veto(signal, bar_ts, "circuit breaker halted")
            return

        result = size_position(signal, equity=self._portfolio.equity, risk=self._risk)
        if not result.approved:
            self._veto(signal, bar_ts, f"sizing: {result.reason}")
            return

        all_positions = tuple(self._portfolio.positions.values())
        cap = check_exposure_caps(signal, open_positions=all_positions, risk=self._risk)
        if not cap.approved:
            self._veto(signal, bar_ts, f"exposure: {cap.reason}")
            return

        self._place_entry_or_exit_order(signal, result.qty, bar_ts)

    def _handle_exit_signal(self, signal: Signal, bar_ts: datetime) -> None:
        symbol = signal.instrument.symbol
        pos = self._portfolio.position(symbol)
        if pos is None:
            return
        qty = pos.qty
        self._cancel_sl_tp(symbol)
        self._place_entry_or_exit_order(signal, qty, bar_ts)

    def _handle_modify(self, signal: Signal) -> None:
        """Update trailing/breakeven stop on an open position."""
        symbol = signal.instrument.symbol
        pos = self._portfolio.position(symbol)
        if pos is None or signal.stop_price is None:
            return
        self._portfolio.update_stop(symbol, signal.stop_price)
        sl_oid = self._sl_order_ids.get(symbol)
        if sl_oid:
            try:
                self._broker.modify(sl_oid, trigger_price=signal.stop_price)
            except KeyError:
                pass  # SL order already filled/cancelled

    def _place_entry_or_exit_order(self, signal: Signal, qty: int, bar_ts: datetime) -> None:
        """Create and place a MARKET order for signal. qty=0 for exits (uses position qty)."""
        symbol = signal.instrument.symbol
        if signal.kind == SignalKind.EXIT:
            pos = self._portfolio.position(symbol)
            if pos is None:
                return
            qty = pos.qty
            exit_side = Side.SELL if pos.side == Side.BUY else Side.BUY
            product = _PRODUCT.get(signal.strategy_name, ProductType.CNC)
            order = _make_order(signal, exit_side, qty, product, OrderType.MARKET, signal.ts)
        else:
            product = _PRODUCT.get(signal.strategy_name, ProductType.CNC)
            order = _make_order(signal, signal.side, qty, product, OrderType.MARKET, signal.ts)
            # Store stop/target for use when the fill arrives
            self._entry_meta[order.order_id] = (
                signal.stop_price or Decimal("0"),
                signal.target_price,
            )

        self._order_signal_ts[order.order_id] = signal.ts
        self._broker.place(order)
        log.debug("Placed %s order %s %s qty=%d", signal.kind.value, order.side.value, symbol, qty)

    def _squareoff_intraday(self, bar_ts: datetime) -> None:
        """Force-close all S1 positions at next bar open (Section 3.6 / T17)."""
        for symbol, pos in list(self._portfolio.positions.items()):
            if pos.strategy_name not in _INTRADAY_STRATEGIES:
                continue
            self._cancel_sl_tp(symbol)
            instrument = pos.instrument
            exit_side = Side.SELL if pos.side == Side.BUY else Side.BUY
            ts_created = bar_ts + timedelta(minutes=5, seconds=5)
            order = Order(
                order_id=str(uuid.uuid4()),
                strategy_name=pos.strategy_name,
                instrument=instrument,
                side=exit_side,
                order_type=OrderType.MARKET,
                product=pos.product,
                qty=pos.qty,
                risk_approval_token=str(uuid.uuid4()),
                ts_created=ts_created,
            )
            self._order_signal_ts[order.order_id] = ts_created
            self._squareoff_order_ids.add(order.order_id)
            self._broker.place(order)
            log.info("SQUAREOFF %s qty=%d ts=%s", symbol, pos.qty, bar_ts)

    # ------------------------------------------------------------------
    # Fill handling
    # ------------------------------------------------------------------

    def _handle_fill(self, fill: Fill) -> None:
        symbol = fill.instrument.symbol

        # DP charge deduplication (T14 plan gap)
        fill = self._dedup_dp_charge(fill)

        # Determine if this is an entry or exit fill
        pos = self._portfolio.position(symbol)

        if pos is None:
            # Opening a new position — retrieve stop/target from entry signal metadata
            stop_price, target_price = self._entry_meta.pop(fill.order_id, (Decimal("0"), None))
            self._portfolio.open_position(
                fill,
                initial_stop_price=stop_price,
                target_price=target_price,
            )
            # Place SL and TP resting orders
            self._place_sl_tp_after_entry(fill)
        else:
            # Closing or partially closing — determine exit reason
            if fill.order_id in self._squareoff_order_ids:
                exit_reason = ExitReason.EOD_SQUAREOFF
            else:
                exit_reason = _exit_reason_from_fill(fill, self._broker)
            trade = self._portfolio.close_position(fill, exit_reason)
            # Cancel any remaining SL/TP
            self._cancel_sl_tp(symbol)
            log.debug(
                "Trade closed: %s %s net_pnl=%s exit=%s",
                symbol, pos.side.value, trade.net_pnl, exit_reason.value,
            )

        # Notify strategies of fill
        clock = SimClock(fill.ts)
        for strategy in self._strategies.values():
            if symbol in strategy.instruments or fill.strategy_name == strategy.name:
                ctx = self._build_ctx(strategy, clock, daily=False, as_of=fill.ts.date())
                try:
                    extra = strategy.on_fill(ctx, fill)
                except Exception:
                    log.exception("on_fill error in %s", strategy.name)
                    extra = []
                if extra:
                    self._process_signals(extra, fill.ts)

    def _place_sl_tp_after_entry(self, entry_fill: Fill) -> None:
        """Place resting SL + TP orders right after an entry fill."""
        symbol = entry_fill.instrument.symbol
        pos = self._portfolio.position(symbol)
        if pos is None:
            return

        # Find the original signal to get stop and target
        stop_price = pos.initial_stop_price  # set from Signal in open_position call
        if stop_price == Decimal("0"):
            log.warning("No stop price found for %s — skipping SL placement", symbol)
            return

        ts_created = entry_fill.ts + timedelta(seconds=1)
        exit_side = Side.SELL if pos.side == Side.BUY else Side.BUY

        # SL order
        sl_order = Order(
            order_id=str(uuid.uuid4()),
            strategy_name=entry_fill.strategy_name,
            instrument=entry_fill.instrument,
            side=exit_side,
            order_type=OrderType.SL,
            product=pos.product,
            qty=pos.qty,
            trigger_price=stop_price,
            price=stop_price,
            risk_approval_token=str(uuid.uuid4()),
            ts_created=ts_created,
        )
        self._order_signal_ts[sl_order.order_id] = ts_created
        self._broker.place(sl_order)
        self._sl_order_ids[symbol] = sl_order.order_id

        # TP order (if target price is set)
        target_price = pos.target_price
        if target_price is not None and target_price > 0:
            tp_order = Order(
                order_id=str(uuid.uuid4()),
                strategy_name=entry_fill.strategy_name,
                instrument=entry_fill.instrument,
                side=exit_side,
                order_type=OrderType.LIMIT,
                product=pos.product,
                qty=pos.qty,
                price=target_price,
                risk_approval_token=str(uuid.uuid4()),
                ts_created=ts_created,
            )
            self._order_signal_ts[tp_order.order_id] = ts_created
            self._broker.place(tp_order)
            self._tp_order_ids[symbol] = tp_order.order_id

    def _cancel_sl_tp(self, symbol: str) -> None:
        for store, oid in [
            (self._sl_order_ids, self._sl_order_ids.get(symbol)),
            (self._tp_order_ids, self._tp_order_ids.get(symbol)),
        ]:
            if oid:
                try:
                    self._broker.cancel(oid)
                except KeyError:
                    pass
        self._sl_order_ids.pop(symbol, None)
        self._tp_order_ids.pop(symbol, None)

    # ------------------------------------------------------------------
    # Signal → position stop wiring
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Context construction
    # ------------------------------------------------------------------

    def _build_ctx(
        self,
        strategy: Strategy,
        clock: SimClock,
        *,
        daily: bool,
        as_of: date,
    ) -> StrategyContext:
        """Build a StrategyContext for one strategy call."""
        positions = tuple(
            p for p in self._portfolio.positions.values()
            if p.strategy_name == strategy.name
        )
        if daily:
            candles = {
                sym: df.loc[df.index.date <= as_of]
                for sym, df in self._inp.candles_daily.items()
            }
        else:
            candles = {
                sym: df.loc[df.index.date <= as_of]
                for sym, df in self._inp.candles_5min.items()
            }

        return StrategyContext(
            clock=clock,
            regime=self._regime or _null_regime(as_of),
            positions=positions,
            candles=candles,
            params=strategy.params,
            instrument_map=self._inp.instrument_map,
            universe=self._current_universe,
            next_month_instrument_map=self._inp.next_month_instrument_map,
            events=self._events,
        )

    # ------------------------------------------------------------------
    # Regime & universe
    # ------------------------------------------------------------------

    def _compute_regime(self, day: date) -> RegimeState:
        nifty_df = self._inp.candles_daily.get("NIFTY")
        if nifty_df is None or nifty_df.empty:
            return _null_regime(day)
        # Use data strictly before today (previous EOD) for regime
        prev_df = nifty_df.loc[nifty_df.index.date < day]
        if prev_df.empty:
            return _null_regime(day)
        # Use yesterday's date as regime reference
        prev_day = prev_df.index[-1].date()

        vix_val = _lookup_series(self._inp.vix_daily, prev_day)
        fii_val = _lookup_fii_5d(self._inp.fii_flows_daily, prev_day)

        try:
            regime = compute_regime(
                as_of=prev_day,
                nifty_daily=prev_df,
                vix_close=float(vix_val) if vix_val is not None else 18.0,
                fii_flow_5d=float(fii_val) if fii_val is not None else None,
                events=self._events,
                expiry_instruments=(),
                prev_trend_regime=self._prev_trend_regime,
            )
        except (ValueError, Exception) as exc:
            log.warning("Regime compute failed for %s: %s", prev_day, exc)
            regime = _null_regime(day)

        self._prev_trend_regime = regime.trend_regime
        return regime

    def _build_universe(self, day: date) -> frozenset[str]:
        """Build S2 universe from pre-supplied candidates (simplified for backtest)."""
        candidates = self._inp.nifty100_candidates
        daily = self._inp.candles_daily
        if not candidates or not daily:
            return frozenset()

        # Simple liquidity filter: close price > ₹50 and non-empty candles for the day
        filtered: set[str] = set()
        for sym in candidates:
            df = daily.get(sym)
            if df is None or df.empty:
                continue
            rows = df.loc[df.index.date <= day]
            if rows.empty:
                continue
            last_close = rows["close"].iloc[-1]
            if last_close >= 50.0:
                filtered.add(sym)
        return frozenset(filtered)

    # ------------------------------------------------------------------
    # Circuit breakers
    # ------------------------------------------------------------------

    def _check_circuit_breakers(self, ts: datetime) -> None:
        eq = self._portfolio.equity
        sod = self._portfolio.start_of_day_equity

        day_pnl = (eq - sod) / sod if sod > 0 else Decimal("0")
        week_pnl = (eq - self._week_start_equity) / self._week_start_equity if self._week_start_equity > 0 else Decimal("0")
        month_pnl = (eq - self._month_start_equity) / self._month_start_equity if self._month_start_equity > 0 else Decimal("0")

        prev_state = self._circuit_state
        self._circuit_state = evaluate_circuit_breakers(
            self._circuit_state,
            day_pnl_pct=day_pnl,
            week_pnl_pct=week_pnl,
            month_pnl_pct=month_pnl,
            risk=self._risk,
        )
        if self._circuit_state != prev_state:
            msg = f"Circuit breaker tripped: daily={self._circuit_state.daily_halted} weekly={self._circuit_state.weekly_halted} monthly={self._circuit_state.monthly_halted}"
            self._circuit_events.append((ts, msg))
            log.warning("CIRCUIT BREAKER at %s: %s", ts, msg)

    # ------------------------------------------------------------------
    # DP charge deduplication
    # ------------------------------------------------------------------

    def _dedup_dp_charge(self, fill: Fill) -> Fill:
        """Remove duplicate DP charges (only first delivery sell per scrip per day)."""
        if fill.cost_breakdown is None:
            return fill
        if fill.cost_breakdown.dp_charge == Decimal("0"):
            return fill
        key = (fill.instrument.symbol, fill.ts.date())
        if key in self._dp_charged:
            new_cost = fill.cost_breakdown.model_copy(update={"dp_charge": Decimal("0")})
            return fill.model_copy(update={"cost_breakdown": new_cost})
        self._dp_charged.add(key)
        return fill

    # ------------------------------------------------------------------
    # Lookahead check
    # ------------------------------------------------------------------

    def _verify_no_lookahead(self) -> None:
        """Refuse to return results if any fill.ts <= its order.ts_created."""
        violations = []
        for fill in self._all_fills:
            signal_ts = self._order_signal_ts.get(fill.order_id)
            if signal_ts is not None and fill.ts <= signal_ts:
                violations.append(
                    f"LOOKAHEAD: fill {fill.fill_id} at {fill.ts} <= signal {signal_ts}"
                )
        if violations:
            raise RuntimeError(
                "Backtest sanity check failed — fills before signals:\n"
                + "\n".join(violations)
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _veto(self, signal: Signal, bar_ts: datetime, reason: str) -> None:
        log.debug("VETO %s %s: %s", signal.strategy_name, signal.instrument.symbol, reason)
        self._all_vetoed.append(VetoedSignal(signal=signal, reason=reason, ts=bar_ts))

    def _get_todays_5min_bars(self, day: date) -> dict[str, pd.DataFrame]:
        result = {}
        for sym, df in self._inp.candles_5min.items():
            day_df = df.loc[df.index.date == day]
            if not day_df.empty:
                result[sym] = day_df
        return result


# ---------------------------------------------------------------------------
# Private helpers (module-level, no class state)
# ---------------------------------------------------------------------------


def _make_order(
    signal: Signal,
    side: Side,
    qty: int,
    product: ProductType,
    order_type: OrderType,
    ts_created: datetime,
) -> Order:
    return Order(
        order_id=str(uuid.uuid4()),
        strategy_name=signal.strategy_name,
        instrument=signal.instrument,
        side=side,
        order_type=order_type,
        product=product,
        qty=qty,
        price=signal.ref_price if order_type in (OrderType.LIMIT, OrderType.SL) else None,
        risk_approval_token=str(uuid.uuid4()),
        ts_created=ts_created,
    )


def _row_to_candle(
    symbol: str,
    ts: datetime,
    row: pd.Series,
    instrument_map: dict[str, Instrument],
) -> "Candle":
    from tradingbot.core.models import Candle
    return Candle(
        symbol=symbol,
        ts=ts,
        open=Decimal(str(row["open"])),
        high=Decimal(str(row["high"])),
        low=Decimal(str(row["low"])),
        close=Decimal(str(row["close"])),
        volume=int(row["volume"]),
    )


def _exit_reason_from_fill(fill: Fill, broker: BacktestBroker) -> ExitReason:
    """Determine ExitReason from the order type that generated the fill."""
    order = broker._closed.get(fill.order_id)
    if order is None:
        return ExitReason.SIGNAL_EXIT
    if order.order_type == OrderType.SL:
        return ExitReason.STOP_LOSS
    if order.order_type == OrderType.LIMIT:
        return ExitReason.TAKE_PROFIT
    return ExitReason.SIGNAL_EXIT


def _lookup_series(series: pd.Series, day: date) -> Optional[float]:
    """Return value at `day` or nearest earlier date in a date-indexed Series."""
    if series is None or series.empty:
        return None
    subset = series[series.index <= pd.Timestamp(day)]
    return float(subset.iloc[-1]) if not subset.empty else None


def _lookup_fii_5d(series: pd.Series, day: date) -> Optional[float]:
    """Return rolling 5-session sum of FII flow up to `day`."""
    if series is None or series.empty:
        return None
    subset = series[series.index <= pd.Timestamp(day)]
    if len(subset) < 5:
        return None
    return float(subset.iloc[-5:].sum())


def _null_regime(day: date) -> RegimeState:
    """Fallback regime when data is unavailable (warm-up period)."""
    from tradingbot.core.enums import FiiBias, TrendRegime, VixRegime
    return RegimeState(
        date=datetime(day.year, day.month, day.day, tzinfo=IST),
        vix_regime=VixRegime.NORMAL,
        trend_regime=TrendRegime.RANGING,
        fii_bias=FiiBias.NEUTRAL,
        nifty_close=Decimal("20000"),
        nifty_sma200=None,
        adx_value=None,
        vix_close=Decimal("18"),
        fii_net_flow_5d=Decimal("0"),
    )


def _prev_month(d: date) -> int:
    """Return the month of the previous calendar month."""
    if d.month == 1:
        return 12
    return d.month - 1
