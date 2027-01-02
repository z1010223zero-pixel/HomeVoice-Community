"""Device executors: in-memory MockHomeExecutor and HomeAssistantExecutor."""

from __future__ import annotations

import json
import math
import threading
import urllib.error
import urllib.request
from http.client import HTTPException
from typing import Any, Protocol
from urllib.parse import urlparse

from .security import DeviceSpec, _ENTITY_RE


class DeviceExecutor(Protocol):
    def list_devices(self) -> list[dict[str, Any]]: ...
    def get_state(self, entity_id: str) -> dict[str, Any] | None: ...
    def execute(self, entity_id: str, service: str, params: dict[str, Any]) -> dict[str, Any]: ...


_IO_ERRORS = (RuntimeError, OSError, HTTPException, ValueError)
_ACTIVE_HVAC = {"cool", "heat", "heat_cool", "auto", "dry", "fan_only"}
_FIELDS = {
    "turn_on": {"brightness_pct", "kelvin"},
    "turn_off": set(),
    "set_temperature": {"temperature"},
    "send_command": {"command"},
}


def _result(entity_id, service, dispatched, verification, state=None, error=None):
    result = {
        "entity_id": entity_id, "service": service,
        "dispatched": dispatched, "verification": verification,
        "ok": dispatched and verification == "verified",
        "state": state, "readback": state,
    }
    if error:
        result["error"] = error
    return result


def _number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _valid_entity(entity_id):
    return isinstance(entity_id, str) and _ENTITY_RE.fullmatch(entity_id) is not None


def _valid(entity_id, service, params):
    if not isinstance(service, str) or service not in _FIELDS or not isinstance(params, dict):
        return False
    if entity_id.startswith("lock."):
        return False
    if params.get("entity_id", entity_id) != entity_id or params.get("service", service) != service:
        return False
    if params.keys() - {"entity_id", "service"} - _FIELDS[service]:
        return False
    if service == "set_temperature":
        # Policy may narrow this configurable range (default 16..30).
        temp = params.get("temperature")
        return entity_id.startswith("climate.") and type(temp) is int and 10 <= temp <= 35
    if service == "send_command":
        command = params.get("command")
        return entity_id.startswith("remote.") and isinstance(command, str) and bool(command.strip())
    if ("brightness_pct" in params or "kelvin" in params) and not entity_id.startswith("light."):
        return False
    if "brightness_pct" in params and not (
        type(params["brightness_pct"]) is int and 1 <= params["brightness_pct"] <= 100
    ):
        return False
    return "kelvin" not in params or (type(params["kelvin"]) is int and 2700 <= params["kelvin"] <= 6500)


def _verify(entity_id, service, params, snapshot):
    if not isinstance(snapshot, dict) or snapshot.get("entity_id", entity_id) != entity_id:
        return "readback_failed"
    state = snapshot.get("state")
    if not isinstance(state, str) or not state.strip() or state in ("unknown", "unavailable"):
        return "readback_failed"
    if service == "turn_off":
        return "verified" if state == "off" else "mismatch"
    if service == "turn_on":
        expected = _ACTIVE_HVAC if entity_id.startswith("climate.") else {"on"}
        if state not in expected:
            return "mismatch"
    attrs = snapshot.get("attributes", {})
    for key in sorted(_FIELDS[service]):
        if key not in params:
            continue
        if not isinstance(attrs, dict):
            return "readback_failed"
        target = params[key]
        if key == "brightness_pct" and "brightness" in attrs:
            actual = attrs["brightness"]
            # HA exposes brightness in 0..255. Allow only quantization of one step.
            if not _number(actual) or not 0 <= actual <= 255:
                return "readback_failed"
            if actual not in (math.floor(target * 255 / 100), math.ceil(target * 255 / 100)):
                return "mismatch"
        else:
            actual = attrs.get("color_temp_kelvin", attrs.get(key)) if key == "kelvin" else attrs.get(key)
            if not _number(actual):
                return "readback_failed"
            if actual != target:
                return "mismatch"
    return "verified"


