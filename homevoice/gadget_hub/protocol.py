"""Gadget Wire Protocol v0.1 schemas, validators, and frame builders."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = 1

AUDIO_PREFIX_UPLINK = 0x01
AUDIO_PREFIX_DOWNLINK = 0x02

VALID_DEVICE_TYPES = frozenset({"android_kiosk", "xiaoai_stream", "linux_daemon", "xiaozhi_esp32"})
VALID_AVATAR_STATES = frozenset({"idle", "listening", "thinking", "speaking", "alert"})
VALID_AUDIO_CODECS = frozenset({"opus", "pcm_s16le"})
VALID_PUSH_PRIORITIES = frozenset({"low", "normal", "urgent"})


@dataclass(frozen=True)
class AudioSpec:
    codec: str = "opus"
    sample_rate: int = 16000
    channels: int = 1
    frame_ms: int = 20


@dataclass(frozen=True)
class GadgetCapabilities:
    audio_in: bool = False
    audio_out: bool = False
    hardware_aec: bool = False
    screen: bool = False
    camera: bool = False
    ir_blaster: bool = False
    local_mcp_tools: tuple[str, ...] = ()
    proactive_push: bool = False
    battery_monitor: bool = False


@dataclass(frozen=True)
class GadgetHello:
    device_id: str
    device_type: str
    room: str = ""
    audio: AudioSpec = field(default_factory=AudioSpec)
    capabilities: GadgetCapabilities = field(default_factory=GadgetCapabilities)
    fw_version: str = ""


@dataclass(frozen=True)
class ProactivePushRequest:
    push_id: str
    source_agent: str
    priority: str = "normal"
    respect_dnd: bool = True
    speak_text: str = ""
    card: dict[str, Any] | None = None
    audio_b64: str | None = None


def _require_bool(raw: Any, field_name: str, default: bool = False) -> bool:
    if raw is None:
        return default
    if type(raw) is not bool:
        raise ValueError(f"{field_name} must be a boolean")
    return raw


def _require_int(raw: Any, field_name: str, default: int, *, minimum: int, maximum: int) -> int:
    if raw is None:
        return default
    if type(raw) is not int or not (minimum <= raw <= maximum):
        raise ValueError(f"{field_name} must be an integer in [{minimum}, {maximum}]")
    return raw


def encode_audio_frame(direction_byte: int, payload: bytes) -> bytes:
    """Prefix raw audio bytes with the 1-byte direction header (0x01 uplink / 0x02 downlink)."""
    if type(direction_byte) is not int or direction_byte not in (AUDIO_PREFIX_UPLINK, AUDIO_PREFIX_DOWNLINK):
        raise ValueError(f"invalid audio direction byte: {direction_byte!r}")
    return bytes([direction_byte]) + bytes(payload)


def decode_audio_frame(raw: bytes) -> tuple[int, bytes]:
    """Decode a binary Gadget audio frame into (direction_byte, payload_bytes)."""
    if not raw:
        raise ValueError("empty audio frame")
    direction = raw[0]
    if direction not in (AUDIO_PREFIX_UPLINK, AUDIO_PREFIX_DOWNLINK):
        raise ValueError(f"invalid audio direction prefix: {direction:#x}")
    return direction, raw[1:]


def parse_hello(msg: dict[str, Any]) -> GadgetHello:
    """Validate and parse a Gadget `hello` control frame."""
    if not isinstance(msg, dict) or msg.get("type") != "hello":
        raise ValueError("first message must be a hello object")
    version = msg.get("v", PROTOCOL_VERSION)
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise ValueError(f"unsupported protocol version: {version}")

    device_id = msg.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip() or "/" in device_id or len(device_id.strip()) > 128:
        raise ValueError("device_id must be a non-empty string (<=128 chars, no '/')")
    device_type = msg.get("device_type")
    if not isinstance(device_type, str) or device_type not in VALID_DEVICE_TYPES:
        raise ValueError(f"unsupported device_type: {device_type}")
    room = msg.get("room", "")
    if not isinstance(room, str):
        raise ValueError("room must be a string")
    fw_version = msg.get("fw_version", "")
    if not isinstance(fw_version, str):
        raise ValueError("fw_version must be a string")

    raw_audio = msg.get("audio", {})
    if not isinstance(raw_audio, dict):
        raise ValueError("audio must be an object")
    codec = raw_audio.get("codec", "opus")
    if not isinstance(codec, str) or codec not in VALID_AUDIO_CODECS:
        raise ValueError(f"unsupported audio codec: {codec}")
    audio = AudioSpec(
        codec=codec,
        sample_rate=_require_int(raw_audio.get("sample_rate"), "audio.sample_rate", 16000, minimum=8000, maximum=48000),
        channels=_require_int(raw_audio.get("channels"), "audio.channels", 1, minimum=1, maximum=2),
        frame_ms=_require_int(raw_audio.get("frame_ms"), "audio.frame_ms", 20, minimum=10, maximum=120),
    )

    raw_caps = msg.get("capabilities", {})
    if not isinstance(raw_caps, dict):
        raise ValueError("capabilities must be an object")
    raw_tools = raw_caps.get("local_mcp_tools", [])
    if not isinstance(raw_tools, list) or any(not isinstance(t, str) or not t.strip() for t in raw_tools):
        raise ValueError("capabilities.local_mcp_tools must be a list of non-empty strings")

    caps = GadgetCapabilities(
        audio_in=_require_bool(raw_caps.get("audio_in"), "capabilities.audio_in", False),
        audio_out=_require_bool(raw_caps.get("audio_out"), "capabilities.audio_out", False),
        hardware_aec=_require_bool(raw_caps.get("hardware_aec"), "capabilities.hardware_aec", False),
        screen=_require_bool(raw_caps.get("screen"), "capabilities.screen", False),
        camera=_require_bool(raw_caps.get("camera"), "capabilities.camera", False),
        ir_blaster=_require_bool(raw_caps.get("ir_blaster"), "capabilities.ir_blaster", False),
        local_mcp_tools=tuple(t.strip() for t in raw_tools),
        proactive_push=_require_bool(raw_caps.get("proactive_push"), "capabilities.proactive_push", False),
        battery_monitor=_require_bool(raw_caps.get("battery_monitor"), "capabilities.battery_monitor", False),
    )

    return GadgetHello(
        device_id=device_id.strip(),
        device_type=device_type,
        room=room.strip(),
        audio=audio,
        capabilities=caps,
        fw_version=fw_version.strip(),
    )


def parse_push_request(body: dict[str, Any], *, default_push_id: str) -> ProactivePushRequest:
    """Validate and parse an external Agent proactive push HTTP request."""
    if not isinstance(body, dict):
        raise ValueError("push body must be a JSON object")
    push_id = body.get("push_id", default_push_id)
    if not isinstance(push_id, str) or not push_id.strip():
        raise ValueError("push_id must be a non-empty string")
    source_agent = body.get("source_agent", "")
    if not isinstance(source_agent, str) or not source_agent.strip():
        raise ValueError("source_agent must be a non-empty string")
    priority = body.get("priority", "normal")
    if not isinstance(priority, str) or priority not in VALID_PUSH_PRIORITIES:
        raise ValueError(f"invalid priority: {priority}")
    respect_dnd = _require_bool(body.get("respect_dnd"), "respect_dnd", True)
    speak_text = body.get("speak_text", "")
    if not isinstance(speak_text, str):
        raise ValueError("speak_text must be a string")
    card = body.get("card")
    if card is not None:
        if not isinstance(card, dict):
            raise ValueError("card must be a JSON object")
        if str(card.get("kind", "")).strip().lower() == "confirm_tier2":
            raise ValueError("proactive push cannot use confirm_tier2 card")
        if "ttl_s" in card and (type(card["ttl_s"]) is not int or not (1 <= card["ttl_s"] <= 86400)):
            raise ValueError("card.ttl_s must be an integer in [1, 86400]")
    audio_b64 = body.get("audio_b64")
    if audio_b64 is not None and not isinstance(audio_b64, str):
        raise ValueError("audio_b64 must be a base64 string")
    if not speak_text.strip() and card is None and not audio_b64:
        raise ValueError("at least one of speak_text, card, or audio_b64 is required")
    return ProactivePushRequest(
        push_id=push_id.strip(),
        source_agent=source_agent.strip(),
        priority=priority,
        respect_dnd=respect_dnd,
        speak_text=speak_text.strip(),
        card=dict(card) if card is not None else None,
        audio_b64=audio_b64,
    )


def build_welcome(
    *,
    session_timeout_s: int,
    dnd_active: bool,
    accepted_codec: str,
    urgent_sources: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "v": PROTOCOL_VERSION,
        "type": "welcome",
        "session_timeout_s": session_timeout_s,
        "dnd_active": bool(dnd_active),
        "accepted_codec": accepted_codec,
    }
    if urgent_sources is not None:
        payload["urgent_sources"] = list(urgent_sources)
    return payload


def build_avatar_state(state: str, *, emotion: str = "neutral") -> dict[str, Any]:
    if state not in VALID_AVATAR_STATES:
        raise ValueError(f"invalid avatar state: {state}")
    return {
        "v": PROTOCOL_VERSION,
        "type": "avatar_state",
        "state": state,
        "emotion": emotion,
    }


def build_tts_stop(*, session_id: str | None, turn_id: str | None, reason: str) -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION,
        "type": "tts_stop",
        "session_id": session_id,
        "turn_id": turn_id,
        "reason": reason,
    }


def build_ui_card(
    *,
    card_id: str,
    kind: str,
    title: str,
    body: str,
    ttl_s: int = 60,
    confirm_id: str | None = None,
    actions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "v": PROTOCOL_VERSION,
        "type": "ui_card",
        "card_id": card_id,
        "kind": kind,
        "title": title,
        "body": body,
        "ttl_s": int(ttl_s),
    }
    if confirm_id is not None:
        payload["confirm_id"] = confirm_id
    if actions is not None:
        payload["actions"] = list(actions)
    return payload


def build_proactive_push(req: ProactivePushRequest) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "v": PROTOCOL_VERSION,
        "type": "proactive_push",
        "push_id": req.push_id,
        "source_agent": req.source_agent,
        "priority": req.priority,
        "respect_dnd": req.respect_dnd,
        "speak_text": req.speak_text,
    }
    if req.card is not None:
        kind = str(req.card.get("kind", "info")).strip()
        if kind.lower() == "confirm_tier2":
            raise ValueError("proactive push cannot use confirm_tier2 card")
        safe_card: dict[str, Any] = {
            "card_id": str(req.card.get("card_id", req.push_id)),
            "kind": kind or "info",
            "title": str(req.card.get("title", "")),
            "body": str(req.card.get("body", "")),
            "ttl_s": int(req.card.get("ttl_s", 300)),
        }
        payload["card"] = safe_card
    return payload


def build_error(error: str, detail: str) -> dict[str, Any]:
    return {
        "v": PROTOCOL_VERSION,
        "type": "error",
        "error": error,
        "detail": detail,
    }
