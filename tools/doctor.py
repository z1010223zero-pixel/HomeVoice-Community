"""Zero-dependency deployment readiness check for HomeVoice Gateway (never prints secrets)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from homevoice.brains.openai_compat import PROVIDER_PRESETS
from homevoice.brains.registry import list_supported_brains
from homevoice.env_loader import load_dotenv_file
from homevoice.executors import valid_ha_url
from homevoice.gateway_server import build_tls_context, validate_gateway_security
from homevoice.security import load_jarvis_config
from tools.ha_discover import valid_ha_authority


def _truthy(env: Mapping[str, str], name: str) -> bool:
    return env.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _present(env: Mapping[str, str], name: str) -> bool:
    return bool(env.get(name, "").strip())


def _valid_http_url(raw: str) -> bool:
    stripped = raw.strip()
    if any(ord(c) <= 32 for c in stripped):
        return False
    try:
        parsed = urlparse(stripped)
        if parsed.username is not None or parsed.password is not None:
            return False
        return parsed.scheme in ("http", "https") and bool(parsed.hostname) and parsed.port != 0
    except ValueError:
        return False


def _check(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def run_doctor(
    env: Mapping[str, str],
    config_path: Path,
    *,
    websockets_available: bool | None = None,
    check_privacy_fn: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Inspect config, security invariants, TLS, brain credentials, and executor readiness."""
    checks: list[dict[str, str]] = []

    py_ver = sys.version_info
    if (py_ver.major, py_ver.minor) >= (3, 10):
        checks.append(_check("python", "ok", f"{py_ver.major}.{py_ver.minor}.{py_ver.micro}"))
    else:
        checks.append(_check("python", "error", f"{py_ver.major}.{py_ver.minor}.{py_ver.micro} (< 3.10)"))

    allow_inline_demo = False
    cfg_brain_provider = "mock"
    try:
        config = load_jarvis_config(config_path)
        allow_inline_demo = bool(config.policy.allow_inline_demo_confirm)
        cfg_brain_provider = config.brain.provider.strip().lower()
        checks.append(
            _check(
                "config",
                "ok",
                f"devices={len(config.devices)}, allow_inline_demo_confirm={allow_inline_demo}",
            )
        )
    except Exception as exc:
        checks.append(_check("config", "error", f"invalid config ({type(exc).__name__})"))

    host = env.get("HOMEVOICE_HOST", "127.0.0.1").strip() or "127.0.0.1"
    exec_mode = env.get("HOMEVOICE_EXECUTOR", "mock").strip().lower() or "mock"
    allow_unauth_demo = _truthy(env, "HOMEVOICE_ALLOW_UNAUTHENTICATED_MOCK_DEMO")
    has_api_token = _present(env, "HOMEVOICE_API_TOKEN")

    try:
        validate_gateway_security(
            executor_name=exec_mode,
            host=host,
            api_token="configured" if has_api_token else "",
            allow_inline_demo_confirm=allow_inline_demo,
            allow_unauthenticated_mock_demo=allow_unauth_demo,
        )
        checks.append(
            _check(
                "gateway_security",
                "ok",
                f"bind policy valid, api_token={'present' if has_api_token else 'absent'}",
            )
        )
    except ValueError:
        detail = ("disable allow_inline_demo_confirm for homeassistant"
                  if exec_mode == "homeassistant" and allow_inline_demo
                  else "HOMEVOICE_API_TOKEN required for non-loopback bind")
        checks.append(_check("gateway_security", "error", detail))

    cert_raw = env.get("HOMEVOICE_TLS_CERT", "").strip()
    key_raw = env.get("HOMEVOICE_TLS_KEY", "").strip()
    if not cert_raw and not key_raw:
        checks.append(_check("tls", "warn", "disabled (HTTP/WS only; configure cert+key for LAN WSS)"))
    else:
        try:
            build_tls_context(Path(cert_raw) if cert_raw else None, Path(key_raw) if key_raw else None)
            checks.append(_check("tls", "ok", "configured (TLS 1.2+ valid cert/key)"))
        except Exception as exc:
            checks.append(_check("tls", "error", f"invalid TLS configuration ({type(exc).__name__})"))

    ws_ok = (
        importlib.util.find_spec("websockets") is not None
        if websockets_available is None
        else bool(websockets_available)
    )
    brain = (env.get("HOMEVOICE_BRAIN", "").strip() or cfg_brain_provider or "mock").lower()
    supported = {item["provider"] for item in list_supported_brains()}
    if brain not in supported:
        checks.append(_check("brain", "error", "unknown brain provider"))
    elif brain == "mock":
        checks.append(_check("brain", "ok", "mock (offline demo, no API key required)"))
    elif brain in PROVIDER_PRESETS:
        preset = PROVIDER_PRESETS[brain]
        if preset.api_key_env is None:
            checks.append(_check("brain", "ok", f"{brain} (local endpoint, no API key required)"))
        elif _present(env, preset.api_key_env):
            checks.append(_check("brain", "ok", f"{brain} ({preset.api_key_env}=present)"))
        else:
            checks.append(_check("brain", "error", f"{brain} missing {preset.api_key_env}"))
    elif brain == "doubao-realtime":
        missing = [k for k in ("VOLC_APP_ID", "VOLC_ACCESS_TOKEN") if not _present(env, k)]
        if missing:
            checks.append(_check("brain", "error", f"doubao-realtime missing {', '.join(missing)}"))
        elif not ws_ok:
            checks.append(_check("brain", "error", "doubao-realtime requires optional package: websockets"))
        else:
            checks.append(_check("brain", "ok", "doubao-realtime (credentials=present, websockets=ok)"))
    elif brain == "gemini-live":
        if not _present(env, "GEMINI_API_KEY"):
            checks.append(_check("brain", "error", "gemini-live missing GEMINI_API_KEY"))
        elif not ws_ok:
            checks.append(_check("brain", "error", "gemini-live requires optional package: websockets"))
        else:
            checks.append(_check("brain", "ok", "gemini-live (GEMINI_API_KEY=present, websockets=ok)"))

    if not ws_ok and brain not in ("doubao-realtime", "gemini-live"):
        checks.append(_check("optional_websockets", "warn", "not installed (only needed for realtime voice)"))

    webhook_url = env.get("HOMEVOICE_ALERT_WEBHOOK_URL", "").strip()
    if webhook_url and not _valid_http_url(webhook_url):
        checks.append(_check("alert_webhook", "error", "HOMEVOICE_ALERT_WEBHOOK_URL must use http:// or https://"))
        has_webhook = False
    else:
        has_webhook = bool(webhook_url)
    has_tg_token = _present(env, "HOMEVOICE_TELEGRAM_BOT_TOKEN")
    has_tg_chat = _present(env, "HOMEVOICE_TELEGRAM_CHAT_ID")
    if has_tg_token != has_tg_chat:
        checks.append(_check("alert_telegram", "error", "configure both HOMEVOICE_TELEGRAM_BOT_TOKEN and HOMEVOICE_TELEGRAM_CHAT_ID"))
    has_telegram = has_tg_token and has_tg_chat
    has_primary_alert = has_webhook or has_telegram
    has_screen_aux = _present(env, "HOMEVOICE_SCREEN_ALERT_DEVICE")

    if exec_mode == "mock":
        checks.append(_check("executor", "ok", "mock (safe local simulation)"))
    elif exec_mode == "homeassistant":
        missing_ha = [k for k in ("HA_URL", "HA_TOKEN") if not _present(env, k)]
        if missing_ha:
            checks.append(_check("executor", "error", f"homeassistant missing {', '.join(missing_ha)}"))
        elif (not valid_ha_url(env["HA_URL"])
              or not valid_ha_authority(urlparse(env["HA_URL"].strip()).netloc)):
            checks.append(_check("executor", "error", "HA_URL must use http:// or https:// with a valid host"))
        elif not has_primary_alert:
            checks.append(
                _check(
                    "executor",
                    "error",
                    "homeassistant requires Webhook or Telegram primary alert channel for Tier-2 confirmations",
                )
            )
        else:
            aux = "present" if has_screen_aux else "absent"
            checks.append(_check("executor", "ok", f"homeassistant (HA_URL/HA_TOKEN=present, screen_aux={aux})"))
    else:
        checks.append(_check("executor", "error", "unsupported HOMEVOICE_EXECUTOR"))

    if check_privacy_fn is not None:
        code = int(check_privacy_fn())
        checks.append(_check("privacy", "ok" if code == 0 else "error", f"exit_code={code}"))

    ok = all(item["status"] != "error" for item in checks)
    return {"ok": ok, "checks": checks}


