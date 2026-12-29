"""Thread-safe GadgetHub runtime managing WebSocket devices, barge-in, cards, and proactive pushes."""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from ..jarvis import JarvisOrchestrator
from ..security import Tier
from .protocol import (
    AUDIO_PREFIX_DOWNLINK,
    AUDIO_PREFIX_UPLINK,
    PROTOCOL_VERSION,
    GadgetHello,
    ProactivePushRequest,
    build_avatar_state,
    build_error,
    build_proactive_push,
    build_tts_stop,
    build_ui_card,
    build_welcome,
    decode_audio_frame,
    encode_audio_frame,
    parse_hello,
    parse_push_request,
)
from .ws_transport import OPCODE_BINARY, OPCODE_TEXT, WebSocketConnection, WebSocketProtocolError

AudioHandler = Callable[["ConnectedGadget", bytes], bytes | None]


@dataclass
class ConnectedGadget:
    hello: GadgetHello
    conn: WebSocketConnection
    connected_at: float = field(default_factory=time.time)
    dnd_active: bool = False
    active_session_id: str | None = None
    active_turn_id: str | None = None
    barge_in_count: int = 0
    uplink_audio_frames: int = 0
    uplink_audio_bytes: int = 0
    last_telemetry: dict[str, Any] = field(default_factory=dict)
    pending_tools: dict[str, tuple[threading.Event, dict[str, Any]]] = field(default_factory=dict)

    def send_json(self, payload: dict[str, Any]) -> None:
        self.conn.send_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    def send_audio(self, payload: bytes) -> None:
        self.conn.send_binary(encode_audio_frame(AUDIO_PREFIX_DOWNLINK, payload))

    def public_summary(self) -> dict[str, Any]:
        return {
            "device_id": self.hello.device_id,
            "device_type": self.hello.device_type,
            "room": self.hello.room,
            "fw_version": self.hello.fw_version,
            "audio": asdict(self.hello.audio),
            "capabilities": {
                **asdict(self.hello.capabilities),
                "local_mcp_tools": list(self.hello.capabilities.local_mcp_tools),
            },
            "dnd_active": self.dnd_active,
            "active_session_id": self.active_session_id,
            "active_turn_id": self.active_turn_id,
            "barge_in_count": self.barge_in_count,
            "uplink_audio_frames": self.uplink_audio_frames,
            "uplink_audio_bytes": self.uplink_audio_bytes,
            "telemetry": dict(self.last_telemetry),
            "connected_at": self.connected_at,
        }


