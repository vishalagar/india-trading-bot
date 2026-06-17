"""Tests for strategies/registry.py (T09, Section 2.3)."""
from __future__ import annotations

import pytest
from pydantic import BaseModel

from tradingbot.core.config import StrategyBlock
from tradingbot.strategies import registry
from tradingbot.strategies.base import Strategy


class _Params(BaseModel):
    period: int


class _StratA(Strategy):
    params_model = _Params


class _StratB(Strategy):
    params_model = _Params


@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate `_REGISTRY` per test so registrations don't leak across tests."""
    monkeypatch.setattr(registry, "_REGISTRY", {})


def test_register_sets_name_and_adds_to_registry() -> None:
    registry.register("STRAT_A")(_StratA)

    assert _StratA.name == "STRAT_A"
    assert registry.get_strategy_class("STRAT_A") is _StratA
    assert registry.registered_names() == ["STRAT_A"]


def test_reregistering_same_class_is_noop() -> None:
    registry.register("STRAT_A")(_StratA)
    registry.register("STRAT_A")(_StratA)  # idempotent re-import

    assert registry.registered_names() == ["STRAT_A"]


def test_duplicate_name_different_class_raises() -> None:
    registry.register("STRAT_A")(_StratA)

    with pytest.raises(registry.DuplicateStrategyError):
        registry.register("STRAT_A")(_StratB)


def test_get_strategy_class_unknown_name_raises() -> None:
    with pytest.raises(registry.StrategyNotFoundError):
        registry.get_strategy_class("DOES_NOT_EXIST")


def test_registered_names_sorted() -> None:
    registry.register("ZZZ")(_StratB)
    registry.register("AAA")(_StratA)

    assert registry.registered_names() == ["AAA", "ZZZ"]


def test_discover_strategies_does_not_raise() -> None:
    # No strategy modules exist yet (T10-T12); base/registry are skipped.
    registry.discover_strategies()


def test_build_strategies_instantiates_enabled_only() -> None:
    registry.register("STRAT_A")(_StratA)
    blocks = {
        "STRAT_A": StrategyBlock(enabled=True, instruments=["NIFTY"], params={"period": 14}),
        "STRAT_B": StrategyBlock(enabled=False, instruments=[], params={}),
    }

    built = registry.build_strategies(blocks)

    assert set(built) == {"STRAT_A"}
    strat = built["STRAT_A"]
    assert isinstance(strat, _StratA)
    assert strat.params.period == 14
    assert strat.instruments == ("NIFTY",)


def test_build_strategies_enabled_but_unregistered_raises() -> None:
    blocks = {
        "MISSING": StrategyBlock(enabled=True, instruments=[], params={}),
    }

    with pytest.raises(registry.StrategyNotFoundError):
        registry.build_strategies(blocks)