def _load_environment() -> bool:
    """Flag malformed assignments that the runtime loader silently skips."""
    path = Path(".env")
    try:
        if path.exists():
            seen = set()
            for line in path.read_text("utf-8-sig").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                key, sep, value = line.removeprefix("export ").partition("=")
                key = key.strip()
                if os.name == "nt":
                    key = key.upper()
                if not sep or not re.fullmatch(r"(?!\d)\w+", key) or key in seen or "\x00" in value:
                    return False
                seen.add(key)
                value = value.strip()
                if value.startswith(('"', "'")) and not re.fullmatch(
                    r"""(?:"(?:[^"\\]|\\.)*"|'[^']*')\s*(?:#.*)?""", value
                ):
                    return False
        load_dotenv_file(path)
    except (OSError, ValueError):
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    env_ok = _load_environment()
    parser = argparse.ArgumentParser(description="HomeVoice Gateway readiness doctor (zero secret output)")
    parser.add_argument("--config", type=Path, default=Path(os.getenv("HOMEVOICE_CONFIG", "examples/jarvis.example.json")))
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    args = parser.parse_args(argv)

    report = run_doctor(os.environ, args.config)
    if not env_ok:
        report["checks"].append(_check("env", "error", "invalid or unreadable .env"))
        report["ok"] = False
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["checks"]:
            label = item["status"].upper().ljust(5)
            print(f"[{label}] {item['name']}: {item['detail']}")
        print("READY" if report["ok"] else "NOT READY (resolve ERROR items above)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
