"""Tests for strategies/base.py (T09, Section 2.3)."""
from __future__ import annotations

import dataclasses
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from pydantic import BaseModel

from tradingbot.core.clock import SimClock
from tradingbot.core.enums import FiiBias, TrendRegime, VixRegime
from tradingbot.core.models import RegimeState
from tradingbot.strategies.base import Strategy, StrategyContext

IST = ZoneInfo("Asia/Kolkata")


class _NoopStrategy(Strategy):
    """Minimal concrete Strategy that exercises only the default hooks."""

    name = "NOOP"


class _Params(BaseModel):
    period: int = 14


def _ctx(**overrides) -> StrategyContext:
    defaults = dict(
        clock=SimClock(datetime(2025, 1, 6, 9, 30, tzinfo=IST)),
        regime=RegimeState(
            date=datetime(2025, 1, 6, tzinfo=IST),
            vix_regime=VixRegime.NORMAL,
            trend_regime=TrendRegime.RANGING,
            fii_bias=FiiBias.NEUTRAL,
            nifty_close=Decimal("24000"),
            nifty_sma200=Decimal("23500"),
            adx_value=Decimal("18"),
            vix_close=Decimal("14"),
            fii_net_flow_5d=Decimal("0"),
        ),
        positions=(),
        candles={},
        params=_Params(),
    )
    defaults.update(overrides)
    return StrategyContext(**defaults)


def test_default_hooks_return_empty_lists() -> None:
    strat = _NoopStrategy(params=_Params(), instruments=["NIFTY"])
    ctx = _ctx()

    assert strat.on_session_start(ctx) == []
    assert strat.on_eod(ctx) == []
    assert strat.on_fill(ctx, fill=None) == []  # type: ignore[arg-type]
    assert strat.on_candle(ctx, candle=None) == []  # type: ignore[arg-type]


def test_instruments_stored_as_tuple() -> None:
    strat = _NoopStrategy(params=_Params(), instruments=["NIFTY", "BANKNIFTY"])

    assert strat.instruments == ("NIFTY", "BANKNIFTY")
    assert isinstance(strat.instruments, tuple)


def test_strategy_context_is_frozen() -> None:
    ctx = _ctx()

    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.params = _Params(period=2)  # type: ignore[misc]


def test_strategy_context_carries_candles_and_positions() -> None:
    df = pd.DataFrame({"close": [1.0, 2.0]})
    ctx = _ctx(candles={"NIFTY": df}, positions=())

    assert ctx.candles["NIFTY"] is df
    assert ctx.positions == ()
    assert ctx.params.period == 14
