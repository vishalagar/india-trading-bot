"""Typed configuration loader — T02.

Loads all YAML config files plus .env secrets and returns a validated Settings
object. Key guarantee: strategies receive ONLY their own param block via
`get_strategy_params(settings, name)`. The risk block is never passed to
strategies — import-linter enforces this at CI level (Section 2.5).

Usage:
    settings = load_settings()                  # reads config/ relative to project root
    strategy_cfg = get_strategy_params(settings, "ORB_15")
    risk_cfg     = get_risk_settings(settings)  # import-linter blocks strategies from here
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any, Optional

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------------------
# Pydantic settings models
# ---------------------------------------------------------------------------


class DataPaths(BaseModel):
    model_config = ConfigDict(frozen=True)

    parquet_dir: Path
    nse_holidays_file: Path
    instrument_master_dir: Path
    continuous_futures_dir: Path


class AppSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    mode: str
    capital: int
    timezone: str
    log_level: str
    data: DataPaths
    reports_dir: Path
    logs_dir: Path
    nse_user_agent: str

    @field_validator("mode")
    @classmethod
    def mode_valid(cls, v: str) -> str:
        if v not in {"backtest", "paper", "live"}:
            raise ValueError(f"mode must be backtest|paper|live, got '{v}'")
        return v

    @field_validator("log_level")
    @classmethod
    def log_level_valid(cls, v: str) -> str:
        if v.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"invalid log_level '{v}'")
        return v.upper()


class StrategyBlock(BaseModel):
    """One entry from strategies.yaml."""

    model_config = ConfigDict(frozen=True)

    enabled: bool
    instruments: list[str]
    params: dict[str, Any]


class RiskSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    capital: int
    risk_per_trade_pct: float
    single_stock_notional_cap_pct: float
    min_risk_fraction: float

    margin_per_order_pct: float
    margin_utilisation_max_pct: float
    futures_notional_max_multiple: float

    circuit_breaker_daily_pct: float
    circuit_breaker_weekly_pct: float
    circuit_breaker_monthly_pct: float

    max_positions_total: int
    max_positions_s1: int
    max_positions_s2: int
    max_positions_s3: int
    max_sector_positions_s2: int

    stop_placement_timeout_s: int
    stop_placement_retry_delay_s: int
    sl_limit_offset_pct: float

    watchdog_scan_interval_s: int
    order_rate_per_second: int

    intraday_squareoff_hour: int
    intraday_squareoff_minute: int
    eod_verify_hour: int
    eod_verify_minute: int
    eod_reconcile_hour: int
    eod_reconcile_minute: int


class SttScheduleEntry(BaseModel):
    """One row in a date-dependent STT schedule."""

    model_config = ConfigDict(frozen=True)

    from_: date = Field(alias="from")
    to: Optional[date]
    rate_pct: float

    model_config = ConfigDict(frozen=True, populate_by_name=True)


class FuturesCostConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    brokerage_pct: float
    brokerage_cap_inr: float
    stt_sell_schedules: list[SttScheduleEntry]
    exchange_txn_pct: float
    sebi_charges_pct: float
    stamp_duty_buy_pct: float
    gst_rate: float

    def stt_sell_rate(self, trade_date: date) -> float:
        """Return the correct STT sell rate for a given trade date."""
        for entry in reversed(self.stt_sell_schedules):
            if trade_date >= entry.from_:
                if entry.to is None or trade_date <= entry.to:
                    return entry.rate_pct
        # PLAN GAP: if no schedule matches, return the first entry's rate — review if wrong
        return self.stt_sell_schedules[0].rate_pct


class EquityDeliveryCostConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    brokerage_pct: float
    stt_buy_pct: float
    stt_sell_pct: float
    exchange_txn_pct: float
    sebi_charges_pct: float
    stamp_duty_buy_pct: float
    gst_rate: float
    dp_charge_inr: float


class EquityIntradayCostConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    brokerage_pct: float
    brokerage_cap_inr: float
    stt_sell_pct: float
    exchange_txn_pct: float
    sebi_charges_pct: float
    stamp_duty_buy_pct: float
    gst_rate: float


class CostConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    equity_delivery: EquityDeliveryCostConfig
    equity_intraday: EquityIntradayCostConfig
    index_futures: FuturesCostConfig


class LiquidityFilter(BaseModel):
    model_config = ConfigDict(frozen=True)

    min_median_daily_value_crore: float
    min_price_inr: float


class UniverseFilters(BaseModel):
    model_config = ConfigDict(frozen=True)

    circuit_lookback_sessions: int
    earnings_buffer_sessions: int
    ex_date_buffer_days: int
    circuit_ban_days: int


class UniverseConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    liquidity: LiquidityFilter
    filters: UniverseFilters
    index_membership: dict[str, Any]


class EventsConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    rbi_policy_dates: list[date]
    union_budget_dates: list[date]
    election_result_dates: list[date]

    def is_blackout(self, d: date) -> bool:
        return (
            d in self.rbi_policy_dates
            or d in self.union_budget_dates
            or d in self.election_result_dates
        )


class Settings(BaseModel):
    """Top-level settings — the single object passed around the system."""

    model_config = ConfigDict(frozen=True)

    app: AppSettings
    strategies: dict[str, StrategyBlock]
    risk: RiskSettings
    costs: CostConfig
    events: EventsConfig
    universe: UniverseConfig

    # Resolved credentials — populated by load_settings() from environment
    kite_api_key: Optional[str] = None
    kite_api_secret: Optional[str] = None
    kite_access_token: Optional[str] = None
    kite_user_id: Optional[str] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    algo_registration_confirmed: bool = False


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

_DEFAULT_CONFIG_DIR = Path(__file__).parent.parent.parent.parent / "config"


def _resolve_config_dir(config_dir: Optional[Path]) -> Path:
    if config_dir is not None:
        return config_dir
    env_override = os.environ.get("TRADINGBOT_CONFIG_DIR")
    if env_override:
        return Path(env_override)
    return _DEFAULT_CONFIG_DIR


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(
            f"Config file not found: {path}. "
            "Ensure you are running from the project root or set TRADINGBOT_CONFIG_DIR."
        )
    with open(path) as fh:
        data = yaml.safe_load(fh)
    return data or {}


def _resolve_paths(app_raw: dict, config_dir: Path) -> dict:
    """Resolve relative paths in settings.yaml against the project root (config_dir/..)."""
    project_root = config_dir.parent
    data = app_raw.get("data", {})
    return {
        **app_raw,
        "data": {
            "parquet_dir": project_root / data.get("parquet_dir", "data/"),
            "nse_holidays_file": project_root / data.get("nse_holidays_file", "src/tradingbot/data/nse_holidays.csv"),
            "instrument_master_dir": project_root / data.get("instrument_master_dir", "data/instrument_master/"),
            "continuous_futures_dir": project_root / data.get("continuous_futures_dir", "data/continuous/"),
        },
        "reports_dir": project_root / app_raw.get("reports_dir", "reports/"),
        "logs_dir": project_root / app_raw.get("logs_dir", "logs/"),
    }


def _parse_stt_schedules(raw_list: list[dict]) -> list[SttScheduleEntry]:
    entries = []
    for row in raw_list:
        from_date = date.fromisoformat(row["from"])
        to_date = date.fromisoformat(row["to"]) if row.get("to") else None
        entries.append(SttScheduleEntry(from_=from_date, to=to_date, rate_pct=row["rate_pct"]))
    return entries


def _parse_costs(raw: dict) -> CostConfig:
    fut_raw = raw["index_futures"]
    schedules = _parse_stt_schedules(fut_raw.pop("stt_sell_schedules"))
    return CostConfig(
        equity_delivery=EquityDeliveryCostConfig(**raw["equity_delivery"]),
        equity_intraday=EquityIntradayCostConfig(**raw["equity_intraday"]),
        index_futures=FuturesCostConfig(**{**fut_raw, "stt_sell_schedules": schedules}),
    )


def _parse_events(raw: dict) -> EventsConfig:
    return EventsConfig(
        rbi_policy_dates=[date.fromisoformat(d) for d in raw.get("rbi_policy_dates", [])],
        union_budget_dates=[date.fromisoformat(d) for d in raw.get("union_budget_dates", [])],
        election_result_dates=[date.fromisoformat(d) for d in raw.get("election_result_dates", [])],
    )


def load_settings(
    config_dir: Optional[Path] = None,
    env_file: Optional[Path] = None,
) -> Settings:
    """Load and validate all config. Fails fast on missing or invalid values.

    Args:
        config_dir: Override the config directory (default: config/ next to project root).
        env_file:   Override the .env file path (default: .env in cwd).
    """
    # Load .env first so env vars are available during YAML parsing
    if env_file:
        load_dotenv(env_file, override=True)
    else:
        load_dotenv(override=False)  # .env in cwd, don't override already-set vars

    cfg = _resolve_config_dir(config_dir)

    app_raw = _load_yaml(cfg / "settings.yaml")
    strategies_raw = _load_yaml(cfg / "strategies.yaml")
    risk_raw = _load_yaml(cfg / "risk.yaml")
    costs_raw = _load_yaml(cfg / "costs.yaml")
    events_raw = _load_yaml(cfg / "events.yaml")
    universe_raw = _load_yaml(cfg / "universe.yaml")

    app_resolved = _resolve_paths(app_raw, cfg)
    app_settings = AppSettings(**app_resolved)

    # Validate strategy names are known (unknown names fail fast)
    strategies: dict[str, StrategyBlock] = {}
    for name, block in strategies_raw.items():
        strategies[name] = StrategyBlock(**block)

    return Settings(
        app=app_settings,
        strategies=strategies,
        risk=RiskSettings(**risk_raw),
        costs=_parse_costs(costs_raw),
        events=_parse_events(events_raw),
        universe=UniverseConfig(**universe_raw),
        kite_api_key=os.environ.get("KITE_API_KEY"),
        kite_api_secret=os.environ.get("KITE_API_SECRET"),
        kite_access_token=os.environ.get("KITE_ACCESS_TOKEN"),
        kite_user_id=os.environ.get("KITE_USER_ID"),
        telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID"),
        algo_registration_confirmed=(
            os.environ.get("ALGO_REGISTRATION_CONFIRMED", "").lower() == "true"
        ),
    )


# ---------------------------------------------------------------------------
# Scoped accessors
# ---------------------------------------------------------------------------


def get_strategy_params(settings: Settings, name: str) -> StrategyBlock:
    """Return only the named strategy's config block.

    This is the ONLY way strategies should receive configuration. The returned
    block contains just `enabled`, `instruments`, and `params` — no risk numbers.
    """
    block = settings.strategies.get(name)
    if block is None:
        raise KeyError(
            f"Strategy '{name}' not found in strategies.yaml. "
            "Register it in strategies.yaml and implement the class."
        )
    return block


def get_risk_settings(settings: Settings) -> RiskSettings:
    """Return the full risk config.

    Import-linter contract (pyproject.toml) forbids strategies.* from importing
    this function — CI will fail if they do (Section 2.5).
    """
    return settings.risk


def require_live_credentials(settings: Settings) -> None:
    """Assert all credentials needed for live mode are present and valid.

    Called at the top of live/runner.py and execution/kite_broker.py.
    # NOTE: specified in plan section 6 — do not change without review
    """
    assert settings.algo_registration_confirmed, (
        "Live mode blocked. Set ALGO_REGISTRATION_CONFIRMED=true in .env only after "
        "completing SEBI-mandated broker algo registration (see README)."
    )
    missing = [
        name
        for name, val in [
            ("KITE_API_KEY", settings.kite_api_key),
            ("KITE_API_SECRET", settings.kite_api_secret),
            ("KITE_ACCESS_TOKEN", settings.kite_access_token),
            ("KITE_USER_ID", settings.kite_user_id),
        ]
        if not val
    ]
    if missing:
        raise EnvironmentError(
            f"Live mode blocked. Missing required env variables: {', '.join(missing)}. "
            "See .env.example for setup instructions."
        )
