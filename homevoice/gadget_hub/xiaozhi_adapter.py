"""Open-protocol xiaozhi WebSocket compatibility adapter bridging into GadgetHub and MCP."""

from __future__ import annotations

import json
import re
import secrets
import time
from typing import Any, Mapping

from ..security import Tier
from .hub import ConnectedGadget, GadgetHub
from .protocol import AudioSpec, GadgetCapabilities, GadgetHello, build_error
from .ws_transport import OPCODE_BINARY, OPCODE_TEXT, WebSocketConnection, WebSocketProtocolError

_SAFE_DEVICE_ID_RE = re.compile(r"[^A-Za-z0-9._:-]+")


def _normalize_device_id(raw: str | None) -> str:
    if isinstance(raw, str) and raw.strip():
        cleaned = _SAFE_DEVICE_ID_RE.sub("-", raw.strip()).strip("-")
        if cleaned:
            return cleaned[:120]
    return f"xiaozhi-{secrets.token_hex(4)}"


def handle_xiaozhi_connection(
    hub: GadgetHub,
    conn: WebSocketConnection,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Handle one xiaozhi-compatible WebSocket connection with zero-trust MCP bridging."""
    hdrs = {str(k).lower(): str(v).strip() for k, v in (headers or {}).items()}
    device_id = _normalize_device_id(hdrs.get("device-id") or hdrs.get("client-id"))
    gadget: ConnectedGadget | None = None
    session_id = f"xz-{secrets.token_hex(6)}"
    prev_timeout = hub.track_pre_hello(conn)

    try:
        first = conn.recv_frame()
        if first is None or first[0] != OPCODE_TEXT:
            conn.send_text(json.dumps(build_error("expected_hello", "first frame must be xiaozhi hello JSON")))
            return
        try:
            hello_raw = json.loads(first[1].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            conn.send_text(json.dumps(build_error("invalid_hello", "hello must be valid UTF-8 JSON")))
            return
        if not isinstance(hello_raw, dict) or hello_raw.get("type") != "hello":
            conn.send_text(json.dumps(build_error("expected_hello", "first message type must be hello")))
            return

        raw_audio = hello_raw.get("audio_params") if isinstance(hello_raw.get("audio_params"), dict) else {}
        codec = str(raw_audio.get("format", "opus")).lower()
        if codec not in ("opus", "pcm_s16le"):
            codec = "opus"
        sample_rate = raw_audio.get("sample_rate", 16000)
        if type(sample_rate) is not int or not (8000 <= sample_rate <= 48000):
            sample_rate = 16000
        channels = raw_audio.get("channels", 1)
        if type(channels) is not int or not (1 <= channels <= 2):
            channels = 1
        frame_duration = raw_audio.get("frame_duration", 60)
        if type(frame_duration) is not int or not (10 <= frame_duration <= 120):
            frame_duration = 60

        features = hello_raw.get("features") if isinstance(hello_raw.get("features"), dict) else {}
        hello = GadgetHello(
            device_id=device_id,
            device_type="xiaozhi_esp32",
            room="",
            audio=AudioSpec(codec=codec, sample_rate=sample_rate, channels=channels, frame_ms=frame_duration),
            capabilities=GadgetCapabilities(
                audio_in=True,
                audio_out=True,
                hardware_aec=bool(features.get("aec", False)),
                screen=bool(features.get("display", False)),
                camera=False,
                ir_blaster=False,
                local_mcp_tools=(),
                proactive_push=True,
                battery_monitor=False,
            ),
            fw_version=str(hello_raw.get("version", "xiaozhi-ws")),
        )
        gadget = ConnectedGadget(hello=hello, conn=conn, active_session_id=session_id)
        if not hub.promote_pre_hello_to_device(conn, gadget, prev_timeout):
            return

        conn.send_text(
            json.dumps({
                "type": "hello",
                "transport": "websocket",
                "session_id": session_id,
                "audio_params": {
                    "format": codec,
                    "sample_rate": sample_rate,
                    "channels": channels,
                    "frame_duration": frame_duration,
                },
            }, ensure_ascii=False, separators=(",", ":"))
        )
        hub.orchestrator.audit.append(
            actor=f"xiaozhi:{device_id}",
            action="xiaozhi.connect",
            tier=Tier.TIER_0_READ,
            outcome="online",
            reason=f"codec={codec}",
            params={"session_id": session_id},
        )

        while not conn.closed:
            frame = conn.recv_frame()
            if frame is None:
                break
            opcode, payload = frame
            if opcode == OPCODE_BINARY:
                gadget.last_active_at = time.monotonic()
                gadget.uplink_audio_frames += 1
                gadget.uplink_audio_bytes += len(payload)
                if hub.audio_handler is not None:
                    reply_audio = hub.audio_handler(gadget, payload)
                    if reply_audio:
                        conn.send_binary(reply_audio)
                continue

            if opcode != OPCODE_TEXT:
                continue
            try:
                msg = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                conn.send_text(json.dumps(build_error("invalid_json", "control frame must be valid UTF-8 JSON")))
                continue
            if not isinstance(msg, dict):
                continue

            mtype = msg.get("type")
            if mtype == "listen":
                gadget.last_active_at = time.monotonic()
                state = str(msg.get("state", ""))
                if msg.get("session_id"):
                    gadget.active_session_id = str(msg["session_id"])
                if state in ("start", "detect"):
                    conn.send_text(json.dumps({"type": "stt", "session_id": gadget.active_session_id, "text": ""}))
                continue

            if mtype == "abort":
                gadget.last_active_at = time.monotonic()
                gadget.barge_in_count += 1
                conn.send_text(
                    json.dumps({
                        "type": "tts",
                        "state": "stop",
                        "session_id": gadget.active_session_id,
                        "reason": str(msg.get("reason", "wake_word_detected")),
                    })
                )
                continue

            if mtype == "mcp":
                rpc_req = msg.get("payload")
                if not isinstance(rpc_req, dict):
                    conn.send_text(json.dumps(build_error("invalid_mcp_payload", "mcp.payload must be a JSON-RPC object")))
                    continue
                from ..mcp_bridge import handle_rpc_message

                rpc_resp = handle_rpc_message(rpc_req, hub.orchestrator, actor=f"xiaozhi:{device_id}")
                if rpc_resp is not None:
                    conn.send_text(
                        json.dumps({"type": "mcp", "session_id": gadget.active_session_id, "payload": rpc_resp}, ensure_ascii=False)
                    )
                continue

            if mtype == "ping":
                conn.send_text(json.dumps({"type": "pong", "ts": msg.get("ts")}))
                continue

            conn.send_text(json.dumps(build_error("unknown_type", f"unsupported xiaozhi message type: {mtype}")))
    except (WebSocketProtocolError, OSError):
        pass
    finally:
        hub.untrack_pre_hello(conn)
        if gadget is not None:
            hub.unregister_external_gadget(gadget)
        conn.close()
