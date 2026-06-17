"""Telegram alerts and /kill command handler — plan T22.

Design rules (Section T22):
1. `send_alert(msg)` is fire-and-forget — it enqueues the message and returns
   immediately. The trading loop must NEVER block on Telegram API latency or
   downtime.
2. A background thread drains the queue and posts to Telegram via HTTP. If the
   Telegram API is unreachable, messages are discarded after a short timeout
   (not retried indefinitely — the queue is bounded to prevent memory growth).
3. `/kill` polling: a second background thread polls `getUpdates` every 5 s.
   If it receives `/kill` from the authorised TELEGRAM_CHAT_ID, it calls the
   registered halt_callback and writes the KILL file so the runner also halts
   on its next iteration.

Credentials are read from environment variables (Section 6):
    TELEGRAM_BOT_TOKEN  — bot API token from @BotFather
    TELEGRAM_CHAT_ID    — numeric chat ID authorised to send /kill

If either variable is unset, `TelegramAlerter` operates in a no-op mode:
`send_alert` silently drops messages and the kill poller does not start.
This allows the system to run in test/local environments without Telegram creds.
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
from typing import Callable, Optional
from urllib import request as urllib_request
from urllib.error import URLError
import json

log = logging.getLogger(__name__)

_QUEUE_MAXSIZE = 200       # bound the alert queue (drop oldest if full)
_SEND_TIMEOUT_S = 5.0      # HTTP timeout for each Telegram call
_KILL_POLL_INTERVAL_S = 5  # how often to poll getUpdates for /kill
_TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"


def _post(token: str, method: str, payload: dict) -> dict | None:
    """POST to the Telegram Bot API. Returns parsed JSON or None on error."""
    url = _TELEGRAM_API.format(token=token, method=method)
    data = json.dumps(payload).encode()
    req = urllib_request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=_SEND_TIMEOUT_S) as resp:
            return json.loads(resp.read())
    except (URLError, OSError, json.JSONDecodeError) as exc:
        log.debug("Telegram API call failed (%s %s): %s", method, payload.get("text", "")[:40], exc)
        return None


class TelegramAlerter:
    """Fire-and-forget Telegram alerts + authenticated /kill command handler.

    Usage:
        alerter = TelegramAlerter(halt_callback=runner.halt)
        alerter.start()

        alerter.send_alert("Fill: BUY NIFTY25JUNFUT x75 @ ₹25000")
        alerter.send_daily_summary(summary_text)

        alerter.stop()

    In no-op mode (missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID):
        `send_alert` silently discards messages. No background threads are started.
    """

    def __init__(
        self,
        halt_callback: Callable[[str], None] | None = None,
        *,
        kill_file_path: str = "KILL",
    ) -> None:
        self._token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self._chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
        self._noop = not (self._token and self._chat_id)
        self._halt_callback = halt_callback
        self._kill_file_path = kill_file_path

        self._queue: queue.Queue[str] = queue.Queue(maxsize=_QUEUE_MAXSIZE)
        self._sender_thread: Optional[threading.Thread] = None
        self._kill_thread: Optional[threading.Thread] = None
        self._running = False
        self._last_update_id = 0  # Telegram getUpdates offset

        if self._noop:
            log.info(
                "TelegramAlerter: no-op mode (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set)"
            )

    def start(self) -> None:
        """Start background sender and kill-poller threads."""
        if self._noop:
            return
        self._running = True
        self._sender_thread = threading.Thread(
            target=self._sender_loop,
            name="telegram-sender",
            daemon=True,
        )
        self._sender_thread.start()
        self._kill_thread = threading.Thread(
            target=self._kill_poll_loop,
            name="telegram-kill-poller",
            daemon=True,
        )
        self._kill_thread.start()
        log.info("TelegramAlerter: started (chat_id=%s)", self._chat_id)

    def stop(self) -> None:
        """Signal background threads to stop and wait briefly for them to drain."""
        self._running = False
        # Unblock the sender queue
        try:
            self._queue.put_nowait("")  # sentinel
        except queue.Full:
            pass

    def send_alert(self, message: str) -> None:
        """Enqueue a message for async delivery. Never blocks the caller.

        If the queue is full, the message is silently dropped (plan T22: the
        trading loop must not block on Telegram).
        """
        if self._noop:
            return
        try:
            self._queue.put_nowait(message)
        except queue.Full:
            log.warning("Telegram queue full — alert dropped: %s", message[:80])

    def send_daily_summary(self, summary: str) -> None:
        """Send the EOD daily summary (same fire-and-forget mechanism)."""
        self.send_alert(f"📊 Daily Summary\n{summary}")

    def send_fill_alert(
        self,
        strategy: str,
        side: str,
        symbol: str,
        qty: int,
        price: float,
    ) -> None:
        msg = f"✅ FILL [{strategy}] {side} {symbol} x{qty} @ ₹{price:,.2f}"
        self.send_alert(msg)

    def send_veto_alert(self, strategy: str, symbol: str, reason: str) -> None:
        msg = f"⛔ VETO [{strategy}] {symbol}: {reason}"
        self.send_alert(msg)

    def send_circuit_breaker_alert(self, breaker: str, pnl_pct: float) -> None:
        msg = f"🚨 CIRCUIT BREAKER [{breaker}] tripped — P&L {pnl_pct:+.2f}%"
        self.send_alert(msg)

    def send_error_alert(self, context: str, error: str) -> None:
        msg = f"❌ ERROR [{context}]: {error}"
        self.send_alert(msg)

    # ------------------------------------------------------------------
    # Background threads
    # ------------------------------------------------------------------

    def _sender_loop(self) -> None:
        """Drain the alert queue and POST to Telegram."""
        while self._running:
            try:
                msg = self._queue.get(timeout=1.0)
                if not msg:  # sentinel
                    continue
                self._send_message(msg)
            except queue.Empty:
                pass
            except Exception:
                log.exception("Telegram sender thread error")

    def _kill_poll_loop(self) -> None:
        """Poll getUpdates every 5 s and act on /kill from authorised chat."""
        while self._running:
            try:
                self._check_kill_command()
            except Exception:
                log.exception("Telegram kill-poller error")
            time.sleep(_KILL_POLL_INTERVAL_S)

    def _check_kill_command(self) -> None:
        """Poll getUpdates and act on /kill if it comes from the authorised chat."""
        payload = {
            "offset": self._last_update_id + 1,
            "timeout": 0,
            "allowed_updates": ["message"],
        }
        resp = _post(self._token, "getUpdates", payload)
        if resp is None or not resp.get("ok"):
            return
        for update in resp.get("result", []):
            self._last_update_id = update["update_id"]
            msg = update.get("message", {})
            chat_id = str(msg.get("chat", {}).get("id", ""))
            text = msg.get("text", "").strip()

            if chat_id != str(self._chat_id):
                log.debug("Telegram /kill ignored from unauthorised chat %s", chat_id)
                continue

            if text == "/kill":
                log.critical("Telegram /kill received from authorised chat %s — halting", chat_id)
                self._execute_kill()

    def _execute_kill(self) -> None:
        """Write KILL file and invoke halt callback."""
        try:
            with open(self._kill_file_path, "w") as f:
                f.write("KILL\n")
        except OSError:
            log.exception("Failed to write KILL file")
        if self._halt_callback:
            try:
                self._halt_callback("Telegram /kill command")
            except Exception:
                log.exception("halt_callback raised during kill")
        self.send_alert("🛑 KILL command received — halting bot and flattening all positions.")

    def _send_message(self, text: str) -> None:
        """POST a text message to the Telegram chat."""
        _post(self._token, "sendMessage", {"chat_id": self._chat_id, "text": text})
