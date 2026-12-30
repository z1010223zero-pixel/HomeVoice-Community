"""Zero-trust policy engine, confirmation store, rate limiter, and audit chain."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64
_ENTITY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")
_SAFE_SERVICES = frozenset({"turn_on", "turn_off", "set_temperature", "send_command"})
_FORBIDDEN_ACTIONS = frozenset({"shell", "exec", "eval", "system", "cmd", "file.write", "file.delete"})
_SECRET_KEY_PARTS = ("token", "secret", "password", "api_key", "apikey", "authorization", "key")


class Tier(str, Enum):
    TIER_0_READ = "TIER_0_READ"
    TIER_1_SAFE_CONTROL = "TIER_1_SAFE_CONTROL"
    TIER_2_HIGH_RISK = "TIER_2_HIGH_RISK"
    TIER_X_FORBIDDEN = "TIER_X_FORBIDDEN"


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    tier: Tier
    reason: str
    requires_confirm: bool = False


@dataclass(frozen=True)
class DeviceSpec:
    entity_id: str
    aliases: tuple[str, ...]
    room: str
    capabilities: tuple[str, ...]


@dataclass(frozen=True)
class PolicyConfig:
    read_entities: frozenset[str]
    safe_control_entities: frozenset[str]
    confirm_required_entities: frozenset[str]
    protected_entities: frozenset[str]
    ac_temp_min: int = 16
    ac_temp_max: int = 30
    rate_limit_per_min: int = 30
    allow_inline_demo_confirm: bool = False


@dataclass(frozen=True)
class BrainConfig:
    provider: str = "mock"
    allow_tools: bool = True


@dataclass(frozen=True)
class JarvisConfig:
    devices: dict[str, DeviceSpec]
    policy: PolicyConfig
    brain: BrainConfig = field(default_factory=BrainConfig)

    def alias_map(self) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for entity_id, spec in self.devices.items():
            for alias in spec.aliases:
                ids = result.setdefault(alias, [])
                if entity_id not in ids:
                    ids.append(entity_id)
        return result


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate configuration key: {key}")
        out[key] = value
    return out


def _as_entity_set(raw: Any, field_name: str, known: set[str]) -> frozenset[str]:
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ValueError(f"{field_name} must be a list of entity IDs")
    for item in raw:
        if not _ENTITY_RE.fullmatch(item):
            raise ValueError(f"invalid entity ID in {field_name}: {item}")
        if item not in known:
            raise ValueError(f"{field_name} references unknown device: {item}")
    return frozenset(raw)


def load_jarvis_config(path: Path) -> JarvisConfig:
    """Load and validate a Jarvis configuration file without allowing credentials."""
    raw = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_no_duplicate_keys)
    if not isinstance(raw, dict):
        raise ValueError("configuration root must be a JSON object")
    allowed_top = {"devices", "policy", "brain"}
    unknown_top = set(raw.keys()) - allowed_top
    if unknown_top:
        raise ValueError(f"unknown top-level configuration keys: {sorted(unknown_top)}")

    raw_devices = raw.get("devices")
    if not isinstance(raw_devices, dict) or not raw_devices:
        raise ValueError("devices must be a non-empty object")
    devices: dict[str, DeviceSpec] = {}
    for entity_id, meta in raw_devices.items():
        if not _ENTITY_RE.fullmatch(entity_id):
            raise ValueError(f"invalid device entity ID: {entity_id}")
        if not isinstance(meta, dict):
            raise ValueError(f"device spec must be an object: {entity_id}")
        aliases = meta.get("aliases", [])
        room = meta.get("room", "")
        caps = meta.get("capabilities", [])
        if not isinstance(aliases, list) or not aliases or any(not isinstance(a, str) or not a.strip() for a in aliases):
            raise ValueError(f"aliases must be a non-empty list of strings: {entity_id}")
        if not isinstance(room, str):
            raise ValueError(f"room must be a string: {entity_id}")
        if not isinstance(caps, list) or any(not isinstance(c, str) for c in caps):
            raise ValueError(f"capabilities must be a list of strings: {entity_id}")
        devices[entity_id] = DeviceSpec(
            entity_id=entity_id,
            aliases=tuple(a.strip() for a in aliases),
            room=room.strip(),
            capabilities=tuple(caps),
        )

    raw_policy = raw.get("policy")
    if not isinstance(raw_policy, dict):
        raise ValueError("policy must be an object")
    known = set(devices.keys())
    ac_min = raw_policy.get("ac_temp_min", 16)
    ac_max = raw_policy.get("ac_temp_max", 30)
    rate_limit = raw_policy.get("rate_limit_per_min", 30)
    inline_confirm = raw_policy.get("allow_inline_demo_confirm", False)
    if type(ac_min) is not int or type(ac_max) is not int or not (10 <= ac_min <= ac_max <= 35):
        raise ValueError("invalid ac_temp_min/ac_temp_max range")
    if type(rate_limit) is not int or not (1 <= rate_limit <= 600):
        raise ValueError("rate_limit_per_min must be an integer between 1 and 600")
    if type(inline_confirm) is not bool:
        raise ValueError("allow_inline_demo_confirm must be a boolean")

    policy = PolicyConfig(
        read_entities=_as_entity_set(raw_policy.get("read_entities", []), "read_entities", known),
        safe_control_entities=_as_entity_set(raw_policy.get("safe_control_entities", []), "safe_control_entities", known),
        confirm_required_entities=_as_entity_set(raw_policy.get("confirm_required_entities", []), "confirm_required_entities", known),
        protected_entities=_as_entity_set(raw_policy.get("protected_entities", []), "protected_entities", known),
        ac_temp_min=ac_min,
        ac_temp_max=ac_max,
        rate_limit_per_min=rate_limit,
        allow_inline_demo_confirm=inline_confirm,
    )

    raw_brain = raw.get("brain", {})
    if not isinstance(raw_brain, dict):
        raise ValueError("brain must be an object")
    provider = raw_brain.get("provider", "mock")
    allow_tools = raw_brain.get("allow_tools", True)
    if not isinstance(provider, str) or not provider.strip():
        raise ValueError("brain.provider must be a non-empty string")
    if type(allow_tools) is not bool:
        raise ValueError("brain.allow_tools must be a boolean")

    return JarvisConfig(devices=devices, policy=policy, brain=BrainConfig(provider=provider.strip(), allow_tools=allow_tools))


class RateLimiter:
    """Thread-safe sliding window rate limiter (events per 60 seconds)."""

    def __init__(self, limit_per_min: int = 30) -> None:
        self.limit_per_min = limit_per_min
        self._hits: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        cutoff = ts - 60.0
        with self._lock:
            while self._hits and self._hits[0] <= cutoff:
                self._hits.popleft()
            if len(self._hits) >= self.limit_per_min:
                return False
            self._hits.append(ts)
            return True


@dataclass(frozen=True)
class ConfirmationItem:
    confirm_id: str
    code: str
    actor: str
    action: str
    params: dict[str, Any]
    expires_at: float


class ConfirmationStore:
    """Single-use, TTL-bounded confirmation store with strict boolean approval."""

    def __init__(self, *, max_attempts: int = 5) -> None:
        self._items: dict[str, ConfirmationItem] = {}
        self._attempts: dict[str, int] = {}
        self.max_attempts = max(1, int(max_attempts))
        self._lock = threading.Lock()

    def create(self, actor: str, action: str, params: dict[str, Any], ttl_sec: float = 60.0) -> ConfirmationItem:
        now = time.monotonic()
        confirm_id = secrets.token_hex(8)
        code = f"{secrets.randbelow(1_000_000):06d}"
        item = ConfirmationItem(
            confirm_id=confirm_id,
            code=code,
            actor=actor,
            action=action,
            params=dict(params),
            expires_at=now + ttl_sec,
        )
        with self._lock:
            self._purge(now)
            self._items[confirm_id] = item
        return item

    def _purge(self, now: float) -> None:
        expired = [cid for cid, entry in self._items.items() if entry.expires_at <= now]
        for cid in expired:
            del self._items[cid]
            self._attempts.pop(cid, None)

    def consume(self, confirm_id: str, *, approve: Any, code: str) -> tuple[bool, ConfirmationItem | None, str]:
        if type(approve) is not bool:
            raise ValueError("approve must be boolean")
        if not isinstance(confirm_id, str) or not confirm_id:
            return False, None, "invalid_confirm_id"
        if not isinstance(code, str) or not code:
            return False, None, "invalid_code"

        now = time.monotonic()
        with self._lock:
            self._purge(now)
            item = self._items.get(confirm_id)
            if item is None:
                return False, None, "not_found_or_expired"
            if not secrets.compare_digest(item.code, code):
                attempts = self._attempts.get(confirm_id, 0) + 1
                if attempts >= self.max_attempts:
                    del self._items[confirm_id]
                    self._attempts.pop(confirm_id, None)
                    return False, None, "max_attempts_exceeded"
                self._attempts[confirm_id] = attempts
                return False, None, "code_mismatch"
            del self._items[confirm_id]
            self._attempts.pop(confirm_id, None)
        if not approve:
            return False, item, "rejected_by_user"
        return True, item, "approved"


def redact_params(value: Any) -> Any:
    """Recursively redact sensitive keys before writing to audit records."""
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if any(part in key_lower for part in _SECRET_KEY_PARTS):
                redacted[str(k)] = "[REDACTED]"
            else:
                redacted[str(k)] = redact_params(v)
        return redacted
    if isinstance(value, list):
        return [redact_params(item) for item in value]
    return value


class AuditLog:
    """Tamper-evident SHA-256 hash-chained audit log (file or memory)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._entries: list[dict[str, Any]] = []
        self._last_hash = GENESIS_HASH
        self._lock = threading.Lock()
        if path is not None and path.exists():
            self._load_existing(path)

    def _load_existing(self, path: Path) -> None:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            self._entries.append(entry)
            self._last_hash = str(entry.get("entry_hash", GENESIS_HASH))

    @staticmethod
    def _compute_hash(payload: dict[str, Any]) -> str:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def append(
        self,
        *,
        actor: str,
        action: str,
        tier: Tier | str,
        outcome: str,
        reason: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tier_value = tier.value if isinstance(tier, Tier) else str(tier)
        with self._lock:
            base = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "actor": actor,
                "action": action,
                "tier": tier_value,
                "outcome": outcome,
                "reason": reason,
                "params": redact_params(params or {}),
                "prev_hash": self._last_hash,
            }
            entry_hash = self._compute_hash(base)
            entry = {**base, "entry_hash": entry_hash}
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
                if os.name == "posix":
                    fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                    try:
                        os.fchmod(fd, 0o600)
                    except OSError:
                        pass
                    with os.fdopen(fd, "a", encoding="utf-8") as handle:
                        handle.write(line)
                else:
                    with self.path.open("a", encoding="utf-8") as handle:
                        handle.write(line)
            self._entries.append(entry)
            self._last_hash = entry_hash
            return dict(entry)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self._lock:
            return [dict(item) for item in self._entries[-safe_limit:]]

    def verify_chain(self) -> tuple[bool, int]:
        with self._lock:
            expected_prev = GENESIS_HASH
            for entry in self._entries:
                if entry.get("prev_hash") != expected_prev:
                    return False, len(self._entries)
                recorded_hash = entry.get("entry_hash")
                body = {k: v for k, v in entry.items() if k != "entry_hash"}
                if self._compute_hash(body) != recorded_hash:
                    return False, len(self._entries)
                expected_prev = str(recorded_hash)
            return True, len(self._entries)


