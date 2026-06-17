"""Tests for core/config.py — T02."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest
import yaml

from tradingbot.core.config import (
    EventsConfig,
    FuturesCostConfig,
    Settings,
    StrategyBlock,
    get_risk_settings,
    get_strategy_params,
    load_settings,
    require_live_credentials,
)

# ---------------------------------------------------------------------------
# Helpers — build a minimal valid config directory in tmp
# ---------------------------------------------------------------------------

_VALID_SETTINGS = {
    "mode": "backtest",
    "capital": 1000000,
    "timezone": "Asia/Kolkata",
    "log_level": "INFO",
    "data": {
        "parquet_dir": "data/",
        "nse_holidays_file": "src/tradingbot/data/nse_holidays.csv",
        "instrument_master_dir": "data/instrument_master/",
        "continuous_futures_dir": "data/continuous/",
    },
    "reports_dir": "reports/",
    "logs_dir": "logs/",
    "nse_user_agent": "Mozilla/5.0",
}

_VALID_STRATEGIES = {
    "ORB_15": {
        "enabled": True,
        "instruments": ["NIFTY", "BANKNIFTY"],
        "params": {"or_candle_count": 3},
    },
}

_VALID_RISK = {
    "capital": 1000000,
    "risk_per_trade_pct": 0.01,
    "single_stock_notional_cap_pct": 0.10,
    "min_risk_fraction": 0.25,
    "margin_per_order_pct": 0.25,
    "margin_utilisation_max_pct": 0.60,
    "futures_notional_max_multiple": 2.0,
    "circuit_breaker_daily_pct": -0.03,
    "circuit_breaker_weekly_pct": -0.06,
    "circuit_breaker_monthly_pct": -0.10,
    "max_positions_total": 8,
    "max_positions_s1": 2,
    "max_positions_s2": 5,
    "max_positions_s3": 2,
    "max_sector_positions_s2": 2,
    "stop_placement_timeout_s": 5,
    "stop_placement_retry_delay_s": 2,
    "sl_limit_offset_pct": 0.001,
    "watchdog_scan_interval_s": 60,
    "order_rate_per_second": 1,
    "intraday_squareoff_hour": 15,
    "intraday_squareoff_minute": 12,
    "eod_verify_hour": 15,
    "eod_verify_minute": 25,
    "eod_reconcile_hour": 18,
    "eod_reconcile_minute": 45,
}

_VALID_COSTS = {
    "equity_delivery": {
        "brokerage_pct": 0.0,
        "stt_buy_pct": 0.001,
        "stt_sell_pct": 0.001,
        "exchange_txn_pct": 0.0000297,
        "sebi_charges_pct": 0.000001,
        "stamp_duty_buy_pct": 0.00015,
        "gst_rate": 0.18,
        "dp_charge_inr": 15.93,
    },
    "equity_intraday": {
        "brokerage_pct": 0.0003,
        "brokerage_cap_inr": 20,
        "stt_sell_pct": 0.00025,
        "exchange_txn_pct": 0.0000297,
        "sebi_charges_pct": 0.000001,
        "stamp_duty_buy_pct": 0.00003,
        "gst_rate": 0.18,
    },
    "index_futures": {
        "brokerage_pct": 0.0003,
        "brokerage_cap_inr": 20,
        "stt_sell_schedules": [
            {"from": "2000-01-01", "to": "2024-09-30", "rate_pct": 0.000125},
            {"from": "2024-10-01", "to": "2026-03-31", "rate_pct": 0.0002},
            {"from": "2026-04-01", "to": None, "rate_pct": 0.0005},
        ],
        "exchange_txn_pct": 0.0000173,
        "sebi_charges_pct": 0.000001,
        "stamp_duty_buy_pct": 0.00002,
        "gst_rate": 0.18,
    },
}

_VALID_EVENTS = {
    "rbi_policy_dates": ["2024-02-08", "2024-04-05"],
    "union_budget_dates": ["2025-02-01"],
    "election_result_dates": ["2024-06-04"],
}

_VALID_UNIVERSE = {
    "liquidity": {"min_median_daily_value_crore": 100, "min_price_inr": 50.0},
    "filters": {
        "circuit_lookback_sessions": 5,
        "earnings_buffer_sessions": 2,
        "ex_date_buffer_days": 5,
        "circuit_ban_days": 60,
    },
    "index_membership": {"nifty_100_fallback": ["RELIANCE", "TCS"]},
}


@pytest.fixture()
def cfg_dir(tmp_path: Path) -> Path:
    """Write a valid minimal config directory and return its path."""
    def w(name: str, data: dict) -> None:
        (tmp_path / name).write_text(yaml.dump(data))

    w("settings.yaml", _VALID_SETTINGS)
    w("strategies.yaml", _VALID_STRATEGIES)
    w("risk.yaml", _VALID_RISK)
    w("costs.yaml", _VALID_COSTS)
    w("events.yaml", _VALID_EVENTS)
    w("universe.yaml", _VALID_UNIVERSE)
    return tmp_path


# ---------------------------------------------------------------------------
# load_settings
# ---------------------------------------------------------------------------


class TestLoadSettings:
    def test_loads_valid_config(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        assert s.app.mode == "backtest"
        assert s.app.capital == 1000000
        assert s.risk.risk_per_trade_pct == 0.01

    def test_mode_invalid_raises(self, cfg_dir: Path):
        bad = {**_VALID_SETTINGS, "mode": "demo"}
        (cfg_dir / "settings.yaml").write_text(yaml.dump(bad))
        with pytest.raises(Exception, match="mode"):
            load_settings(config_dir=cfg_dir)

    def test_missing_file_raises(self, cfg_dir: Path):
        (cfg_dir / "risk.yaml").unlink()
        with pytest.raises(FileNotFoundError):
            load_settings(config_dir=cfg_dir)

    def test_strategies_parsed(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        assert "ORB_15" in s.strategies
        assert s.strategies["ORB_15"].enabled is True
        assert s.strategies["ORB_15"].instruments == ["NIFTY", "BANKNIFTY"]

    def test_paths_resolved_to_absolute(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        assert s.app.data.parquet_dir.is_absolute()

    def test_credentials_from_env(self, cfg_dir: Path, monkeypatch):
        monkeypatch.setenv("KITE_API_KEY", "test-key")
        monkeypatch.setenv("ALGO_REGISTRATION_CONFIRMED", "true")
        s = load_settings(config_dir=cfg_dir)
        assert s.kite_api_key == "test-key"
        assert s.algo_registration_confirmed is True

    def test_missing_credentials_returns_none(self, cfg_dir: Path, monkeypatch):
        monkeypatch.delenv("KITE_API_KEY", raising=False)
        s = load_settings(config_dir=cfg_dir)
        assert s.kite_api_key is None

    def test_settings_frozen(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        with pytest.raises(Exception):
            s.app = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# get_strategy_params
# ---------------------------------------------------------------------------


class TestGetStrategyParams:
    def test_returns_correct_block(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        block = get_strategy_params(s, "ORB_15")
        assert isinstance(block, StrategyBlock)
        assert block.params["or_candle_count"] == 3

    def test_unknown_strategy_raises(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        with pytest.raises(KeyError, match="UNKNOWN"):
            get_strategy_params(s, "UNKNOWN")

    def test_no_risk_in_block(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        block = get_strategy_params(s, "ORB_15")
        # The block must NOT contain risk numbers
        assert not hasattr(block, "risk_per_trade_pct")
        assert not hasattr(block, "circuit_breaker_daily_pct")


# ---------------------------------------------------------------------------
# EventsConfig.is_blackout
# ---------------------------------------------------------------------------


class TestEventsConfig:
    def test_rbi_date_is_blackout(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        assert s.events.is_blackout(date(2024, 2, 8)) is True

    def test_budget_date_is_blackout(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        assert s.events.is_blackout(date(2025, 2, 1)) is True

    def test_normal_day_not_blackout(self, cfg_dir: Path):
        s = load_settings(config_dir=cfg_dir)
        assert s.events.is_blackout(date(2024, 3, 15)) is False


# ---------------------------------------------------------------------------
# FuturesCostConfig.stt_sell_rate — date-boundary tests
# ---------------------------------------------------------------------------


class TestSttSchedule:
    def _make_futures_cost(self) -> FuturesCostConfig:
        from tradingbot.core.config import _parse_stt_schedules

        schedules = _parse_stt_schedules(_VALID_COSTS["index_futures"]["stt_sell_schedules"])
        raw = {k: v for k, v in _VALID_COSTS["index_futures"].items() if k != "stt_sell_schedules"}
        return FuturesCostConfig(**raw, stt_sell_schedules=schedules)

    def test_rate_before_oct2024(self):
        fc = self._make_futures_cost()
        assert fc.stt_sell_rate(date(2024, 9, 30)) == pytest.approx(0.000125)

    def test_rate_from_oct2024(self):
        fc = self._make_futures_cost()
        assert fc.stt_sell_rate(date(2024, 10, 1)) == pytest.approx(0.0002)

    def test_rate_from_apr2026(self):
        fc = self._make_futures_cost()
        assert fc.stt_sell_rate(date(2026, 4, 1)) == pytest.approx(0.0005)

    def test_rate_boundary_mar2026(self):
        fc = self._make_futures_cost()
        assert fc.stt_sell_rate(date(2026, 3, 31)) == pytest.approx(0.0002)


# ---------------------------------------------------------------------------
# require_live_credentials
# ---------------------------------------------------------------------------


class TestRequireLiveCredentials:
    def _settings_with_creds(self, cfg_dir: Path, confirmed: bool = True) -> Settings:
        from unittest.mock import patch

        env_vars = {
            "KITE_API_KEY": "key",
            "KITE_API_SECRET": "secret",
            "KITE_ACCESS_TOKEN": "token",
            "KITE_USER_ID": "AB1234",
            "ALGO_REGISTRATION_CONFIRMED": "true" if confirmed else "false",
        }
        with patch.dict(os.environ, env_vars):
            return load_settings(config_dir=cfg_dir)

    def test_passes_with_all_creds(self, cfg_dir: Path):
        s = self._settings_with_creds(cfg_dir)
        require_live_credentials(s)  # should not raise

    def test_fails_without_algo_confirmed(self, cfg_dir: Path):
        s = self._settings_with_creds(cfg_dir, confirmed=False)
        with pytest.raises(AssertionError, match="ALGO_REGISTRATION_CONFIRMED"):
            require_live_credentials(s)

    def test_fails_with_missing_api_key(self, cfg_dir: Path):
        from unittest.mock import patch

        env_vars = {
            "KITE_API_SECRET": "secret",
            "KITE_ACCESS_TOKEN": "token",
            "KITE_USER_ID": "AB1234",
            "ALGO_REGISTRATION_CONFIRMED": "true",
        }
        with patch.dict(os.environ, env_vars, clear=False):
            # Ensure KITE_API_KEY is absent
            os.environ.pop("KITE_API_KEY", None)
            s = load_settings(config_dir=cfg_dir)
        with pytest.raises(EnvironmentError, match="KITE_API_KEY"):
            require_live_credentials(s)
