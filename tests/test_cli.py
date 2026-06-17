"""Tests for cli.py — T05 (download-data)."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tradingbot import cli
from tradingbot.core.config import Settings, load_settings
from tradingbot.data.historical_store import read_candles
from tradingbot.data.instrument_master import load_snapshot

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def settings_with_tmp_data(tmp_path: Path) -> Settings:
    settings = load_settings()
    new_data = settings.app.data.model_copy(
        update={
            "instrument_master_dir": tmp_path / "instrument_master",
            "parquet_dir": tmp_path / "candles",
        }
    )
    new_app = settings.app.model_copy(update={"data": new_data})
    return settings.model_copy(update={"app": new_app})


class _FakeKite:
    def __init__(self, instrument_rows: list[dict]) -> None:
        self._instrument_rows = instrument_rows
        self.historical_calls: list[tuple] = []

    def instruments(self) -> list[dict]:
        return self._instrument_rows

    def historical_data(self, instrument_token, from_date, to_date, interval):
        self.historical_calls.append((instrument_token, from_date, to_date, interval))
        ts = datetime(from_date.year, from_date.month, from_date.day, 9, 15, tzinfo=IST)
        return [{"date": ts, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1000}]


_RELIANCE_ROW = {
    "instrument_token": 738561,
    "exchange_token": 2885,
    "tradingsymbol": "RELIANCE",
    "name": "RELIANCE",
    "last_price": 2500.0,
    "expiry": "",
    "strike": 0.0,
    "tick_size": 0.05,
    "lot_size": 1,
    "instrument_type": "EQ",
    "segment": "NSE",
    "exchange": "NSE",
}


# ---------------------------------------------------------------------------
# argparse wiring
# ---------------------------------------------------------------------------


def test_parser_download_data_instruments() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(["download-data", "instruments"])
    assert args.command == "download-data"
    assert args.download_target == "instruments"


def test_parser_download_data_candles() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "download-data",
            "candles",
            "--symbols",
            "RELIANCE,TCS",
            "--exchange",
            "NSE",
            "--timeframe",
            "day",
            "--start",
            "2024-01-01",
            "--end",
            "2024-12-31",
        ]
    )
    assert args.symbols == "RELIANCE,TCS"
    assert args.exchange == "NSE"
    assert args.timeframe == "day"


def test_parser_requires_command() -> None:
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([])


# ---------------------------------------------------------------------------
# _cmd_download_instruments
# ---------------------------------------------------------------------------


def test_cmd_download_instruments_writes_snapshot(settings_with_tmp_data: Settings) -> None:
    kite = _FakeKite([_RELIANCE_ROW])
    as_of = date(2024, 12, 1)

    cli._cmd_download_instruments(kite, settings_with_tmp_data, as_of=as_of)

    master = load_snapshot(settings_with_tmp_data.app.data.instrument_master_dir, as_of)
    assert master.get("NSE", "RELIANCE").kite_token == 738561


# ---------------------------------------------------------------------------
# _cmd_download_candles
# ---------------------------------------------------------------------------


def test_cmd_download_candles_stores_data(settings_with_tmp_data: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    kite = _FakeKite([_RELIANCE_ROW])
    today = date(2024, 12, 1)

    # Seed the instrument master snapshot dated <= today (resolved via LiveClock().now().date())
    cli._cmd_download_instruments(kite, settings_with_tmp_data, as_of=today)

    class _FixedClock:
        def now(self):
            return datetime(today.year, today.month, today.day, 12, 0, tzinfo=IST)

    monkeypatch.setattr(cli, "LiveClock", _FixedClock)

    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "download-data",
            "candles",
            "--symbols",
            "RELIANCE",
            "--exchange",
            "NSE",
            "--timeframe",
            "day",
            "--start",
            "2024-11-01",
            "--end",
            "2024-11-01",
        ]
    )

    cli._cmd_download_candles(kite, settings_with_tmp_data, args)

    on_disk = read_candles(settings_with_tmp_data.app.data.parquet_dir, "NSE", "RELIANCE", "day")
    assert len(on_disk) == 1
    assert kite.historical_calls[0][0] == 738561


# ---------------------------------------------------------------------------
# _build_kite_client
# ---------------------------------------------------------------------------


def test_build_kite_client_requires_credentials(settings_with_tmp_data: Settings) -> None:
    settings = settings_with_tmp_data.model_copy(update={"kite_api_key": None, "kite_access_token": None})
    with pytest.raises(EnvironmentError):
        cli._build_kite_client(settings)
