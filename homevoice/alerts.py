"""Fail-closed Webhook and Telegram alert senders for Tier-2 confirmations."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

TransportFn = Callable[[str, dict[str, Any], dict[str, str], float], tuple[int, str]]


MAX_ALERT_RESPONSE_BYTES = 65536


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_transport(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json; charset=utf-8", **headers}
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(MAX_ALERT_RESPONSE_BYTES).decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                text = exc.read(MAX_ALERT_RESPONSE_BYTES).decode("utf-8", errors="ignore")
            except Exception:
                text = ""
            return int(exc.code), text


def _format_confirm_text(alert_payload: dict[str, Any]) -> str:
    confirm_id = str(alert_payload.get("confirm_id", ""))
    code = str(alert_payload.get("code", ""))
    action = str(alert_payload.get("action", ""))
    tier = str(alert_payload.get("tier", "TIER_2_HIGH_RISK"))
    params = alert_payload.get("params", {})
    entity_id = params.get("entity_id", "") if isinstance(params, dict) else ""
    service = params.get("service", "") if isinstance(params, dict) else ""
    return (
        f"[HomeVoice 二次确认 | {tier}]\n"
        f"动作: {action} ({entity_id} -> {service})\n"
        f"单号: {confirm_id}\n"
        f"验证码: {code}\n"
        "有效期 60 秒；如非本人操作请忽略。"
    )


class WebhookAlertSender:
    """POST confirmation alert JSON to a configured HTTPS/HTTP webhook."""

    def __init__(
        self,
        url: str,
        *,
        timeout: float = 5.0,
        headers: dict[str, str] | None = None,
        transport: TransportFn | None = None,
    ) -> None:
        self.url = url.strip()
        self.timeout = timeout
        self.headers = dict(headers or {})
        self._transport = transport or _default_transport

    def __call__(self, alert_payload: dict[str, Any]) -> bool:
        parsed = urlparse(self.url)
        if not self.url or parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        body = {
            "event": "homevoice.tier2_confirm",
            "text": _format_confirm_text(alert_payload),
            "confirm_id": alert_payload.get("confirm_id"),
            "code": alert_payload.get("code"),
            "actor": alert_payload.get("actor"),
            "action": alert_payload.get("action"),
            "tier": alert_payload.get("tier"),
            "params": alert_payload.get("params", {}),
        }
        try:
            status, _ = self._transport(self.url, body, self.headers, self.timeout)
            return 200 <= status < 300
        except Exception:
            return False


class TelegramAlertSender:
    """Send confirmation alerts via the Telegram Bot API without leaking bot tokens."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        timeout: float = 5.0,
        transport: TransportFn | None = None,
    ) -> None:
        self._bot_token = bot_token.strip()
        self.chat_id = str(chat_id).strip()
        self.timeout = timeout
        self._transport = transport or _default_transport

    def __repr__(self) -> str:
        return f"TelegramAlertSender(chat_id={self.chat_id!r}, token=[REDACTED])"

    def __call__(self, alert_payload: dict[str, Any]) -> bool:
        if not self._bot_token or not self.chat_id:
            return False
        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": _format_confirm_text(alert_payload),
            "disable_web_page_preview": True,
        }
        try:
            status, raw = self._transport(url, payload, {}, self.timeout)
            if not (200 <= status < 300):
                return False
            data = json.loads(raw) if raw else {}
            return bool(isinstance(data, dict) and data.get("ok") is True)
        except Exception:
            return False


class CompositeAlertSender:
    """Try multiple AlertSenders; returns True iff at least one sender succeeds (fail-closed)."""

    def __init__(self, senders: list[Callable[[dict[str, Any]], bool]]) -> None:
        self._senders = list(senders)

    def __call__(self, alert_payload: dict[str, Any]) -> bool:
        if not self._senders:
            return False
        delivered = False
        for sender in self._senders:
            try:
                if sender(alert_payload):
                    delivered = True
            except Exception:
                continue
        return delivered


class AuxiliaryAlertSender:
    """Deliver a primary code-bearing alert and notify a code-less auxiliary channel (e.g. screen card).

    Fail-closed invariant: returns True ONLY when the primary code-bearing sender succeeds.
    """

    def __init__(
        self,
        primary: Callable[[dict[str, Any]], bool] | None,
        auxiliary: Callable[[dict[str, Any]], bool],
    ) -> None:
        self._primary = primary
        self._auxiliary = auxiliary

    def __call__(self, alert_payload: dict[str, Any]) -> bool:
        primary_ok = False
        if self._primary is not None:
            try:
                primary_ok = bool(self._primary(alert_payload))
            except Exception:
                primary_ok = False
        if not primary_ok:
            return False
        try:
            self._auxiliary(alert_payload)
        except Exception:
            pass
        return True


def build_alert_sender_from_env() -> Callable[[dict[str, Any]], bool] | None:
    """Build a confirmation alert sender from environment variables, or None if unconfigured."""
    webhook_url = os.getenv("HOMEVOICE_ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        token = os.getenv("HOMEVOICE_ALERT_WEBHOOK_TOKEN", "").strip()
        headers = {"Authorization": f"Bearer {token}"} if token else None
        return WebhookAlertSender(webhook_url, headers=headers)

    bot_token = os.getenv("HOMEVOICE_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("HOMEVOICE_TELEGRAM_CHAT_ID", "").strip()
    if bot_token and chat_id:
        return TelegramAlertSender(bot_token, chat_id)

    return None