class GadgetHub:
    """Manages connected physical gadgets over the unified Gadget Wire Protocol v0.1."""

    def __init__(
        self,
        orchestrator: JarvisOrchestrator,
        *,
        urgent_push_agents: set[str] | frozenset[str] | None = None,
        session_timeout_s: int = 120,
        audio_handler: AudioHandler | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.urgent_push_agents = frozenset(a.strip() for a in (urgent_push_agents or set()) if a.strip())
        self.session_timeout_s = int(session_timeout_s)
        self.audio_handler = audio_handler
        self._devices: dict[str, ConnectedGadget] = {}
        self._pre_hello_conns: set[WebSocketConnection] = set()
        self._dnd_states: OrderedDict[str, bool] = OrderedDict()
        self._max_dnd_entries = 512
        self._pre_hello_timeout_s = 10.0
        self._lock = threading.Lock()

    def _remember_dnd(self, device_id: str, dnd_active: bool) -> None:
        self._dnd_states[device_id] = dnd_active
        self._dnd_states.move_to_end(device_id)
        while len(self._dnd_states) > self._max_dnd_entries:
            self._dnd_states.popitem(last=False)

    def track_pre_hello(self, conn: WebSocketConnection) -> float | None:
        """Track a pre-hello WebSocket connection and apply the pre-hello read timeout."""
        prev_timeout = conn.get_timeout()
        conn.set_timeout(self._pre_hello_timeout_s)
        with self._lock:
            self._pre_hello_conns.add(conn)
        return prev_timeout

    def untrack_pre_hello(self, conn: WebSocketConnection, prev_timeout: float | None = None) -> None:
        with self._lock:
            self._pre_hello_conns.discard(conn)
        if prev_timeout is not None:
            conn.set_timeout(prev_timeout)

    def promote_pre_hello_to_device(
        self,
        conn: WebSocketConnection,
        gadget: ConnectedGadget,
        prev_timeout: float | None = None,
    ) -> None:
        """Atomically move a pre-hello connection into the online device registry."""
        old_conn: WebSocketConnection | None = None
        device_id = gadget.hello.device_id
        with self._lock:
            self._pre_hello_conns.discard(conn)
            if device_id in self._dnd_states:
                self._dnd_states.move_to_end(device_id)
                gadget.dnd_active = self._dnd_states[device_id]
            previous = self._devices.get(device_id)
            if previous is not None:
                old_conn = previous.conn
            self._devices[device_id] = gadget
        conn.set_timeout(prev_timeout)
        if old_conn is not None:
            old_conn.close()

    def register_external_gadget(self, gadget: ConnectedGadget) -> None:
        """Register an adapted device (e.g. xiaozhi_esp32) in the unified registry."""
        self.promote_pre_hello_to_device(gadget.conn, gadget, gadget.conn.get_timeout())

    def unregister_external_gadget(self, gadget: ConnectedGadget) -> None:
        with self._lock:
            current = self._devices.get(gadget.hello.device_id)
            if current is gadget:
                del self._devices[gadget.hello.device_id]
            pending = list(gadget.pending_tools.values())
            gadget.pending_tools.clear()
        for evt, box in pending:
            box.setdefault("error", "device_disconnected")
            evt.set()

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            return [g.public_summary() for g in self._devices.values()]

    def set_dnd(self, device_id: str, dnd_active: bool) -> dict[str, Any]:
        if type(dnd_active) is not bool:
            return {"ok": False, "status": 400, "error": "dnd_active_must_be_boolean"}
        with self._lock:
            gadget = self._devices.get(device_id)
            if gadget is None:
                return {"ok": False, "status": 404, "error": "device_offline"}
            gadget.dnd_active = dnd_active
            self._remember_dnd(device_id, dnd_active)
        return {"ok": True, "status": 200, "device_id": device_id, "dnd_active": dnd_active}

    def close_all(self) -> None:
        with self._lock:
            gadgets = list(self._devices.values())
            self._devices.clear()
            pre_hello = list(self._pre_hello_conns)
            self._pre_hello_conns.clear()
        for g in gadgets:
            g.conn.close()
        for conn in pre_hello:
            conn.close()

    def send_tier2_confirm_card(
        self,
        device_id: str,
        *,
        card_id: str,
        confirm_id: str,
        title: str,
        body: str,
        ttl_s: int = 60,
    ) -> dict[str, Any]:
        """Push an interactive Tier-2 confirmation card to a screen-equipped online gadget."""
        with self._lock:
            gadget = self._devices.get(device_id)
        if gadget is None:
            return {"ok": False, "status": 404, "error": "device_offline"}
        if not gadget.hello.capabilities.screen:
            return {"ok": False, "status": 409, "error": "device_has_no_screen"}
        card = build_ui_card(
            card_id=card_id,
            kind="confirm_tier2",
            title=title,
            body=body,
            ttl_s=ttl_s,
            confirm_id=confirm_id,
            actions=[
                {"id": "approve", "label": "确认执行", "style": "danger", "requires_code": True, "confirm_id": confirm_id},
                {"id": "reject", "label": "取消", "style": "secondary", "confirm_id": confirm_id},
            ],
        )
        try:
            gadget.send_json(card)
        except OSError:
            return {"ok": False, "status": 503, "error": "send_failed"}
        return {"ok": True, "status": 200, "device_id": device_id, "card_id": card_id}

    def push_to_device(self, device_id: str, raw_body: dict[str, Any]) -> dict[str, Any]:
        """Handle an external Agent Proactive Push request honoring DND and urgent allowlists."""
        default_push_id = f"push-{secrets.token_hex(4)}"
        try:
            req: ProactivePushRequest = parse_push_request(raw_body, default_push_id=default_push_id)
        except ValueError as exc:
            return {"ok": False, "status": 400, "error": "invalid_push_request", "reason": str(exc)}

        # Decode optional audio payload before sending any frame to prevent partial delivery.
        audio_bytes: bytes | None = None
        if req.audio_b64:
            try:
                audio_bytes = base64.b64decode(req.audio_b64, validate=True)
            except ValueError:
                return {"ok": False, "status": 400, "error": "invalid_audio_b64"}

        with self._lock:
            gadget = self._devices.get(device_id)
            dnd_active = gadget.dnd_active if gadget is not None else False
        if gadget is None:
            return {"ok": False, "status": 404, "error": "device_offline"}
        if not gadget.hello.capabilities.proactive_push:
            return {"ok": False, "status": 409, "error": "proactive_push_unsupported"}

        suppressed_by_dnd = (
            dnd_active
            and req.priority != "urgent"
            and (req.priority == "low" or req.respect_dnd)
        )
        # Any push that attempts to break through DND (urgent or respect_dnd=False) or uses
        # priority="urgent" MUST come from an allowlisted source_agent.
        requires_urgent_allowlist = req.priority == "urgent" or (dnd_active and not suppressed_by_dnd)
        if requires_urgent_allowlist and req.source_agent not in self.urgent_push_agents:
            self.orchestrator.audit.append(
                actor=f"agent:{req.source_agent}",
                action="gadget.push",
                tier=Tier.TIER_X_FORBIDDEN,
                outcome="denied",
                reason="source_agent not allowlisted for urgent/DND-override push",
                params={"device_id": device_id, "push_id": req.push_id, "priority": req.priority},
            )
            return {"ok": False, "status": 403, "error": "urgent_push_forbidden"}

        if suppressed_by_dnd:
            card_sent = False
            if req.card is not None and gadget.hello.capabilities.screen:
                try:
                    gadget.send_json({
                        "v": PROTOCOL_VERSION,
                        "type": "ui_card",
                        "card_id": str(req.card.get("card_id", req.push_id)),
                        "kind": str(req.card.get("kind", "info")),
                        "title": str(req.card.get("title", "")),
                        "body": str(req.card.get("body", "")),
                        "ttl_s": int(req.card.get("ttl_s", 300)),
                    })
                    card_sent = True
                except OSError:
                    return {"ok": False, "status": 503, "error": "send_failed"}
            self.orchestrator.audit.append(
                actor=f"agent:{req.source_agent}",
                action="gadget.push",
                tier=Tier.TIER_0_READ,
                outcome="suppressed_dnd",
                reason="device in DND mode",
                params={"device_id": device_id, "push_id": req.push_id, "card_sent": card_sent},
            )
            return {
                "ok": True,
                "status": 200,
                "device_id": device_id,
                "push_id": req.push_id,
                "spoken": False,
                "suppressed_by_dnd": True,
                "card_sent": card_sent,
            }

        try:
            gadget.send_json(build_proactive_push(req))
            if audio_bytes is not None:
                gadget.send_audio(audio_bytes)
        except OSError:
            return {"ok": False, "status": 503, "error": "send_failed"}

        self.orchestrator.audit.append(
            actor=f"agent:{req.source_agent}",
            action="gadget.push",
            tier=Tier.TIER_0_READ,
            outcome="delivered",
            reason=f"priority={req.priority}",
            params={"device_id": device_id, "push_id": req.push_id},
        )
        return {
            "ok": True,
            "status": 200,
            "device_id": device_id,
            "push_id": req.push_id,
            "spoken": bool(req.speak_text or req.audio_b64),
            "suppressed_by_dnd": False,
            "card_sent": req.card is not None,
        }

    def handle_connection(self, conn: WebSocketConnection) -> None:
        """Drive a single connected Gadget WebSocket lifecycle until disconnect."""
        gadget: ConnectedGadget | None = None
        prev_timeout = self.track_pre_hello(conn)
        try:
            first = conn.recv_frame()
            if first is None or first[0] != OPCODE_TEXT:
                conn.send_text(json.dumps(build_error("expected_hello", "first frame must be JSON hello")))
                return
            try:
                hello_raw = json.loads(first[1].decode("utf-8"))
                hello = parse_hello(hello_raw)
            except (UnicodeDecodeError, ValueError) as exc:
                conn.send_text(json.dumps(build_error("invalid_hello", str(exc)), ensure_ascii=False))
                return

            gadget = ConnectedGadget(hello=hello, conn=conn)
            self.promote_pre_hello_to_device(conn, gadget, prev_timeout)

            gadget.send_json(
                build_welcome(
                    session_timeout_s=self.session_timeout_s,
                    dnd_active=gadget.dnd_active,
                    accepted_codec=hello.audio.codec,
                    urgent_sources=sorted(self.urgent_push_agents),
                )
            )
            self.orchestrator.audit.append(
                actor=f"gadget:{hello.device_id}",
                action="gadget.connect",
                tier=Tier.TIER_0_READ,
                outcome="online",
                reason=hello.device_type,
                params={"room": hello.room, "codec": hello.audio.codec},
            )

            while not conn.closed:
                frame = conn.recv_frame()
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == OPCODE_BINARY:
                    self._handle_binary(gadget, payload)
                elif opcode == OPCODE_TEXT:
                    self._handle_text(gadget, payload)
        except (WebSocketProtocolError, OSError):
            pass
        finally:
            self.untrack_pre_hello(conn)
            if gadget is not None:
                with self._lock:
                    current = self._devices.get(gadget.hello.device_id)
                    if current is gadget:
                        del self._devices[gadget.hello.device_id]
                    pending = list(gadget.pending_tools.values())
                    gadget.pending_tools.clear()
                for evt, box in pending:
                    box.setdefault("error", "device_disconnected")
                    evt.set()
            conn.close()

    def _handle_binary(self, gadget: ConnectedGadget, payload: bytes) -> None:
        try:
            direction, audio_bytes = decode_audio_frame(payload)
        except ValueError as exc:
            gadget.send_json(build_error("invalid_audio_frame", str(exc)))
            return
        if direction != AUDIO_PREFIX_UPLINK:
            gadget.send_json(build_error("invalid_direction", "uplink audio frames must use prefix 0x01"))
            return
        gadget.uplink_audio_frames += 1
        gadget.uplink_audio_bytes += len(audio_bytes)
        if self.audio_handler is not None:
            reply_audio = self.audio_handler(gadget, audio_bytes)
            if reply_audio:
                gadget.send_audio(reply_audio)

    def _handle_text(self, gadget: ConnectedGadget, payload: bytes) -> None:
        try:
            msg = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            gadget.send_json(build_error("invalid_json", "control frame must be valid UTF-8 JSON"))
            return
        if not isinstance(msg, dict):
            gadget.send_json(build_error("invalid_json", "control frame must be a JSON object"))
            return

        msg_type = msg.get("type")
        if msg_type == "ping":
            gadget.send_json({"v": PROTOCOL_VERSION, "type": "pong", "ts": msg.get("ts")})
            return

        if msg_type == "wake_detected":
            sid = msg.get("session_id")
            tid = msg.get("turn_id")
            gadget.active_session_id = str(sid) if sid is not None else gadget.active_session_id
            gadget.active_turn_id = str(tid) if tid is not None else gadget.active_turn_id
            gadget.send_json(build_avatar_state("listening"))
            return

        if msg_type == "barge_in":
            sid = msg.get("session_id") or gadget.active_session_id
            tid = msg.get("turn_id") or gadget.active_turn_id
            reason = str(msg.get("reason", "user_speech"))
            gadget.barge_in_count += 1
            gadget.send_json(build_tts_stop(session_id=sid, turn_id=tid, reason=reason))
            gadget.send_json(build_avatar_state("listening"))
            return

        if msg_type == "vision_frame":
            if not gadget.hello.capabilities.camera:
                gadget.send_json(build_error("camera_disabled", "device did not declare camera capability"))
                return
            trigger = msg.get("trigger")
            if not isinstance(trigger, str) or not trigger.strip():
                gadget.send_json(build_error("explicit_trigger_required", "vision_frame requires explicit trigger"))
                return
            self.orchestrator.audit.append(
                actor=f"gadget:{gadget.hello.device_id}",
                action="gadget.vision_frame",
                tier=Tier.TIER_0_READ,
                outcome="accepted",
                reason=f"trigger={trigger.strip()}",
                params={"mime": str(msg.get("mime", "")), "has_data": bool(msg.get("data_b64"))},
            )
            return

        if msg_type == "device_telemetry":
            telemetry: dict[str, Any] = {"updated_at": time.time()}
            for key in ("battery_pct", "temp_c", "charging", "uptime_s"):
                if key in msg:
                    telemetry[key] = msg[key]
            gadget.last_telemetry = telemetry
            return

        if msg_type == "ui_action":
            self._handle_ui_action(gadget, msg)
            return

        if msg_type == "tool_result":
            call_id = msg.get("call_id")
            if isinstance(call_id, str):
                with self._lock:
                    entry = gadget.pending_tools.pop(call_id, None)
                if entry is not None:
                    evt, box = entry
                    box.update(msg)
                    evt.set()
            return

        gadget.send_json(build_error("unknown_type", f"unsupported message type: {msg_type}"))

    def _handle_ui_action(self, gadget: ConnectedGadget, msg: dict[str, Any]) -> None:
        if not gadget.hello.capabilities.screen:
            gadget.send_json(build_error("screen_disabled", "device did not declare screen capability"))
            return
        if msg.get("action") != "tier2_confirm":
            gadget.send_json(build_error("unsupported_ui_action", str(msg.get("action"))))
            return
        approve = msg.get("approve")
        if type(approve) is not bool:
            gadget.send_json(build_error("approve_must_be_boolean", "approve must be strict boolean"))
            return
        code = msg.get("code")
        if type(code) is not str:
            gadget.send_json(build_error("invalid_code", "code must be a string"))
            return
        confirm_id = str(msg.get("confirm_id", ""))
        res = self.orchestrator.confirm_action(
            confirm_id,
            approve=approve,
            code=code,
            actor=f"gadget:{gadget.hello.device_id}",
        )
        ok = bool(res.get("ok"))
        card_id = str(msg.get("card_id", f"result-{confirm_id}"))
        title = "高风险操作已执行" if ok else "高风险操作未执行"
        body = f"单号 {confirm_id}：{res.get('reason', 'unknown')}"
        gadget.send_json(
            build_ui_card(card_id=f"{card_id}-res", kind="info", title=title, body=body, ttl_s=60)
        )