class SecurityPolicy:
    """Evaluates every action request against Tier 0 / 1 / 2 / X rules."""

    def __init__(self, config: PolicyConfig) -> None:
        self.config = config
        self.limiter = RateLimiter(config.rate_limit_per_min)

    def evaluate(self, action: str, params: dict[str, Any] | None = None) -> PolicyDecision:
        data = params if isinstance(params, dict) else {}
        if not isinstance(action, str) or not action:
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "invalid action")
        lower_action = action.lower()
        if lower_action in _FORBIDDEN_ACTIONS or lower_action.startswith(("shell.", "exec.", "file.")):
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, f"forbidden action: {action}")

        if action == "devices.list":
            return PolicyDecision(True, Tier.TIER_0_READ, "read-only device list")

        if action == "ha.get_state":
            entity_id = data.get("entity_id")
            if not isinstance(entity_id, str) or not _ENTITY_RE.fullmatch(entity_id):
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "invalid entity_id")
            if entity_id not in self.config.read_entities:
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, f"entity not readable: {entity_id}")
            return PolicyDecision(True, Tier.TIER_0_READ, f"read-only state: {entity_id}")

        if action == "ha.control":
            return self._evaluate_control(data)

        return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, f"unknown action: {action}")

    def _evaluate_control(self, params: dict[str, Any]) -> PolicyDecision:
        entity_id = params.get("entity_id")
        service = params.get("service")
        if not isinstance(entity_id, str) or not _ENTITY_RE.fullmatch(entity_id):
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "invalid entity_id")

        if entity_id.startswith("lock."):
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, f"hard-blocked lock domain: {entity_id}")
        if entity_id in self.config.protected_entities:
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, f"protected entity hard-blocked: {entity_id}")

        if not isinstance(service, str) or service not in _SAFE_SERVICES:
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, f"service not allowlisted: {service}")

        if "temperature" in params:
            temp = params["temperature"]
            if type(temp) is not int:
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "temperature must be an integer")
            if not (self.config.ac_temp_min <= temp <= self.config.ac_temp_max):
                return PolicyDecision(
                    False,
                    Tier.TIER_X_FORBIDDEN,
                    f"temperature {temp} out of bounds [{self.config.ac_temp_min}, {self.config.ac_temp_max}]",
                )
        if service == "set_temperature":
            if not entity_id.startswith("climate.") or "temperature" not in params:
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "set_temperature requires climate entity and integer temperature")

        if service == "send_command" and not entity_id.startswith("remote."):
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "send_command requires remote entity")

        if "brightness_pct" in params:
            if not entity_id.startswith("light."):
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "brightness_pct requires light entity")
            pct = params["brightness_pct"]
            if type(pct) is not int or not (1 <= pct <= 100):
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "brightness_pct must be an integer in 1..100")

        if "kelvin" in params:
            if not entity_id.startswith("light."):
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "kelvin requires light entity")
            kelvin = params["kelvin"]
            if type(kelvin) is not int or not (2700 <= kelvin <= 6500):
                return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, "kelvin must be an integer in 2700..6500")

        if entity_id in self.config.confirm_required_entities:
            return PolicyDecision(
                True,
                Tier.TIER_2_HIGH_RISK,
                f"confirmation required for high-risk entity: {entity_id}",
                requires_confirm=True,
            )

        if entity_id not in self.config.safe_control_entities:
            return PolicyDecision(False, Tier.TIER_X_FORBIDDEN, f"entity not in safe allowlist: {entity_id}")

        return PolicyDecision(True, Tier.TIER_1_SAFE_CONTROL, f"allowlisted safe control: {entity_id}")
