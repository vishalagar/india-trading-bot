"""Tests for alerts/telegram.py (T22)."""
from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tradingbot.alerts.telegram import TelegramAlerter, _post


# ---------------------------------------------------------------------------
# _post helper (pure network call — mocked)
# ---------------------------------------------------------------------------

class TestPost:
    def test_returns_none_on_url_error(self):
        with patch("tradingbot.alerts.telegram.urllib_request.urlopen", side_effect=OSError("no network")):
            result = _post("token", "sendMessage", {"text": "hi"})
        assert result is None

    def test_returns_parsed_json_on_success(self):
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({"ok": True, "result": []}).encode()
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)
        with patch("tradingbot.alerts.telegram.urllib_request.urlopen", return_value=mock_response):
            result = _post("token", "getUpdates", {"offset": 0, "timeout": 0})
        assert result == {"ok": True, "result": []}


# ---------------------------------------------------------------------------
# No-op mode (missing credentials)
# ---------------------------------------------------------------------------

class TestNoopMode:
    def test_send_alert_no_op_when_no_env(self, monkeypatch):
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
        alerter = TelegramAlerter()
        # Should not raise
        alerter.send_alert("hello")

    def test_start_does_not_launch_threads_in_noop(self, monkeypatch):
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
        alerter = TelegramAlerter()
        alerter.start()
        assert alerter._sender_thread is None
        assert alerter._kill_thread is None

    def test_noop_flag_set_without_credentials(self, monkeypatch):
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
        alerter = TelegramAlerter()
        assert alerter._noop is True

    def test_noop_false_with_credentials(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        assert alerter._noop is False


# ---------------------------------------------------------------------------
# Queue and fire-and-forget
# ---------------------------------------------------------------------------

class TestFireAndForget:
    def test_send_alert_enqueues_message(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        alerter.send_alert("test message")
        assert alerter._queue.qsize() == 1
        assert alerter._queue.get_nowait() == "test message"

    def test_send_alert_drops_when_queue_full(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        # Fill the queue
        for i in range(alerter._queue.maxsize):
            alerter._queue.put_nowait(f"msg {i}")
        # This should not raise — silently dropped
        alerter.send_alert("overflow message")

    def test_send_fill_alert_enqueues(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        alerter.send_fill_alert("ORB_15", "BUY", "NIFTY25JUNFUT", 75, 25000.0)
        msg = alerter._queue.get_nowait()
        assert "FILL" in msg
        assert "NIFTY25JUNFUT" in msg

    def test_send_veto_alert_enqueues(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        alerter.send_veto_alert("ORB_15", "NIFTY25JUNFUT", "exposure cap")
        msg = alerter._queue.get_nowait()
        assert "VETO" in msg

    def test_send_circuit_breaker_alert(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        alerter.send_circuit_breaker_alert("DAILY", -3.1)
        msg = alerter._queue.get_nowait()
        assert "CIRCUIT BREAKER" in msg

    def test_send_error_alert(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        alerter.send_error_alert("kite_broker", "timeout on place_order")
        msg = alerter._queue.get_nowait()
        assert "ERROR" in msg


# ---------------------------------------------------------------------------
# Kill command — authentication
# ---------------------------------------------------------------------------

class TestKillCommand:
    def test_kill_from_authorised_chat_triggers_halt(self, monkeypatch, tmp_path):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        halt_calls = []
        alerter = TelegramAlerter(
            halt_callback=lambda reason: halt_calls.append(reason),
            kill_file_path=str(tmp_path / "KILL"),
        )
        # Simulate _check_kill_command finding /kill from the right chat
        with patch.object(alerter, "_execute_kill") as mock_execute:
            # Build a fake update that matches the authorised chat
            fake_resp = {
                "ok": True,
                "result": [
                    {
                        "update_id": 1,
                        "message": {
                            "chat": {"id": 456},
                            "text": "/kill",
                        },
                    }
                ],
            }
            with patch("tradingbot.alerts.telegram._post", return_value=fake_resp):
                alerter._check_kill_command()
            mock_execute.assert_called_once()

    def test_kill_from_unauthorised_chat_ignored(self, monkeypatch, tmp_path):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter(
            kill_file_path=str(tmp_path / "KILL"),
        )
        fake_resp = {
            "ok": True,
            "result": [
                {
                    "update_id": 1,
                    "message": {
                        "chat": {"id": 99999},  # different chat
                        "text": "/kill",
                    },
                }
            ],
        }
        with patch("tradingbot.alerts.telegram._post", return_value=fake_resp):
            with patch.object(alerter, "_execute_kill") as mock_execute:
                alerter._check_kill_command()
                mock_execute.assert_not_called()

    def test_execute_kill_writes_kill_file(self, monkeypatch, tmp_path):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        kill_path = tmp_path / "KILL"
        alerter = TelegramAlerter(kill_file_path=str(kill_path))
        with patch.object(alerter, "send_alert"):  # suppress queue enqueue
            alerter._execute_kill()
        assert kill_path.exists()

    def test_execute_kill_calls_halt_callback(self, monkeypatch, tmp_path):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        calls = []
        alerter = TelegramAlerter(
            halt_callback=lambda r: calls.append(r),
            kill_file_path=str(tmp_path / "KILL"),
        )
        with patch.object(alerter, "send_alert"):
            alerter._execute_kill()
        assert len(calls) == 1

    def test_stop_signals_running_false(self, monkeypatch):
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "abc:123")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "456")
        alerter = TelegramAlerter()
        alerter._running = True
        alerter.stop()
        assert alerter._running is False
