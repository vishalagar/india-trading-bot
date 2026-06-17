"""Strategy registry & auto-discovery — T09 (Section 2.3).

`@register("NAME")` registers a `Strategy` subclass under a name matching a
key in `strategies.yaml`. `discover_strategies()` imports every module in
`tradingbot.strategies` (via `pkgutil.iter_modules`) so a new strategy is
"one new file + one block in `strategies.yaml`" — no existing file is
edited. `build_strategies()` then instantiates every *enabled* block from
`strategies.yaml`, validating its `params` dict against the registered
class's `params_model`.

Edge cases (Section 2.3 / T09):
    - duplicate `@register` names -> `DuplicateStrategyError`
    - a name `enabled: true` in `strategies.yaml` with no registered module
      -> `StrategyNotFoundError` (fail fast at startup)
"""
from __future__ import annotations

import importlib
import pkgutil

from tradingbot.core.config import StrategyBlock
from tradingbot.strategies.base import Strategy

__all__ = [
    "DuplicateStrategyError",
    "StrategyNotFoundError",
    "register",
    "discover_strategies",
    "get_strategy_class",
    "registered_names",
    "build_strategies",
]

_REGISTRY: dict[str, type[Strategy]] = {}


class DuplicateStrategyError(ValueError):
    """Raised when `@register` is applied with a name already registered to
    a different class (Section 2.3 edge case: duplicate names)."""


class StrategyNotFoundError(KeyError):
    """Raised when `strategies.yaml` enables a name with no registered class
    (Section 2.3 edge case: enabled-in-yaml-but-missing-module)."""


def register(name: str):
    """Class decorator: register a `Strategy` subclass under `name`.

    Sets `cls.name = name`. Re-registering the *same* class under the same
    name (e.g. a module re-imported) is a no-op; registering a *different*
    class under an already-used name raises `DuplicateStrategyError`.
    """

    def decorator(cls: type[Strategy]) -> type[Strategy]:
        existing = _REGISTRY.get(name)
        if existing is not None and existing is not cls:
            raise DuplicateStrategyError(
                f"Strategy name '{name}' is already registered to "
                f"{existing.__module__}.{existing.__qualname__} "
                f"(attempted re-registration by "
                f"{cls.__module__}.{cls.__qualname__}); "
                "registration names must be unique (Section 2.3)"
            )
        cls.name = name
        _REGISTRY[name] = cls
        return cls

    return decorator


def discover_strategies() -> None:
    """Import every module in `tradingbot.strategies` so `@register` decorators run.

    Idempotent — already-imported modules are returned from `sys.modules`.
    Skips `base` and `registry` themselves (neither registers a strategy).
    """
    import tradingbot.strategies as package

    for module_info in pkgutil.iter_modules(package.__path__):
        if module_info.name in {"base", "registry"}:
            continue
        importlib.import_module(f"{package.__name__}.{module_info.name}")


def get_strategy_class(name: str) -> type[Strategy]:
    """Look up a registered `Strategy` subclass by name.

    Raises `StrategyNotFoundError` if `name` is not registered.
    """
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        raise StrategyNotFoundError(
            f"No strategy registered as '{name}'. "
            f"Registered names: {registered_names()}"
        ) from exc


def registered_names() -> list[str]:
    """Return all currently registered strategy names, sorted."""
    return sorted(_REGISTRY)


def build_strategies(strategy_blocks: dict[str, StrategyBlock]) -> dict[str, Strategy]:
    """Instantiate every *enabled* strategy from `strategies.yaml` (Section 2.3).

    Runs `discover_strategies()` first so all strategy modules are imported
    and registered. For each enabled block, validates `block.params` against
    the registered class's `params_model` and instantiates it with
    `block.instruments`. Disabled blocks are skipped entirely.

    Raises `StrategyNotFoundError` if an enabled name has no registered
    class — fail fast at startup (Section 2.3).
    """
    discover_strategies()
    strategies: dict[str, Strategy] = {}
    for name, block in strategy_blocks.items():
        if not block.enabled:
            continue
        cls = get_strategy_class(name)
        params = cls.params_model(**block.params)
        strategies[name] = cls(params=params, instruments=block.instruments)
    return strategies
