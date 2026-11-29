"""Notification channels (stdout, Telegram HTTP API via env vars, webhook)."""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from amm.config import NotifyConfig


class Notifier:
    """Dispatches alert messages to stdout, Telegram Bot API, and/or webhook."""

    def __init__(
        self,
        config: NotifyConfig | None = None,
        http_sender: Callable[[urllib.request.Request, int], bytes] | None = None,
    ) -> None:
        self.config = config or NotifyConfig()
        self._http_sender = http_sender or self._default_http_sender

    @staticmethod
    def _default_http_sender(req: urllib.request.Request, timeout: int = 15) -> bytes:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def notify(self, message: str, metadata: dict[str, Any] | None = None) -> dict[str, bool]:
        """Send notification across all configured channels. Returns channel status map."""
        results: dict[str, bool] = {}

        if self.config.stdout:
            print(message, flush=True)
            results["stdout"] = True

        if self.config.telegram is not None:
            token = os.environ.get(self.config.telegram.token_env, "").strip()
            chat_id = os.environ.get(self.config.telegram.chat_env, "").strip()
            if token and chat_id:
                results["telegram"] = self.send_telegram(token, chat_id, message)
            else:
                results["telegram"] = False

        webhook_url = self.config.webhook_url
        if not webhook_url and self.config.webhook_env:
            webhook_url = os.environ.get(self.config.webhook_env, "").strip() or None
        if webhook_url:
            results["webhook"] = self.send_webhook(webhook_url, message, metadata)

        return results

    def send_telegram(self, token: str, chat_id: str, message: str) -> bool:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        form_data = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=form_data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            self._http_sender(req, 15)
            return True
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"[Notifier] Telegram send failed: {exc}", file=sys.stderr)
            return False

    def send_webhook(
        self,
        url: str,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        body = json.dumps({"text": message, "metadata": metadata or {}}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            self._http_sender(req, 15)
            return True
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"[Notifier] Webhook send failed: {exc}", file=sys.stderr)
            return False
