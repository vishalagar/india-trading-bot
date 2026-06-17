"""Strategy package — T09 (Section 2.3).

Every strategy module (S1 `orb_breakout`, S2 `rsi2_reversion`, S3
`ema_trend`, ...) lives in this package and registers itself with
`@registry.register("NAME")`. Adding a new strategy is "one new file + one
block in `strategies.yaml`" — no existing file is edited
(`registry.discover_strategies()` auto-imports every module here via
`pkgutil.iter_modules`).

Pure package (Section 2.2): nothing here touches the network, the clock, or
env vars. Strategies receive data as plain models/dataframes plus the
`Clock` via `StrategyContext` (see `base.py`) and never import
`tradingbot.data`, `tradingbot.execution`, `tradingbot.risk`, or
`tradingbot.alerts`.
"""
from __future__ import annotations
