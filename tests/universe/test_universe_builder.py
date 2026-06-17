"""Tests for universe/universe_builder.py (T11, Section 1.2)."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from tradingbot.core.config import LiquidityFilter, UniverseConfig, UniverseFilters
from tradingbot.universe.universe_builder import build_universe

IST = ZoneInfo("Asia/Kolkata")
AS_OF = date(2024, 6, 17)


def _config() -> UniverseConfig:
    return UniverseConfig(
        liquidity=LiquidityFilter(min_median_daily_value_crore=100, min_price_inr=50.0),
        filters=UniverseFilters(
            circuit_lookback_sessions=5,
            earnings_buffer_sessions=2,
            ex_date_buffer_days=5,
            circuit_ban_days=60,
        ),
        index_membership={"nifty_100_fallback": []},
    )


def _df(close: float, volume: int, *, days: int = 25, end: date = AS_OF) -> pd.DataFrame:
    index = pd.date_range(end=datetime(end.year, end.month, end.day, tzinfo=IST), periods=days, freq="D")
    df = pd.DataFrame(
        {
            "open": [close] * days,
            "high": [close] * days,
            "low": [close] * days,
            "close": [close] * days,
            "volume": [volume] * days,
        },
        index=index,
    )
    df.index.name = "ts"
    return df


# Traded value = 1000 x 1,200,000 = INR 1.2bn = 120cr >= 100cr threshold.
ELIGIBLE_DF = _df(close=1000.0, volume=1_200_000)


def test_eligible_symbol_included() -> None:
    universe = build_universe(AS_OF, ["STOCKA"], {"STOCKA": ELIGIBLE_DF}, _config())
    assert universe == frozenset({"STOCKA"})


def test_ban_list_excludes_symbol() -> None:
    universe = build_universe(
        AS_OF, ["STOCKA"], {"STOCKA": ELIGIBLE_DF}, _config(), ban_list=frozenset({"STOCKA"})
    )
    assert universe == frozenset()


def test_price_below_minimum_excludes_symbol() -> None:
    low_price_df = _df(close=40.0, volume=1_200_000)  # < min_price_inr=50
    universe = build_universe(AS_OF, ["STOCKA"], {"STOCKA": low_price_df}, _config())
    assert universe == frozenset()


def test_low_traded_value_excludes_symbol() -> None:
    # 1000 x 500,000 = INR 0.5bn = 50cr < 100cr threshold.
    illiquid_df = _df(close=1000.0, volume=500_000)
    universe = build_universe(AS_OF, ["STOCKA"], {"STOCKA": illiquid_df}, _config())
    assert universe == frozenset()


def test_insufficient_history_excludes_symbol() -> None:
    short_df = _df(close=1000.0, volume=1_200_000, days=10)
    universe = build_universe(AS_OF, ["STOCKA"], {"STOCKA": short_df}, _config())
    assert universe == frozenset()


def test_earnings_window_excludes_symbol() -> None:
    calendar = pd.DataFrame({"symbol": ["STOCKA"], "earnings_date": [AS_OF]})
    universe = build_universe(
        AS_OF, ["STOCKA"], {"STOCKA": ELIGIBLE_DF}, _config(), earnings_calendar=calendar
    )
    assert universe == frozenset()


def test_earnings_calendar_does_not_exclude_unrelated_symbol() -> None:
    calendar = pd.DataFrame({"symbol": ["OTHER"], "earnings_date": [AS_OF]})
    universe = build_universe(
        AS_OF, ["STOCKA"], {"STOCKA": ELIGIBLE_DF}, _config(), earnings_calendar=calendar
    )
    assert universe == frozenset({"STOCKA"})


def test_circuit_hit_excludes_symbol() -> None:
    universe = build_universe(
        AS_OF,
        ["STOCKA"],
        {"STOCKA": ELIGIBLE_DF},
        _config(),
        circuit_hit_symbols=frozenset({"STOCKA"}),
    )
    assert universe == frozenset()


def test_upcoming_ex_date_excludes_symbol() -> None:
    universe = build_universe(
        AS_OF,
        ["STOCKA"],
        {"STOCKA": ELIGIBLE_DF},
        _config(),
        upcoming_ex_date_symbols=frozenset({"STOCKA"}),
    )
    assert universe == frozenset()


def test_banned_until_excludes_symbol_within_ban() -> None:
    universe = build_universe(
        AS_OF,
        ["STOCKA"],
        {"STOCKA": ELIGIBLE_DF},
        _config(),
        banned_until={"STOCKA": date(2024, 6, 20)},
    )
    assert universe == frozenset()


def test_banned_until_includes_symbol_after_ban_expires() -> None:
    universe = build_universe(
        AS_OF,
        ["STOCKA"],
        {"STOCKA": ELIGIBLE_DF},
        _config(),
        banned_until={"STOCKA": date(2024, 6, 10)},
    )
    assert universe == frozenset({"STOCKA"})


def test_missing_candles_excludes_symbol() -> None:
    universe = build_universe(AS_OF, ["STOCKA", "STOCKB"], {"STOCKB": ELIGIBLE_DF}, _config())
    assert universe == frozenset({"STOCKB"})
