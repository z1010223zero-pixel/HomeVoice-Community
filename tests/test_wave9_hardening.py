import asyncio
import base64
import gzip
import importlib.util
import json
import os
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from collections import deque
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from homevoice.alerts import WebhookAlertSender, _default_transport
from homevoice.brains.doubao_realtime import (
    COMPRESS_GZIP,
    FLAG_WITH_EVENT,
    HEADER_SIZE_WORDS,
    MSG_FULL_SERVER_RESPONSE,
    PROTOCOL_VERSION,
    SERIAL_JSON,
    DoubaoRealtimeBrain,
    DoubaoRealtimeConfig,
    decode_realtime_frame,
)
from homevoice.brains.openai_compat import OpenAICompatibleBrain, _default_http_post
from homevoice.executors import HomeAssistantExecutor, MockHomeExecutor
from homevoice.gadget_hub import (
    AUDIO_PREFIX_UPLINK,
    GadgetHub,
    GadgetRealtimeBridge,
    WebSocketError,
    WebSocketProtocolError,
    connect_websocket,
    encode_audio_frame,
)
from homevoice.gadget_hub.hub import ConnectedGadget
from homevoice.gadget_hub.protocol import AudioSpec, GadgetCapabilities, GadgetHello
from homevoice.gadget_hub.realtime_bridge import _BridgeSession
from homevoice.gadget_hub.ws_transport import OPCODE_BINARY
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import AuditLog, JarvisConfig, PolicyConfig, Tier, load_jarvis_config
from tools.doctor import run_doctor