def _checked(entity_id, service, params, snapshot):
    verification = _verify(entity_id, service, params, snapshot)
    state = snapshot.get("state") if verification != "readback_failed" else None
    error = {
        "mismatch": "状态未按预期变化，请检查设备",
        "readback_failed": "已送达但无法确认状态",
    }.get(verification)
    return _result(entity_id, service, True, verification, state, error)


class MockHomeExecutor:
    """Thread-safe in-memory home state simulator for zero-dependency demos."""

    def __init__(self, devices: dict[str, DeviceSpec]) -> None:
        self._devices = devices
        self._lock = threading.Lock()
        self.write_count = 0
        self._states: dict[str, dict[str, Any]] = {}
        for entity_id, spec in devices.items():
            self._states[entity_id] = self._initial_state(entity_id, spec)

    @staticmethod
    def _initial_state(entity_id: str, spec: DeviceSpec) -> dict[str, Any]:
        if entity_id.startswith("light."):
            return {"entity_id": entity_id, "state": "off", "attributes": {"brightness_pct": 60, "kelvin": 4000, "room": spec.room}}
        if entity_id.startswith("climate."):
            return {"entity_id": entity_id, "state": "cool", "attributes": {"temperature": 26, "room": spec.room}}
        if entity_id.startswith("lock."):
            return {"entity_id": entity_id, "state": "locked", "attributes": {"room": spec.room}}
        if entity_id.startswith("remote."):
            return {"entity_id": entity_id, "state": "off", "attributes": {"last_command": None, "room": spec.room}}
        if entity_id == "switch.nas_plug":
            return {"entity_id": entity_id, "state": "on", "attributes": {"room": spec.room, "critical": True}}
        return {"entity_id": entity_id, "state": "off", "attributes": {"room": spec.room}}

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            items: list[dict[str, Any]] = []
            for entity_id, spec in self._devices.items():
                snapshot = self._states[entity_id]
                items.append({
                    "entity_id": entity_id,
                    "room": spec.room,
                    "aliases": list(spec.aliases),
                    "capabilities": list(spec.capabilities),
                    "state": snapshot["state"],
                    "attributes": dict(snapshot["attributes"]),
                })
            return items

    def get_state(self, entity_id: str) -> dict[str, Any] | None:
        if not _valid_entity(entity_id):
            return None
        with self._lock:
            snapshot = self._states.get(entity_id)
            if snapshot is None:
                return None
            return {
                "entity_id": snapshot["entity_id"],
                "state": snapshot["state"],
                "attributes": dict(snapshot["attributes"]),
            }

    def execute(self, entity_id: str, service: str, params: dict[str, Any]) -> dict[str, Any]:
        if not _valid_entity(entity_id):
            return _result("", service, False, "unverifiable", error="invalid_entity_id")
        with self._lock:
            snapshot = self._states.get(entity_id)
            if snapshot is None:
                return _result(entity_id, service, False, "unverifiable", error="device_not_found")

            if not _valid(entity_id, service, params):
                return _result(entity_id, service, False, "unverifiable", error="invalid_command")
            attrs = snapshot["attributes"]
            if service == "turn_on":
                snapshot["state"] = "cool" if entity_id.startswith("climate.") else "on"
                if "brightness_pct" in params:
                    attrs["brightness_pct"] = params["brightness_pct"]
                if "kelvin" in params:
                    attrs["kelvin"] = params["kelvin"]
            elif service == "turn_off":
                snapshot["state"] = "off"
            elif service == "set_temperature":
                snapshot["state"] = "cool"
                attrs["temperature"] = params["temperature"]
            elif service == "send_command":
                cmd = str(params.get("command", ""))
                attrs["last_command"] = cmd
                if cmd == "power":
                    snapshot["state"] = "on" if snapshot["state"] == "off" else "off"
                elif cmd in {"turn_on", "turn_off"}:
                    snapshot["state"] = "on" if cmd == "turn_on" else "off"

            self.write_count += 1
            if service == "send_command":
                return _result(entity_id, service, True, "unverifiable", error="红外指令已送达，无法回读")
            result = _checked(entity_id, service, params, snapshot)
            result["attributes"] = dict(attrs)
            return result


MAX_HA_RESPONSE_BYTES = 1_048_576


def _reject_constant(value):
    raise ValueError("Invalid JSON number")


