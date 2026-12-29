"""Open-protocol open-xiaoai streaming WebSocket adapter bridging into GadgetHub."""

from __future__ import annotations

import json
import re
import secrets
import time
from typing import Mapping

from ..jarvis import TurnConflictError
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
    return f"open-xiaoai-{secrets.token_hex(4)}"


def handle_open_xiaoai_connection(
    hub: GadgetHub,
    conn: WebSocketConnection,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Handle one open-xiaoai streaming WebSocket connection (kws, audio, abort, instruction)."""
    hdrs = {str(k).lower(): str(v).strip() for k, v in (headers or {}).items()}
    device_id = _normalize_device_id(hdrs.get("device-id") or hdrs.get("client-id"))
    header_room = hdrs.get("x-room", "")
    gadget: ConnectedGadget | None = None
    session_id = f"ox-{secrets.token_hex(6)}"
    prev_timeout = hub.track_pre_hello(conn)

    try:
        first = conn.recv_frame()
        if first is None or first[0] != OPCODE_TEXT:
            conn.send_text(json.dumps(build_error("expected_hello", "first frame must be open-xiaoai hello JSON")))
            return
        try:
            hello_raw = json.loads(first[1].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            conn.send_text(json.dumps(build_error("invalid_hello", "hello must be valid UTF-8 JSON")))
            return
        if not isinstance(hello_raw, dict) or hello_raw.get("type") != "hello":
            conn.send_text(json.dumps(build_error("expected_hello", "first message type must be hello")))
            return

        if isinstance(hello_raw.get("device_id"), str) and hello_raw["device_id"].strip():
            device_id = _normalize_device_id(hello_raw["device_id"])
        room = str(hello_raw.get("room") or header_room).strip()

        raw_audio = hello_raw.get("audio") if isinstance(hello_raw.get("audio"), dict) else {}
        codec = str(raw_audio.get("codec", "pcm_s16le")).lower()
        if codec not in ("opus", "pcm_s16le"):
            codec = "pcm_s16le"
        sample_rate = raw_audio.get("sample_rate", 16000)
        if type(sample_rate) is not int or not (8000 <= sample_rate <= 48000):
            sample_rate = 16000
        channels = raw_audio.get("channels", 1)
        if type(channels) is not int or not (1 <= channels <= 2):
            channels = 1
        frame_ms = raw_audio.get("frame_ms", 20)
        if type(frame_ms) is not int or not (10 <= frame_ms <= 120):
            frame_ms = 20

        hello = GadgetHello(
            device_id=device_id,
            device_type="xiaoai_stream",
            room=room,
            audio=AudioSpec(codec=codec, sample_rate=sample_rate, channels=channels, frame_ms=frame_ms),
            capabilities=GadgetCapabilities(
                audio_in=True,
                audio_out=True,
                hardware_aec=bool(hello_raw.get("hardware_aec", True)),
                screen=False,
                camera=False,
                ir_blaster=False,
                local_mcp_tools=(),
                proactive_push=True,
                battery_monitor=False,
            ),
            fw_version=str(hello_raw.get("version", "open-xiaoai-ws")),
        )
        gadget = ConnectedGadget(hello=hello, conn=conn, active_session_id=session_id)
        if not hub.promote_pre_hello_to_device(conn, gadget, prev_timeout):
            return

        conn.send_text(
            json.dumps({
                "type": "hello",
                "status": "ok",
                "device_id": device_id,
                "session_id": session_id,
                "room": room,
            }, ensure_ascii=False, separators=(",", ":"))
        )
        hub.orchestrator.audit.append(
            actor=f"xiaoai:{device_id}",
            action="open_xiaoai.connect",
            tier=Tier.TIER_0_READ,
            outcome="online",
            reason=f"codec={codec}",
            params={"session_id": session_id, "room": room},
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
            if mtype == "ping":
                conn.send_text(json.dumps({"type": "pong", "ts": msg.get("ts")}))
                continue

            if mtype in ("kws", "wake"):
                gadget.last_active_at = time.monotonic()
                sid = msg.get("session_id")
                tid = msg.get("turn_id")
                if sid is not None and not isinstance(sid, str):
                    conn.send_text(json.dumps(build_error("invalid_session_id", "session_id must be a string")))
                    continue
                if tid is not None and not isinstance(tid, str):
                    conn.send_text(json.dumps(build_error("invalid_turn_id", "turn_id must be a string")))
                    continue
                if sid:
                    gadget.active_session_id = sid
                if tid:
                    gadget.active_turn_id = tid
                conn.send_text(
                    json.dumps({
                        "type": "state",
                        "state": "listening",
                        "session_id": gadget.active_session_id,
                    })
                )
                continue

            if mtype in ("abort", "barge_in"):
                gadget.last_active_at = time.monotonic()
                gadget.barge_in_count += 1
                conn.send_text(
                    json.dumps({
                        "type": "tts",
                        "action": "stop",
                        "session_id": gadget.active_session_id,
                        "reason": str(msg.get("reason", "barge_in")),
                    })
                )
                continue

            if mtype in ("instruction", "text"):
                gadget.last_active_at = time.monotonic()
                text = msg.get("text", "")
                if not isinstance(text, str):
                    conn.send_text(json.dumps(build_error("invalid_text", "text must be a string")))
                    continue
                sid = msg.get("session_id")
                tid = msg.get("turn_id")
                if sid is not None and not isinstance(sid, str):
                    conn.send_text(json.dumps(build_error("invalid_session_id", "session_id must be a string")))
                    continue
                if tid is not None and not isinstance(tid, str):
                    conn.send_text(json.dumps(build_error("invalid_turn_id", "turn_id must be a string")))
                    continue
                uncertain = msg.get("uncertain", False)
                if type(uncertain) is not bool:
                    conn.send_text(json.dumps(build_error("invalid_uncertain", "uncertain must be a boolean")))
                    continue
                effective_sid = sid if sid is not None else gadget.active_session_id
                try:
                    res = hub.orchestrator.handle_text(
                        text,
                        actor=f"xiaoai:{device_id}",
                        uncertain=uncertain,
                        session_id=effective_sid,
                        turn_id=tid,
                    )
                except TurnConflictError as exc:
                    conn.send_text(json.dumps(build_error("turn_id_conflict", str(exc)), ensure_ascii=False))
                    continue
                except ValueError as exc:
                    conn.send_text(json.dumps(build_error("invalid_request", str(exc)), ensure_ascii=False))
                    continue
                conn.send_text(
                    json.dumps({
                        "type": "reply",
                        "session_id": effective_sid,
                        "ok": bool(res.get("ok")),
                        "route": res.get("route"),
                        "text": res.get("reply", ""),
                        "replayed": bool(res.get("replayed", False)),
                    }, ensure_ascii=False, separators=(",", ":"))
                )
                continue

            conn.send_text(json.dumps(build_error("unknown_type", f"unsupported open-xiaoai message type: {mtype}")))
    except (WebSocketProtocolError, OSError):
        pass
    finally:
        hub.untrack_pre_hello(conn)
        if gadget is not None:
            hub.unregister_external_gadget(gadget)
        conn.close()
