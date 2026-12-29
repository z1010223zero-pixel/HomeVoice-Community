"""Device executors: in-memory MockHomeExecutor and HomeAssistantExecutor."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any, Protocol

from .security import DeviceSpec


class DeviceExecutor(Protocol):
    def list_devices(self) -> list[dict[str, Any]]: ...
    def get_state(self, entity_id: str) -> dict[str, Any] | None: ...
    def execute(self, entity_id: str, service: str, params: dict[str, Any]) -> dict[str, Any]: ...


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
        with self._lock:
            snapshot = self._states.get(entity_id)
            if snapshot is None:
                return {"ok": False, "entity_id": entity_id, "error": "device_not_found"}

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
                if cmd in {"power", "turn_on"}:
                    snapshot["state"] = "on" if snapshot["state"] == "off" else "off"
            else:
                return {"ok": False, "entity_id": entity_id, "error": f"unsupported_service:{service}"}

            self.write_count += 1
            return {
                "ok": True,
                "entity_id": entity_id,
                "service": service,
                "state": snapshot["state"],
                "attributes": dict(attrs),
                "readback": snapshot["state"],
            }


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
        self.base_url = base_url.rstrip("/")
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
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout_sec) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Home Assistant HTTP {exc.code} on {path}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Home Assistant unreachable: {exc.reason}") from None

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
        domain = entity_id.split(".", 1)[0]
        payload: dict[str, Any] = {"entity_id": entity_id}
        for key in ("temperature", "brightness_pct", "kelvin", "command"):
            if key in params:
                payload[key] = params[key]
        self._request("POST", f"/api/services/{domain}/{service}", payload)

        readback = None
        try:
            state_obj = self._request("GET", f"/api/states/{entity_id}", timeout=0.5)
            if isinstance(state_obj, dict):
                readback = state_obj.get("state")
        except RuntimeError:
            readback = None

        return {
            "ok": True,
            "entity_id": entity_id,
            "service": service,
            "state": readback,
            "readback": readback,
        }