def valid_ha_url(raw: str) -> bool:
    base = raw.strip()
    try:
        parsed = urlparse(base)
        return (
            parsed.scheme in ("http", "https") and bool(parsed.hostname)
            and parsed.port != 0 and parsed.username is None
            and "?" not in base and "#" not in base
            and not any(ch.isspace() for ch in base)
        )
    except ValueError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HomeAssistantExecutor:
    """Minimal stdlib Home Assistant REST executor. Tokens never leave this class."""

    def __init__(
        self,
        base_url: str,
        token: str,
        devices: dict[str, DeviceSpec],
        *,
        timeout_sec: float = 5.0,
    ) -> None:
        if not base_url or not token:
            raise ValueError("HA_URL and HA_TOKEN are required for HomeAssistantExecutor")
        if not valid_ha_url(base_url):
            raise ValueError("HA_URL must be an http:// or https:// URL with a valid host")
        self.base_url = base_url.strip().rstrip("/")
        self._token = token
        self._devices = devices
        self.timeout_sec = timeout_sec

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        url = f"{self.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        data = json.dumps(body).encode("utf-8") if body is not None else None
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout or self.timeout_sec) as resp:
                raw_bytes = resp.read(MAX_HA_RESPONSE_BYTES + 1)
                if len(raw_bytes) > MAX_HA_RESPONSE_BYTES:
                    raise RuntimeError("Home Assistant response too large")
                raw = raw_bytes.decode("utf-8")
                result = json.loads(raw, parse_constant=_reject_constant) if raw.strip() else {}
                if isinstance(result, dict):
                    state = result.get("state")
                    if isinstance(state, str) and (self._token in state or "bearer " in state.lower()):
                        raise RuntimeError("Invalid HA state")
                return result
        except urllib.error.HTTPError as exc:
            with exc:
                code = exc.code
            raise RuntimeError(f"Home Assistant HTTP {code}") from None
        except _IO_ERRORS:
            raise RuntimeError("Home Assistant request failed") from None

    def list_devices(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for entity_id, spec in self._devices.items():
            state_obj = self.get_state(entity_id)
            items.append({
                "entity_id": entity_id,
                "room": spec.room,
                "aliases": list(spec.aliases),
                "capabilities": list(spec.capabilities),
                "state": state_obj.get("state", "unknown") if state_obj else "unavailable",
                "attributes": state_obj.get("attributes", {}) if state_obj else {},
            })
        return items

    def get_state(self, entity_id: str) -> dict[str, Any] | None:
        if not _valid_entity(entity_id):
            return None
        try:
            data = self._request("GET", f"/api/states/{entity_id}")
        except RuntimeError:
            return None
        if not isinstance(data, dict):
            return None
        return {
            "entity_id": data.get("entity_id", entity_id),
            "state": data.get("state", "unknown"),
            "attributes": data.get("attributes", {}),
        }

    def execute(self, entity_id: str, service: str, params: dict[str, Any]) -> dict[str, Any]:
        if not _valid_entity(entity_id):
            return _result("", service, False, "unverifiable", error="invalid_entity_id")
        domain = entity_id.split(".", 1)[0]
        if not _valid(entity_id, service, params):
            return _result(entity_id, service, False, "unverifiable", error="invalid_command")
        fields = _FIELDS[service]
        payload = {"entity_id": entity_id}
        for key in fields:
            if key in params:
                payload["color_temp_kelvin" if key == "kelvin" else key] = params[key]
        try:
            self._request("POST", f"/api/services/{domain}/{service}", payload)
        except _IO_ERRORS:
            # Lack of acknowledgement does not mean it is safe to retry a write.
            return _result(entity_id, service, False, "unverifiable", error="未确认送达，请核查设备")
        if service == "send_command":
            return _result(entity_id, service, True, "unverifiable", error="红外指令已送达，无法回读")
        if domain in {"scene", "script"}:
            return _result(entity_id, service, True, "unverifiable", error="已送达，无法确认执行效果")
        try:
            snapshot = self._request("GET", f"/api/states/{entity_id}", timeout=0.5)
        except _IO_ERRORS:
            snapshot = None
        return _checked(entity_id, service, params, snapshot)
