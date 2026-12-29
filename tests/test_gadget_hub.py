import base64
import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gadget_hub import (
    AUDIO_PREFIX_DOWNLINK,
    AUDIO_PREFIX_UPLINK,
    GadgetHub,
    connect_websocket,
    decode_audio_frame,
    encode_audio_frame,
)
from homevoice.gadget_hub.ws_transport import (
    OPCODE_BINARY,
    OPCODE_TEXT,
    WebSocketConnection,
    WebSocketError,
    WebSocketProtocolError,
    compute_accept_key,
    encode_frame,
    parse_upgrade_headers,
)
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import load_jarvis_config


def _http_json(method: str, url: str, payload: dict | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))


def _sample_hello(device_id: str = "desk-linux-01", *, screen: bool = True, camera: bool = False) -> dict:
    return {
        "v": 1,
        "type": "hello",
        "device_id": device_id,
        "device_type": "linux_daemon",
        "room": "study",
        "audio": {"codec": "opus", "sample_rate": 16000, "channels": 1, "frame_ms": 20},
        "capabilities": {
            "audio_in": True,
            "audio_out": True,
            "hardware_aec": True,
            "screen": screen,
            "camera": camera,
            "ir_blaster": False,
            "local_mcp_tools": ["device.set_volume"],
            "proactive_push": True,
            "battery_monitor": True,
        },
        "fw_version": "0.1.0-test",
    }