def _http_raw(method: str, url: str, *, payload: dict | None = None, headers: dict[str, str] | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, dict(exc.headers), exc.read().decode("utf-8")


def _load_linux_gadget_protocol():
    path = Path("clients/linux-gadget/protocol.py")
    spec = importlib.util.spec_from_file_location("linux_gadget_protocol_w9", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _hello(device_id: str, room: str = "desk") -> dict:
    return {
        "v": 1,
        "type": "hello",
        "device_id": device_id,
        "device_type": "linux_daemon",
        "room": room,
        "fw_version": "0.1",
        "audio": {"codec": "pcm_s16le", "sample_rate": 16000, "channels": 1, "frame_ms": 20},
        "capabilities": {
            "audio_in": True,
            "audio_out": True,
            "hardware_aec": False,
            "screen": True,
            "camera": False,
            "ir_blaster": False,
            "local_mcp_tools": [],
            "proactive_push": True,
            "battery_monitor": True,
        },
    }


class Wave9HardeningTests(unittest.TestCase):
    def test_url_scheme_validation_and_redirect_blocking(self):
        cfg = load_jarvis_config(Path("examples/jarvis.example.json"))
        for bad_url in ("file:///etc/passwd", "ftp://example.invalid", "http://"):
            with self.assertRaises(ValueError):
                HomeAssistantExecutor(bad_url, "tok", cfg.devices)
            with self.assertRaises(ValueError):
                OpenAICompatibleBrain("openai", api_key="k", base_url=bad_url)

        called = []
        sender = WebhookAlertSender("https://", transport=lambda *a: called.append(a) or (200, ""))
        self.assertFalse(sender({"confirm_id": "1"}))
        self.assertEqual(called, [])

        # doctor.py rejects invalid HA_URL without leaking its value.
        raw = json.loads(Path("examples/jarvis.example.json").read_text(encoding="utf-8"))
        raw["policy"]["allow_inline_demo_confirm"] = False
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            strict = Path(tmp) / "strict.json"
            strict.write_text(json.dumps(raw), encoding="utf-8")
            bad_ha = "file:///secret-ha-path"
            rep = run_doctor(
                {
                    "HOMEVOICE_EXECUTOR": "homeassistant",
                    "HA_URL": bad_ha,
                    "HA_TOKEN": "ha-tok",
                    "HOMEVOICE_API_TOKEN": "api-tok",
                    "HOMEVOICE_ALERT_WEBHOOK_URL": "https://example.invalid/hook",
                },
                strict,
            )
            self.assertFalse(rep["ok"])
            self.assertNotIn(bad_ha, json.dumps(rep))

    def test_gzip_decompression_bomb_rejected(self):
        huge = gzip.compress(b"A" * (5 * 1024 * 1024))
        header = bytes([
            (PROTOCOL_VERSION << 4) | HEADER_SIZE_WORDS,
            (MSG_FULL_SERVER_RESPONSE << 4) | FLAG_WITH_EVENT,
            (SERIAL_JSON << 4) | COMPRESS_GZIP,
            0x00,
        ])
        frame = b"".join([header, struct.pack(">I", 100), struct.pack(">I", len(huge)), huge])
        with self.assertRaises(ValueError):
            decode_realtime_frame(frame)

    def test_confirm_rate_limit_and_bounded_turn_cache(self):
        raw = load_jarvis_config(Path("examples/jarvis.example.json"))
        tight = PolicyConfig(
            read_entities=raw.policy.read_entities,
            safe_control_entities=raw.policy.safe_control_entities,
            confirm_required_entities=raw.policy.confirm_required_entities,
            protected_entities=raw.policy.protected_entities,
            ac_temp_min=raw.policy.ac_temp_min,
            ac_temp_max=raw.policy.ac_temp_max,
            rate_limit_per_min=2,
            allow_inline_demo_confirm=True,
        )
        orch = JarvisOrchestrator(
            JarvisConfig(devices=raw.devices, policy=tight, brain=raw.brain),
            MockHomeExecutor(raw.devices),
            DoubaoRealtimeBrain(),
        )
        self.assertEqual(orch.confirm_action("c1", approve=True, code="000000")["status"], 400)
        self.assertEqual(orch.confirm_action("c1", approve=True, code="000000")["status"], 400)
        self.assertEqual(orch.confirm_action("c1", approve=True, code="000000")["status"], 429)

        orch._max_turn_cache = 2
        for i in range(4):
            orch.handle_text("你好", session_id="s", turn_id=f"t{i}")
        self.assertEqual(len(orch._turn_cache), 2)

    def test_console_headers_csrf_origin_and_push_spoof_and_audio_chunking(self):
        lgp = _load_linux_gadget_protocol()
        cfg = load_jarvis_config(Path("examples/jarvis.example.json"))
        orch = JarvisOrchestrator(cfg, MockHomeExecutor(cfg.devices), DoubaoRealtimeBrain())
        # Unauthenticated loopback server to verify CSRF Origin defense.
        server = create_server(orch, host="127.0.0.1", port=0, api_token="", executor_name="mock")
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            st, hdrs, _ = _http_raw("GET", f"{base}/")
            self.assertEqual(st, 200)
            lower = {k.lower(): v for k, v in hdrs.items()}
            self.assertEqual(lower.get("x-frame-options"), "DENY")
            self.assertEqual(lower.get("x-content-type-options"), "nosniff")
            self.assertIn("content-security-policy", lower)

            # Cross-origin POST blocked in unauthenticated mode.
            st_evil, _, _ = _http_raw(
                "POST", f"{base}/v1/chat", payload={"text": "打开客厅灯"},
                headers={"Origin": "https://evil.example"},
            )
            self.assertEqual(st_evil, 403)

            # Loopback Origin allowed.
            st_ok, _, _ = _http_raw(
                "POST", f"{base}/v1/chat", payload={"text": "打开客厅灯"},
                headers={"Origin": f"http://127.0.0.1:{port}"},
            )
            self.assertEqual(st_ok, 200)

            # Unknown POST route returns 404 even before body parsing.
            st_404, _, _ = _http_raw("POST", f"{base}/v1/does-not-exist", payload={"x": 1})
            self.assertEqual(st_404, 404)

            # CRLF header/path injection rejected in WS client.
            with self.assertRaises(WebSocketProtocolError):
                connect_websocket("127.0.0.1", port, "/v1/gadget/ws\r\nX-Evil: 1")
            with self.assertRaises(WebSocketProtocolError):
                connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"X-Test": "a\r\nb"})

            # Connect linux-gadget protocol client: verify push card spoofing blocked, audio chunked to 641B,
            # and non-scalar telemetry filtered out.
            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws")
            try:
                client = lgp.Gadget()
                ws.send_text(json.dumps(_hello("w9-dev")))
                _, raw_w = ws.recv_frame()
                client.receive(raw_w.decode("utf-8"))

                # confirm_tier2 card spoofing rejected 400 (case-insensitive).
                st_spoof, _, _ = _http_raw(
                    "POST", f"{base}/v1/devices/w9-dev/push",
                    payload={
                        "source_agent": "evil",
                        "card": {"card_id": "c1", "kind": "Confirm_Tier2", "title": "fake", "actions": [{"id": "approve"}]},
                    },
                )
                self.assertEqual(st_spoof, 400)

                # Unauthenticated WS upgrade rejects cross-origin CSWSH.
                for ws_path in ("/v1/gadget/ws", "/v1/open-xiaoai/ws", "/v1/xiaozhi/ws"):
                    with self.assertRaises(WebSocketError) as ws_ctx:
                        connect_websocket("127.0.0.1", port, ws_path, headers={"Origin": "https://evil.example"})
                    self.assertIn("403", str(ws_ctx.exception))

                # Non-scalar and non-finite telemetry rejected cleanly.
                ws.send_text(json.dumps({
                    "v": 1,
                    "type": "device_telemetry",
                    "battery_pct": {"nested": "bad"},
                    "uptime_s": float("nan"),
                    "temp_c": 25.5,
                }))
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    devs = [d for d in server.gadget_hub.list_devices() if d["device_id"] == "w9-dev"]
                    if devs and devs[0]["telemetry"].get("temp_c") == 25.5:
                        break
                    time.sleep(0.02)
                dev = next(d for d in server.gadget_hub.list_devices() if d["device_id"] == "w9-dev")
                self.assertNotIn("battery_pct", dev["telemetry"])
                self.assertNotIn("uptime_s", dev["telemetry"])

                # 1400B audio_b64 => 3 exact 641B frames (last zero-padded).
                pcm_1400 = b"\x01\x02" * 700
                st_p, _, _ = _http_raw(
                    "POST", f"{base}/v1/devices/w9-dev/push",
                    payload={"source_agent": "wf", "audio_b64": base64.b64encode(pcm_1400).decode("ascii")},
                )
                self.assertEqual(st_p, 200)
                _, raw_push = ws.recv_frame()
                client.receive(raw_push.decode("utf-8"))
                chunks = []
                for _ in range(3):
                    op, b = ws.recv_frame()
                    self.assertEqual(op, OPCODE_BINARY)
                    self.assertEqual(len(b), 641)
                    client.receive(b)
                    chunks.append(b[1:])
                self.assertEqual(chunks[0], b"\x01\x02" * 320)
                self.assertEqual(chunks[1], b"\x01\x02" * 320)
                self.assertEqual(chunks[2], (b"\x01\x02" * 60) + (b"\x00" * 520))
            finally:
                ws.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_realtime_bridge_halts_after_error_until_rewake(self):
        cfg = load_jarvis_config(Path("examples/jarvis.example.json"))
        orch = JarvisOrchestrator(
            cfg,
            MockHomeExecutor(cfg.devices),
            DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="demo", access_token="demo")),
        )
        attempts = {"n": 0}
        first_failed = threading.Event()
        second_started = threading.Event()

        class FlakyWS:
            async def send(self, _data) -> None:
                pass

            async def recv(self):
                await asyncio.sleep(30)
                return None

        @asynccontextmanager
        async def flaky_connector(_url, _headers):
            attempts["n"] += 1
            if attempts["n"] == 1:
                first_failed.set()
                raise RuntimeError("auth failed")
            second_started.set()
            yield FlakyWS()

        bridge = GadgetRealtimeBridge(orch, connector=flaky_connector)
        hub = GadgetHub(orch, realtime_bridge=bridge)
        token = "halt-tok"
        server = create_server(orch, host="127.0.0.1", port=0, api_token=token, gadget_hub=hub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
            try:
                ws.send_text(json.dumps(_hello("halt-1")))
                ws.recv_frame()  # welcome
                ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x00" * 640))
                self.assertTrue(first_failed.wait(timeout=2.0))
                # Consume error + idle frames so halt state is guaranteed recorded.
                for _ in range(2):
                    ws.recv_frame()
                # Subsequent continuous audio MUST NOT reconnect.
                for _ in range(5):
                    ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x00" * 640))
                time.sleep(0.1)
                self.assertEqual(attempts["n"], 1)

                # Explicit wake_detected clears halt and allows reconnect.
                ws.send_text(json.dumps({"v": 1, "type": "wake_detected", "session_id": "s2", "turn_id": "t2"}))
                ws.recv_frame()  # listening
                self.assertTrue(second_started.wait(timeout=2.0))
                self.assertEqual(attempts["n"], 2)
            finally:
                ws.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_wave10_redirect_audit_chmod_gzip_strict_and_barge_in_suppression(self):
        # 1. Real loopback HTTP 302 redirect is blocked without forwarding Authorization.
        seen_paths: list[str] = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):  # noqa: N802
                seen_paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/target")
                self.end_headers()

            def do_POST(self):  # noqa: N802
                seen_paths.append(self.path)
                # Closing with unread request bytes can reset the socket before the 302 arrives.
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_response(302)
                self.send_header("Location", "/target")
                self.end_headers()

        r_srv = HTTPServer(("127.0.0.1", 0), RedirectHandler)
        r_port = r_srv.server_address[1]
        r_thread = threading.Thread(target=r_srv.serve_forever, daemon=True)
        r_thread.start()
        try:
            r_base = f"http://127.0.0.1:{r_port}"
            status, _ = _default_transport(f"{r_base}/hook", {"ok": True}, {"Authorization": "Bearer secret"}, 2.0)
            self.assertEqual(status, 302)
            with self.assertRaises(RuntimeError):
                _default_http_post(f"{r_base}/chat", {"a": 1}, {"Authorization": "Bearer secret"}, 2.0)
            cfg = load_jarvis_config(Path("examples/jarvis.example.json"))
            ha_exec = HomeAssistantExecutor(r_base, "ha-secret", cfg.devices, timeout_sec=2.0)
            self.assertIsNone(ha_exec.get_state("light.living_room_main"))
            self.assertNotIn("/target", seen_paths)
        finally:
            r_srv.shutdown()
            r_srv.server_close()
            r_thread.join(timeout=3)

        # 2. Pre-existing 0o644 audit file is tightened to 0o600 atomically on POSIX.
        if os.name == "posix":
            with tempfile.TemporaryDirectory() as tmp:
                audit_path = Path(tmp) / "audit.jsonl"
                audit_path.write_text("", encoding="utf-8")
                os.chmod(audit_path, 0o644)
                log = AuditLog(audit_path)
                log.append(actor="t", action="a", tier=Tier.TIER_0_READ, outcome="ok", reason="r")
                self.assertEqual(os.stat(audit_path).st_mode & 0o777, 0o600)

        # 3. Truncated and multi-member gzip payloads are rejected.
        def _wrap_gz(gz_bytes: bytes) -> bytes:
            header = bytes([
                (PROTOCOL_VERSION << 4) | HEADER_SIZE_WORDS,
                (MSG_FULL_SERVER_RESPONSE << 4) | FLAG_WITH_EVENT,
                (SERIAL_JSON << 4) | COMPRESS_GZIP,
                0x00,
            ])
            return b"".join([header, struct.pack(">I", 100), struct.pack(">I", len(gz_bytes)), gz_bytes])

        full_gz = gzip.compress(b'{"ok":true}')
        with self.assertRaises(ValueError):
            decode_realtime_frame(_wrap_gz(full_gz[:-4]))
        with self.assertRaises(ValueError):
            decode_realtime_frame(_wrap_gz(full_gz + full_gz))

        # 4. suppressed_after_barge_in drops stale audio and speaking state until flush_tail.
        class _FakeConn:
            closed = False

            def __init__(self):
                self.json_msgs: list[dict] = []
                self.audio_msgs: list[bytes] = []

            def send_text(self, text: str) -> None:
                self.json_msgs.append(json.loads(text))

            def send_binary(self, data: bytes) -> None:
                self.audio_msgs.append(data)

        cfg = load_jarvis_config(Path("examples/jarvis.example.json"))
        orch = JarvisOrchestrator(cfg, MockHomeExecutor(cfg.devices), DoubaoRealtimeBrain())
        bridge = GadgetRealtimeBridge(orch)
        conn = _FakeConn()
        gadget = ConnectedGadget(
            hello=GadgetHello(
                device_id="b-1",
                device_type="linux_daemon",
                room="desk",
                audio=AudioSpec(codec="pcm_s16le", sample_rate=16000, channels=1, frame_ms=20),
                capabilities=GadgetCapabilities(),
                fw_version="0.1",
            ),
            conn=conn,  # type: ignore[arg-type]
        )
        loop = asyncio.new_event_loop()
        try:
            sess = _BridgeSession(
                gadget=gadget,
                queue=asyncio.Queue(),
                barge_in_event=asyncio.Event(),
                pending_uplink=deque(),
                suppressed_after_barge_in=True,
            )
            bridge._handle_normalized_event(
                sess,
                {"audio": b"\x01\x02" * 320, "audio_rate": 16000, "next_state": "speaking",
                 "flush_tail": False, "interrupted": False, "error": None, "tool_blocked": None},
                640,
            )
            self.assertEqual(conn.audio_msgs, [])
            self.assertEqual(conn.json_msgs, [])
            bridge._handle_normalized_event(
                sess,
                {"audio": None, "audio_rate": None, "next_state": "listening",
                 "flush_tail": True, "interrupted": False, "error": None, "tool_blocked": None},
                640,
            )
            self.assertFalse(sess.suppressed_after_barge_in)
            self.assertEqual(conn.json_msgs[-1]["state"], "listening")
        finally:
            loop.close()


if __name__ == "__main__":
    unittest.main()