def _wait_for_device(base_url: str, headers: dict[str, str], device_id: str, timeout: float = 3.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, body = _http_json("GET", f"{base_url}/v1/gadgets", headers=headers)
        if status == 200:
            for dev in body.get("devices", []):
                if dev.get("device_id") == device_id:
                    return dev
        time.sleep(0.05)
    raise AssertionError(f"device {device_id} did not appear online")


class WebSocketFramingTests(unittest.TestCase):
    def test_accept_key_and_upgrade_validation(self):
        # RFC 6455 §1.3 test vector
        self.assertEqual(
            compute_accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
        )
        key = parse_upgrade_headers({
            "Upgrade": "websocket",
            "Connection": "keep-alive, Upgrade",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            "Sec-WebSocket-Version": "13",
        })
        self.assertEqual(key, "dGhlIHNhbXBsZSBub25jZQ==")
        with self.assertRaises(WebSocketProtocolError):
            parse_upgrade_headers({"Upgrade": "h2c", "Connection": "Upgrade"})
        # Missing Sec-WebSocket-Version must be rejected per RFC 6455.
        with self.assertRaises(WebSocketProtocolError):
            parse_upgrade_headers({
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            })

    def test_rejects_unmasked_and_oversized_client_frames(self):
        a, b = socket.socketpair()
        try:
            server_ws = WebSocketConnection(b, require_masked=True, max_frame_bytes=64)
            # Unmasked client frame must be rejected.
            a.sendall(encode_frame(OPCODE_TEXT, b"hello", mask=False))
            with self.assertRaises(WebSocketProtocolError):
                server_ws.recv_frame()
        finally:
            a.close()
            b.close()

        a, b = socket.socketpair()
        try:
            server_ws = WebSocketConnection(b, require_masked=True, max_frame_bytes=16)
            a.sendall(encode_frame(OPCODE_BINARY, b"x" * 32, mask=True))
            with self.assertRaises(WebSocketProtocolError):
                server_ws.recv_frame()
        finally:
            a.close()
            b.close()

        # Interleaved non-continuation data frame during fragmentation must raise 1002.
        a, b = socket.socketpair()
        try:
            server_ws = WebSocketConnection(b, require_masked=True, max_frame_bytes=64)
            # First fragment: FIN=0, opcode=TEXT, masked, len=3, payload="abc"
            a.sendall(bytes([0x01, 0x83, 0, 0, 0, 0]) + b"abc")
            # Interleaved full TEXT frame: FIN=1, opcode=TEXT
            a.sendall(encode_frame(OPCODE_TEXT, b"interrupt", mask=True))
            with self.assertRaises(WebSocketProtocolError):
                server_ws.recv_frame()
        finally:
            a.close()
            b.close()

    def test_audio_prefix_codec(self):
        raw = encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\xaa\xbb")
        direction, payload = decode_audio_frame(raw)
        self.assertEqual(direction, AUDIO_PREFIX_UPLINK)
        self.assertEqual(payload, b"\xaa\xbb")
        with self.assertRaises(ValueError):
            decode_audio_frame(b"\x99\x00")


class GadgetHubIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.token = "gadget-secret-tok"
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(self.config.devices)
        self.orchestrator = JarvisOrchestrator(self.config, self.executor, create_brain("mock"))
        self.hub = GadgetHub(
            self.orchestrator,
            urgent_push_agents={"pager-agent"},
            audio_handler=lambda gadget, chunk: b"echo:" + chunk,
        )
        self.server = create_server(
            self.orchestrator,
            host="127.0.0.1",
            port=0,
            api_token=self.token,
            executor_name="mock",
            gadget_hub=self.hub,
        )
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_ws_requires_bearer_token(self):
        # HTTP /v1/gadgets requires token.
        self.assertEqual(_http_json("GET", f"{self.base}/v1/gadgets")[0], 401)
        self.assertEqual(_http_json("POST", f"{self.base}/v1/devices/x/push", {"source_agent": "a", "speak_text": "hi"})[0], 401)
        # WS upgrade without token is rejected with 401.
        with self.assertRaises(WebSocketError) as ctx:
            connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws")
        self.assertIn("401", str(ctx.exception))

    def test_full_ws_lifecycle_audio_barge_in_and_telemetry(self):
        ws = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        try:
            ws.send_text(json.dumps(_sample_hello("desk-01")))
            op, payload = ws.recv_frame()
            self.assertEqual(op, OPCODE_TEXT)
            welcome = json.loads(payload.decode("utf-8"))
            self.assertEqual(welcome["type"], "welcome")
            self.assertEqual(welcome["accepted_codec"], "opus")

            # Ping / pong
            ws.send_text(json.dumps({"type": "ping", "ts": 12345}))
            op, payload = ws.recv_frame()
            self.assertEqual(json.loads(payload.decode("utf-8")), {"v": 1, "type": "pong", "ts": 12345})

            # Wake -> avatar listening
            ws.send_text(json.dumps({"type": "wake_detected", "session_id": "s1", "turn_id": "t1"}))
            op, payload = ws.recv_frame()
            self.assertEqual(json.loads(payload.decode("utf-8"))["state"], "listening")

            # Binary audio 0x01 uplink -> 0x02 downlink echo
            ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"pcm16"))
            op, payload = ws.recv_frame()
            self.assertEqual(op, OPCODE_BINARY)
            direction, echoed = decode_audio_frame(payload)
            self.assertEqual(direction, AUDIO_PREFIX_DOWNLINK)
            self.assertEqual(echoed, b"echo:pcm16")

            # Barge-in -> immediate tts_stop + avatar listening
            ws.send_text(json.dumps({"type": "barge_in", "session_id": "s1", "turn_id": "t1"}))
            op1, p1 = ws.recv_frame()
            op2, p2 = ws.recv_frame()
            self.assertEqual(json.loads(p1.decode("utf-8"))["type"], "tts_stop")
            self.assertEqual(json.loads(p2.decode("utf-8"))["type"], "avatar_state")

            # Camera disabled device rejects vision_frame
            ws.send_text(json.dumps({"type": "vision_frame", "trigger": "user_ask", "data_b64": "AA=="}))
            _, verr = ws.recv_frame()
            self.assertEqual(json.loads(verr.decode("utf-8"))["error"], "camera_disabled")

            # Telemetry visible via GET /v1/gadgets without any token leak
            ws.send_text(json.dumps({"type": "device_telemetry", "battery_pct": 88, "temp_c": 31.5, "charging": True, "uptime_s": 120}))
            deadline = time.monotonic() + 2.0
            dev = {}
            while time.monotonic() < deadline:
                dev = _wait_for_device(self.base, self.headers, "desk-01")
                if dev.get("telemetry", {}).get("battery_pct") == 88:
                    break
                time.sleep(0.05)
            self.assertEqual(dev["telemetry"]["temp_c"], 31.5)
            self.assertEqual(dev["barge_in_count"], 1)
            self.assertEqual(dev["uplink_audio_frames"], 1)
            self.assertNotIn(self.token, json.dumps(dev))
        finally:
            ws.close()

    def test_proactive_push_dnd_and_urgent_allowlist(self):
        # Offline device -> 404
        st, body = _http_json(
            "POST",
            f"{self.base}/v1/devices/missing/push",
            {"source_agent": "workflow", "speak_text": "done"},
            headers=self.headers,
        )
        self.assertEqual(st, 404)

        ws = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        try:
            ws.send_text(json.dumps(_sample_hello("desk-push", screen=True)))
            ws.recv_frame()  # welcome
            _wait_for_device(self.base, self.headers, "desk-push")

            # Normal push with audio
            audio_raw = b"\x01\x02\x03"
            st, res = _http_json(
                "POST",
                f"{self.base}/v1/devices/desk-push/push",
                {
                    "source_agent": "workflow",
                    "priority": "normal",
                    "speak_text": "task done",
                    "audio_b64": base64.b64encode(audio_raw).decode("ascii"),
                    "card": {"card_id": "c1", "kind": "info", "title": "Done", "body": "ok"},
                },
                headers=self.headers,
            )
            self.assertEqual(st, 200)
            self.assertTrue(res["spoken"])
            _, p_json = ws.recv_frame()
            self.assertEqual(json.loads(p_json.decode("utf-8"))["type"], "proactive_push")
            op_bin, p_bin = ws.recv_frame()
            self.assertEqual(op_bin, OPCODE_BINARY)
            self.assertEqual(decode_audio_frame(p_bin), (AUDIO_PREFIX_DOWNLINK, audio_raw))

            # Enable DND -> normal push with respect_dnd=True is suppressed silently to ui_card.
            st, dnd = _http_json("POST", f"{self.base}/v1/devices/desk-push/dnd", {"dnd_active": True}, headers=self.headers)
            self.assertEqual(st, 200)
            self.assertTrue(dnd["dnd_active"])

            st, res_dnd = _http_json(
                "POST",
                f"{self.base}/v1/devices/desk-push/push",
                {
                    "source_agent": "workflow",
                    "priority": "normal",
                    "respect_dnd": True,
                    "speak_text": "quiet update",
                    "card": {"card_id": "c2", "kind": "info", "title": "Quiet", "body": "silent"},
                },
                headers=self.headers,
            )
            self.assertEqual(st, 200)
            self.assertFalse(res_dnd["spoken"])
            self.assertTrue(res_dnd["suppressed_by_dnd"])
            self.assertTrue(res_dnd["card_sent"])
            _, card_raw = ws.recv_frame()
            self.assertEqual(json.loads(card_raw.decode("utf-8"))["type"], "ui_card")

            # Unauthorized urgent push -> 403
            st, res_403 = _http_json(
                "POST",
                f"{self.base}/v1/devices/desk-push/push",
                {"source_agent": "random-agent", "priority": "urgent", "speak_text": "wake up"},
                headers=self.headers,
            )
            self.assertEqual(st, 403)
            self.assertEqual(res_403["error"], "urgent_push_forbidden")

            # Invalid audio_b64 must return 400 BEFORE sending any frame.
            st, bad_audio = _http_json(
                "POST",
                f"{self.base}/v1/devices/desk-push/push",
                {"source_agent": "workflow", "speak_text": "nope", "audio_b64": "!!!NOT_BASE64!!!"},
                headers=self.headers,
            )
            self.assertEqual(st, 400)
            self.assertEqual(bad_audio["error"], "invalid_audio_b64")

            # Invalid card.ttl_s must return 400 instead of 503.
            st, bad_ttl = _http_json(
                "POST",
                f"{self.base}/v1/devices/desk-push/push",
                {"source_agent": "workflow", "card": {"title": "bad", "body": "x", "ttl_s": "not-an-int"}},
                headers=self.headers,
            )
            self.assertEqual(st, 400)
            self.assertEqual(bad_ttl["error"], "invalid_push_request")

            # Unauthorized respect_dnd=False attempt while DND is active must return 403.
            st, res_dnd_bypass = _http_json(
                "POST",
                f"{self.base}/v1/devices/desk-push/push",
                {"source_agent": "untrusted-agent", "priority": "normal", "respect_dnd": False, "speak_text": "wake"},
                headers=self.headers,
            )
            self.assertEqual(st, 403)
            self.assertEqual(res_dnd_bypass["error"], "urgent_push_forbidden")

            # Allowlisted urgent push breaks through DND.
            st, res_urgent = _http_json(
                "POST",
                f"{self.base}/v1/devices/desk-push/push",
                {"source_agent": "pager-agent", "priority": "urgent", "speak_text": "critical alert"},
                headers=self.headers,
            )
            self.assertEqual(st, 200)
            self.assertTrue(res_urgent["spoken"])
            self.assertFalse(res_urgent["suppressed_by_dnd"])
            _, urgent_raw = ws.recv_frame()
            self.assertEqual(json.loads(urgent_raw.decode("utf-8"))["priority"], "urgent")
        finally:
            ws.close()

        # Reconnecting must preserve persisted DND state.
        ws2 = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        try:
            ws2.send_text(json.dumps(_sample_hello("desk-push", screen=True)))
            _, w2_raw = ws2.recv_frame()
            self.assertTrue(json.loads(w2_raw.decode("utf-8"))["dnd_active"])
        finally:
            ws2.close()

    def test_tier2_confirm_card_and_ui_action_strict_boolean(self):
        ws = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        try:
            ws.send_text(json.dumps(_sample_hello("desk-confirm", screen=True)))
            ws.recv_frame()  # welcome
            _wait_for_device(self.base, self.headers, "desk-confirm")

            t2 = self.orchestrator.execute_action(
                actor="brain:mock",
                action="ha.control",
                params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
            )
            self.assertTrue(t2["pending_confirm"])

            card_res = self.hub.send_tier2_confirm_card(
                "desk-confirm",
                card_id="card-t2",
                confirm_id=t2["confirm_id"],
                title="Confirm heater",
                body="Confirm within 60s",
            )
            self.assertTrue(card_res["ok"])
            _, card_raw = ws.recv_frame()
            self.assertEqual(json.loads(card_raw.decode("utf-8"))["kind"], "confirm_tier2")

            # Non-boolean approve is rejected without consuming confirmation.
            ws.send_text(json.dumps({
                "type": "ui_action",
                "card_id": "card-t2",
                "action": "tier2_confirm",
                "confirm_id": t2["confirm_id"],
                "approve": "true",
                "code": t2["code"],
            }))
            _, err_raw = ws.recv_frame()
            self.assertEqual(json.loads(err_raw.decode("utf-8"))["error"], "approve_must_be_boolean")
            self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "off")

            # Strict boolean approve=True + valid code executes action.
            ws.send_text(json.dumps({
                "type": "ui_action",
                "card_id": "card-t2",
                "action": "tier2_confirm",
                "confirm_id": t2["confirm_id"],
                "approve": True,
                "code": t2["code"],
            }))
            _, ok_raw = ws.recv_frame()
            ok_card = json.loads(ok_raw.decode("utf-8"))
            self.assertEqual(ok_card["type"], "ui_card")
            self.assertIn("已执行", ok_card["title"])
            self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "on")
        finally:
            ws.close()


if __name__ == "__main__":
    unittest.main()
