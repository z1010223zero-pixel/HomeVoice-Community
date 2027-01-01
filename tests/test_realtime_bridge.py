import asyncio
import base64
import importlib.util
import json
import os
import struct
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

from homevoice.alerts import AuxiliaryAlertSender, CompositeAlertSender
from homevoice.brains.doubao_realtime import (
    COMPRESS_NONE,
    EVENT_CHAT_TTS_CANCEL,
    EVENT_START_SESSION,
    EVENT_TASK_REQUEST,
    EVENT_TOOL_RESULT,
    FLAG_WITH_EVENT,
    HEADER_SIZE_WORDS,
    MSG_AUDIO_ONLY_RESPONSE,
    MSG_ERROR_RESPONSE,
    MSG_FULL_SERVER_RESPONSE,
    PROTOCOL_VERSION,
    SERIAL_JSON,
    SERIAL_NONE,
    DoubaoRealtimeBrain,
    DoubaoRealtimeConfig,
    decode_realtime_frame,
)
from homevoice.brains.gemini_live import GeminiLiveBrain, GeminiLiveConfig
from homevoice.executors import MockHomeExecutor
from homevoice.gadget_hub import (
    AUDIO_PREFIX_UPLINK,
    ConnectedGadget,
    GadgetHub,
    GadgetRealtimeBridge,
    connect_websocket,
    encode_audio_frame,
    resample_pcm16_mono,
)
from homevoice.gadget_hub.protocol import AudioSpec, GadgetCapabilities, GadgetHello
from homevoice.gadget_hub.realtime_bridge import extract_realtime_event, pcm_frame_bytes
from homevoice.gadget_hub.ws_transport import OPCODE_BINARY, OPCODE_TEXT
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import BrainConfig, JarvisConfig, PolicyConfig, load_jarvis_config


def _load_linux_gadget_protocol():
    path = Path("clients/linux-gadget/protocol.py")
    spec = importlib.util.spec_from_file_location("linux_gadget_protocol", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _encode_server_frame(msg_type: int, event_id: int, payload: bytes, *, is_audio: bool = False) -> bytes:
    serialization = SERIAL_NONE if is_audio else SERIAL_JSON
    header = bytes([
        (PROTOCOL_VERSION << 4) | HEADER_SIZE_WORDS,
        (msg_type << 4) | FLAG_WITH_EVENT,
        (serialization << 4) | COMPRESS_NONE,
        0x00,
    ])
    return b"".join([header, struct.pack(">I", event_id), struct.pack(">I", len(payload)), payload])


def _http_get(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read().decode("utf-8")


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


class _DummyConn:
    def __init__(self, *, closed: bool = False):
        self.closed = closed
        self.sent_json: list[dict] = []
        self.sent_audio: list[bytes] = []

    def send_text(self, text: str) -> None:
        self.sent_json.append(json.loads(text))

    def send_binary(self, data: bytes) -> None:
        self.sent_audio.append(data)

    def close(self) -> None:
        self.closed = True


class _DummyGadget:
    def __init__(
        self,
        codec: str = "pcm_s16le",
        sample_rate: int = 16000,
        channels: int = 1,
        frame_ms: int = 20,
        *,
        device_id: str = "d1",
        closed: bool = False,
    ):
        self.hello = GadgetHello(
            device_id=device_id,
            device_type="linux_daemon",
            room="desk",
            fw_version="0.1",
            audio=AudioSpec(codec=codec, sample_rate=sample_rate, channels=channels, frame_ms=frame_ms),
            capabilities=GadgetCapabilities(),
        )
        self.conn = _DummyConn(closed=closed)


def _android_hello(device_id: str, room: str = "desk", *, screen: bool = True) -> dict:
    return {
        "v": 1,
        "type": "hello",
        "device_id": device_id,
        "device_type": "android_kiosk",
        "room": room,
        "fw_version": "0.1",
        "audio": {"codec": "pcm_s16le", "sample_rate": 16000, "channels": 1, "frame_ms": 20},
        "capabilities": {
            "audio_in": True,
            "audio_out": True,
            "hardware_aec": True,
            "screen": screen,
            "camera": False,
            "ir_blaster": False,
            "local_mcp_tools": [],
            "proactive_push": True,
            "battery_monitor": True,
        },
    }


def _wait_online(hub: GadgetHub, device_id: str, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(d["device_id"] == device_id for d in hub.list_devices()):
            return
        time.sleep(0.02)
    raise AssertionError(f"device {device_id} did not come online")


class RealtimeBridgeTests(unittest.TestCase):
    def test_disconnect_during_uplink_reaps_session_before_bridge_shutdown(self):
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        brain = DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="demo", access_token="demo"))
        orch = JarvisOrchestrator(config, MockHomeExecutor(config.devices), brain)
        uplink, receiving, released = threading.Event(), threading.Event(), threading.Event()

        class Upstream:
            async def send(self, data):
                if decode_realtime_frame(data)["event_id"] == EVENT_TASK_REQUEST:
                    uplink.set()

            async def recv(self):
                receiving.set()
                await asyncio.Event().wait()

        @asynccontextmanager
        async def connector(_url, _headers):
            try:
                yield Upstream()
            finally:
                released.set()

        bridge = GadgetRealtimeBridge(orch, connector=connector)
        hub = GadgetHub(orch, realtime_bridge=bridge)
        server = create_server(orch, host="127.0.0.1", port=0, api_token="demo", gadget_hub=hub)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        ws = connect_websocket("127.0.0.1", server.server_port, "/v1/gadget/ws",
                               headers={"Authorization": "Bearer demo"})
        self.addCleanup(ws.close)
        ws.send_text(json.dumps(_android_hello("mid-turn")))
        ws.recv_frame()
        ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x01" * 640))
        self.assertTrue(uplink.wait(3))
        self.assertTrue(receiving.wait(3))
        with bridge._lock:
            session = bridge._sessions["mid-turn"]
            loop, worker = bridge._loop, bridge._thread

        ws.close(code=1000)
        self.assertTrue(released.wait(3))

        async def check_workers():
            await asyncio.gather(session.task, return_exceptions=True)
            return asyncio.all_tasks() - {asyncio.current_task()}

        self.assertFalse(asyncio.run_coroutine_threadsafe(check_workers(), loop).result(timeout=3))
        self.assertTrue(session.task.cancelled())
        self.assertFalse(session.pending_uplink)
        self.assertFalse(session.drain_scheduled)
        self.assertFalse(bridge._sessions)
        self.assertFalse(bridge._halted_gadgets)
        self.assertEqual(hub.list_devices(), [])
        # The shared loop belongs to the bridge, not to an individual turn.
        bridge.close()
        self.assertFalse(worker.is_alive())
        self.assertTrue(loop.is_closed())

    def test_pcm_frame_bytes_resample_and_event_normalization(self):
        self.assertEqual(pcm_frame_bytes(_DummyGadget("pcm_s16le", 16000, 1, 20)), 640)
        self.assertEqual(pcm_frame_bytes(_DummyGadget("pcm_s16le", 11025, 1, 20)), 440)
        self.assertEqual(pcm_frame_bytes(_DummyGadget("opus", 16000, 1, 20)), 0)

        pcm_16k = struct.pack("<320h", *([1000] * 320))
        self.assertEqual(resample_pcm16_mono(pcm_16k, 16000, 16000), pcm_16k)

        # 24kHz -> 16kHz downsampling keeps exact 2:3 ratio and linear ramp.
        ramp_24k = struct.pack("<6h", 0, 1000, 2000, 3000, 4000, 5000)
        ramp_16k = struct.unpack("<4h", resample_pcm16_mono(ramp_24k, 24000, 16000))
        self.assertEqual(ramp_16k, (0, 1500, 3000, 4500))

        # 1-byte / odd trailing bytes are never left unaligned when resampling.
        self.assertEqual(resample_pcm16_mono(b"\x7f", 24000, 16000), b"")
        pcm_24k = struct.pack("<960h", *([1200] * 960))
        self.assertEqual(len(resample_pcm16_mono(pcm_24k + b"\x7f", 24000, 16000)), 1280)

        # Doubao EVENT_CHAT_TTS_CANCEL (359) must interrupt and discard, NOT flush_tail.
        cancelled = extract_realtime_event({"event_id": EVENT_CHAT_TTS_CANCEL, "payload": {}})
        self.assertTrue(cancelled["interrupted"])
        self.assertFalse(cancelled["flush_tail"])
        self.assertEqual(cancelled["next_state"], "listening")

        # Doubao error code normalization strips raw payload text.
        err = extract_realtime_event({"msg_type": MSG_ERROR_RESPONSE, "error_code": 4001, "payload": "secret"})
        self.assertEqual(err["error"], "doubao_error:4001")

    def test_doubao_realtime_bridge_e2e_resample_and_linux_gadget_interop(self):
        lgp = _load_linux_gadget_protocol()
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        executor = MockHomeExecutor(config.devices)
        brain = DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="demo", access_token="demo"))
        orchestrator = JarvisOrchestrator(config, executor, brain)

        tool_results_seen: dict[str, dict] = {}
        barge_in_seen = threading.Event()
        start_tools_seen: list[list] = []

        class FakeDoubaoWS:
            def __init__(self):
                self._out: asyncio.Queue[bytes | None] = asyncio.Queue()
                self._audio_triggered = False

            async def send(self, data: bytes) -> None:
                decoded = decode_realtime_frame(data)
                eid = decoded["event_id"]
                if eid == EVENT_START_SESSION:
                    start_tools_seen.append(decoded["payload"].get("dialog", {}).get("tools", []))
                elif eid == EVENT_TASK_REQUEST and not self._audio_triggered:
                    self._audio_triggered = True
                    t1_payload = json.dumps({
                        "state": "thinking",
                        "tool_calls": [{
                            "call_id": "call-t1",
                            "name": "home_control_device",
                            "arguments": {"entity_id": "light.living_room_main", "service": "turn_on"},
                        }],
                    }).encode("utf-8")
                    tx_payload = json.dumps({
                        "tool_calls": [{
                            "call_id": "call-tx",
                            "name": "home_control_device",
                            "arguments": {"entity_id": "lock.front_door", "service": "turn_on"},
                        }],
                    }).encode("utf-8")
                    await self._out.put(_encode_server_frame(MSG_FULL_SERVER_RESPONSE, 300, t1_payload))
                    await self._out.put(_encode_server_frame(MSG_FULL_SERVER_RESPONSE, 300, tx_payload))
                elif eid == EVENT_TOOL_RESULT:
                    body = decoded["payload"]
                    tool_results_seen[body["call_id"]] = body["result"]
                    if {"call-t1", "call-tx"}.issubset(tool_results_seen):
                        # Doubao defaults to 24kHz PCM: 1050 samples (2100 bytes) => 700 samples @ 16kHz (1400 bytes)
                        # => 2 full 640-byte frames + 120-byte tail padded to 640 on turn_complete (3 frames total).
                        pcm_24k = struct.pack("<1050h", *([800] * 1050))
                        await self._out.put(_encode_server_frame(MSG_AUDIO_ONLY_RESPONSE, 352, pcm_24k, is_audio=True))
                        end_payload = json.dumps({"turn_complete": True}).encode("utf-8")
                        await self._out.put(_encode_server_frame(MSG_FULL_SERVER_RESPONSE, 351, end_payload))
                elif eid == EVENT_CHAT_TTS_CANCEL:
                    barge_in_seen.set()

            async def recv(self) -> bytes | None:
                return await self._out.get()

        @asynccontextmanager
        async def fake_connector(_url, _headers):
            yield FakeDoubaoWS()

        bridge = GadgetRealtimeBridge(orchestrator, connector=fake_connector)
        hub = GadgetHub(orchestrator, realtime_bridge=bridge)
        token = "bridge-doubao-tok"
        server = create_server(orchestrator, host="127.0.0.1", port=0, api_token=token, gadget_hub=hub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            st, health = _http_json("GET", f"http://127.0.0.1:{port}/health")
            self.assertEqual(st, 200)
            self.assertTrue(health["realtime_bridge"])

            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
            try:
                client = lgp.Gadget()
                ws.send_text(lgp.hello("lg-rt-1", "desk"))
                _, raw_w = ws.recv_frame()
                self.assertEqual(client.receive(raw_w.decode("utf-8")), "welcome")

                ws.send_text(client.wake())
                _, raw_l = ws.recv_frame()
                self.assertEqual(client.receive(raw_l.decode("utf-8")), "avatar_state")
                self.assertEqual(client.state, "listening")

                ws.send_binary(lgp.pcm(1, b"\x00\x00" * 320))

                seen_events: list[str] = []
                audio_frames: list[bytes] = []
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    op, payload = ws.recv_frame()
                    if op == OPCODE_BINARY:
                        self.assertEqual(len(payload), 641)
                        client.receive(payload)
                        audio_frames.append(payload)
                        seen_events.append("audio")
                    elif op == OPCODE_TEXT:
                        text = payload.decode("utf-8")
                        evt = json.loads(text)
                        client.receive(text)
                        if evt["type"] == "avatar_state":
                            seen_events.append(f"state:{evt['state']}")
                            if evt["state"] == "listening" and len(audio_frames) == 3:
                                break
                self.assertEqual(len(audio_frames), 3)
                expected_sample = struct.pack("<h", 800)
                self.assertEqual(audio_frames[0][1:], expected_sample * 320)
                self.assertEqual(audio_frames[1][1:], expected_sample * 320)
                self.assertEqual(audio_frames[2][1:], (expected_sample * 60) + (b"\x00" * 520))
                self.assertTrue(start_tools_seen and start_tools_seen[0])

                # Critical invariant: avatar_state: speaking must precede first binary frame.
                first_audio_idx = seen_events.index("audio")
                self.assertIn("state:speaking", seen_events[:first_audio_idx])

                self.assertTrue(tool_results_seen["call-t1"]["ok"])
                self.assertEqual(executor.get_state("light.living_room_main")["state"], "on")
                self.assertFalse(tool_results_seen["call-tx"]["ok"])
                self.assertEqual(tool_results_seen["call-tx"]["tier"], "TIER_X_FORBIDDEN")
                self.assertEqual(executor.get_state("lock.front_door")["state"], "locked")
                denied_entries = [
                    e for e in orchestrator.audit.recent(50)
                    if e["actor"] == "gadget:lg-rt-1" and e["tier"] == "TIER_X_FORBIDDEN"
                ]
                self.assertTrue(denied_entries)

                ws.send_text(client.interrupt())
                got_tts_stop = False
                for _ in range(4):
                    _, raw_b = ws.recv_frame()
                    msg_b = json.loads(raw_b.decode("utf-8"))
                    if msg_b["type"] == "tts_stop":
                        got_tts_stop = True
                        break
                self.assertTrue(got_tts_stop)
                self.assertTrue(barge_in_seen.wait(timeout=2.0))
            finally:
                ws.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_gemini_live_bridge_resample_interrupt_and_tool_isolation(self):
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        executor = MockHomeExecutor(config.devices)
        brain = GeminiLiveBrain(GeminiLiveConfig(api_key="demo", allow_home_tools=False))
        orchestrator = JarvisOrchestrator(config, executor, brain)

        class FakeGeminiWS:
            def __init__(self):
                self._out: asyncio.Queue[str | None] = asyncio.Queue()
                self._triggered = False

            async def send(self, text: str) -> None:
                obj = json.loads(text)
                if "realtimeInput" in obj and not self._triggered:
                    self._triggered = True
                    await self._out.put(json.dumps({
                        "toolCall": {
                            "functionCalls": [{
                                "id": "gc-1",
                                "name": "home_control_device",
                                "args": {"entity_id": "light.living_room_main", "service": "turn_on"},
                            }]
                        }
                    }))
                    pcm_24k = struct.pack("<960h", *([600] * 960))
                    await self._out.put(json.dumps({
                        "serverContent": {
                            "modelTurn": {
                                "parts": [{
                                    "inlineData": {
                                        "mimeType": "audio/pcm;rate=24000",
                                        "data": base64.b64encode(pcm_24k).decode("ascii"),
                                    }
                                }]
                            }
                        }
                    }))
                    await self._out.put(json.dumps({"serverContent": {"interrupted": True}}))

            async def recv(self) -> str | None:
                return await self._out.get()

        @asynccontextmanager
        async def fake_connector(_url, _headers):
            yield FakeGeminiWS()

        bridge = GadgetRealtimeBridge(orchestrator, connector=fake_connector)
        hub = GadgetHub(orchestrator, realtime_bridge=bridge)
        token = "bridge-gemini-tok"
        server = create_server(orchestrator, host="127.0.0.1", port=0, api_token=token, gadget_hub=hub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
            try:
                ws.send_text(json.dumps(_android_hello("gem-1")))
                ws.recv_frame()  # welcome
                ws.send_text(json.dumps({"v": 1, "type": "wake_detected", "session_id": "sg1", "turn_id": "tg1"}))
                ws.recv_frame()  # listening
                ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x00\x00" * 320))

                audio_frames: list[bytes] = []
                saw_speaking_before_audio = False
                saw_tts_stop = False
                saw_listening_after_stop = False
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    op, payload = ws.recv_frame()
                    if op == OPCODE_BINARY:
                        self.assertEqual(len(payload), 641)
                        audio_frames.append(payload)
                    elif op == OPCODE_TEXT:
                        evt = json.loads(payload.decode("utf-8"))
                        if evt["type"] == "avatar_state" and evt["state"] == "speaking" and not audio_frames:
                            saw_speaking_before_audio = True
                        if evt["type"] == "tts_stop":
                            saw_tts_stop = True
                        elif saw_tts_stop and evt["type"] == "avatar_state" and evt["state"] == "listening":
                            saw_listening_after_stop = True
                            break

                self.assertTrue(saw_speaking_before_audio)
                self.assertEqual(len(audio_frames), 2)
                self.assertTrue(saw_tts_stop)
                self.assertTrue(saw_listening_after_stop)
                self.assertEqual(executor.get_state("light.living_room_main")["state"], "off")
                blocked = [
                    e for e in orchestrator.audit.recent(50)
                    if e["action"] == "gadget.realtime_tool" and e["outcome"] == "denied"
                ]
                self.assertEqual(len(blocked), 1)
            finally:
                ws.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_exception_redacts_secrets_and_stale_gadget_cannot_evict_reconnect(self):
        secret = "SUPER_SECRET_KEY_123"
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        executor = MockHomeExecutor(config.devices)
        brain = GeminiLiveBrain(GeminiLiveConfig(api_key=secret, allow_home_tools=False))
        orchestrator = JarvisOrchestrator(config, executor, brain)

        @asynccontextmanager
        async def failing_connector(_url, _headers):
            raise RuntimeError(f"handshake failed for wss://example/?key={secret}")
            yield  # pragma: no cover

        bridge = GadgetRealtimeBridge(orchestrator, connector=failing_connector)
        hub = GadgetHub(orchestrator, realtime_bridge=bridge)
        token = "redact-tok"
        server = create_server(orchestrator, host="127.0.0.1", port=0, api_token=token, gadget_hub=hub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
            try:
                ws.send_text(json.dumps(_android_hello("err-1")))
                ws.recv_frame()  # welcome
                ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x00\x00" * 320))
                _, raw = ws.recv_frame()
                err_msg = json.loads(raw.decode("utf-8"))
                self.assertEqual(err_msg["error"], "realtime_error")
                self.assertNotIn(secret, json.dumps(err_msg))
                self.assertEqual(err_msg["detail"], "RuntimeError")
            finally:
                ws.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

        audit_dump = json.dumps(orchestrator.audit.recent(50), ensure_ascii=False)
        self.assertNotIn(secret, audit_dump)

        # Stale/closed gadget must NEVER evict a newly reconnected live gadget with same device_id.
        started = threading.Event()

        class QuietWS:
            async def send(self, _data) -> None:
                started.set()

            async def recv(self):
                await asyncio.sleep(30)
                return None

        @asynccontextmanager
        async def quiet_connector(_url, _headers):
            yield QuietWS()

        orch2 = JarvisOrchestrator(config, MockHomeExecutor(config.devices), brain)
        bridge2 = GadgetRealtimeBridge(orch2, connector=quiet_connector)
        hub2 = GadgetHub(orch2, realtime_bridge=bridge2)
        try:
            g1 = ConnectedGadget(hello=_DummyGadget(device_id="same-id").hello, conn=_DummyConn(closed=False))
            g2 = ConnectedGadget(hello=_DummyGadget(device_id="same-id").hello, conn=_DummyConn(closed=False))
            hub2._devices["same-id"] = g1
            bridge2.on_audio(g1, b"\x00\x00" * 320)
            self.assertTrue(started.wait(timeout=2.0))
            with bridge2._lock:
                s1 = bridge2._sessions["same-id"]

            # Simulate g2 reconnecting and replacing g1 (g1 closed).
            hub2._devices["same-id"] = g2
            g1.conn.closed = True
            bridge2.on_audio(g2, b"\x00\x00" * 320)
            with bridge2._lock:
                s2 = bridge2._sessions["same-id"]
            self.assertIs(s2.gadget, g2)
            self.assertTrue(s1.closed)

            # Delayed frame from stale g1 must be ignored.
            bridge2.on_audio(g1, b"\x00\x00" * 320)
            bridge2.on_barge_in(g1)
            with bridge2._lock:
                active = bridge2._sessions["same-id"]
            self.assertIs(active, s2)
            self.assertFalse(s2.closed)
        finally:
            bridge2.close()

    def test_screen_alert_device_auxiliary_fail_closed_and_composite_sender(self):
        self.assertFalse(CompositeAlertSender([])({}))

        def _boom(_p):
            raise RuntimeError("boom")

        self.assertFalse(CompositeAlertSender([_boom, lambda _p: False])({}))
        self.assertTrue(CompositeAlertSender([_boom, lambda _p: True])({}))

        # AuxiliaryAlertSender returns True ONLY when primary code-bearing channel succeeds.
        aux_calls: list[dict] = []
        self.assertFalse(AuxiliaryAlertSender(None, lambda p: aux_calls.append(p) or True)({"confirm_id": "1"}))
        self.assertEqual(aux_calls, [])
        self.assertFalse(AuxiliaryAlertSender(lambda _p: False, lambda p: aux_calls.append(p) or True)({"confirm_id": "2"}))
        self.assertEqual(aux_calls, [])
        self.assertTrue(AuxiliaryAlertSender(lambda _p: True, lambda p: aux_calls.append(p) or False)({"confirm_id": "3"}))
        self.assertEqual(len(aux_calls), 1)

        raw_cfg = load_jarvis_config(Path("examples/jarvis.example.json"))
        strict_policy = PolicyConfig(
            read_entities=raw_cfg.policy.read_entities,
            safe_control_entities=raw_cfg.policy.safe_control_entities,
            confirm_required_entities=raw_cfg.policy.confirm_required_entities,
            protected_entities=raw_cfg.policy.protected_entities,
            ac_temp_min=raw_cfg.policy.ac_temp_min,
            ac_temp_max=raw_cfg.policy.ac_temp_max,
            rate_limit_per_min=raw_cfg.policy.rate_limit_per_min,
            allow_inline_demo_confirm=False,
        )
        config = JarvisConfig(devices=raw_cfg.devices, policy=strict_policy, brain=raw_cfg.brain)
        executor = MockHomeExecutor(config.devices)
        primary_state = {"ok": False, "code": ""}

        def _primary_sender(alert_payload: dict) -> bool:
            if not primary_state["ok"]:
                return False
            primary_state["code"] = str(alert_payload.get("code", ""))
            return True

        orchestrator = JarvisOrchestrator(config, executor, DoubaoRealtimeBrain(), alert_sender=_primary_sender)
        token = "screen-alert-tok"
        server = create_server(
            orchestrator,
            host="127.0.0.1",
            port=0,
            api_token=token,
            screen_alert_device="desk-screen-1",
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
            try:
                ws.send_text(json.dumps(_android_hello("desk-screen-1")))
                ws.recv_frame()  # welcome
                _wait_online(server.gadget_hub, "desk-screen-1")

                # Even with screen gadget ONLINE, if primary code-bearing sender fails -> fail-closed 503!
                failed_res = orchestrator.execute_action(
                    actor="brain:test",
                    action="ha.control",
                    params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
                )
                self.assertFalse(failed_res["ok"])
                self.assertEqual(failed_res["status"], 503)
                self.assertEqual(executor.get_state("switch.aquarium_heater")["state"], "off")

                # When primary succeeds, auxiliary screen card is pushed (without 6-digit code) and approves cleanly.
                primary_state["ok"] = True
                online_res = orchestrator.execute_action(
                    actor="brain:test",
                    action="ha.control",
                    params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
                )
                self.assertEqual(online_res["status"], 202)
                self.assertTrue(online_res["pending_confirm"])
                self.assertNotIn("code", online_res)

                op, raw_card = ws.recv_frame()
                self.assertEqual(op, OPCODE_TEXT)
                card = json.loads(raw_card.decode("utf-8"))
                self.assertEqual(card["type"], "ui_card")
                self.assertEqual(card["kind"], "confirm_tier2")
                self.assertEqual(card["confirm_id"], online_res["confirm_id"])
                self.assertNotIn(primary_state["code"], json.dumps(card))

                ws.send_text(json.dumps({
                    "v": 1,
                    "type": "ui_action",
                    "card_id": card["card_id"],
                    "confirm_id": card["confirm_id"],
                    "action": "tier2_confirm",
                    "approve": True,
                    "code": primary_state["code"],
                }))
                res_card = json.loads(ws.recv_frame()[1].decode("utf-8"))
                self.assertIn("已执行", res_card["title"])
                self.assertEqual(executor.get_state("switch.aquarium_heater")["state"], "on")
            finally:
                ws.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_auto_attach_env_allow_tools_false_console_and_shutdown(self):
        raw_cfg = load_jarvis_config(Path("examples/jarvis.example.json"))
        no_tools_cfg = JarvisConfig(
            devices=raw_cfg.devices,
            policy=raw_cfg.policy,
            brain=BrainConfig(provider="doubao-realtime", allow_tools=False),
        )
        orch_auto = JarvisOrchestrator(no_tools_cfg, MockHomeExecutor(no_tools_cfg.devices), DoubaoRealtimeBrain())

        with patch.dict(os.environ, {"HOMEVOICE_GADGET_BRIDGE": "auto"}):
            srv_auto = create_server(orch_auto, host="127.0.0.1", port=0, api_token="t1")
        try:
            self.assertIsNotNone(srv_auto.gadget_hub.realtime_bridge)
            t = threading.Thread(target=srv_auto.serve_forever, daemon=True)
            t.start()
            try:
                st_html, html = _http_get(f"http://127.0.0.1:{srv_auto.server_address[1]}/")
                self.assertEqual(st_html, 200)
                self.assertIn('id="apiToken"', html)
                self.assertIn('id="pushMode"', html)
                self.assertNotIn("innerHTML", html)
                self.assertNotIn("localStorage", html)
            finally:
                srv_auto.shutdown()
                t.join(timeout=3)
        finally:
            srv_auto.server_close()

        with patch.dict(os.environ, {"HOMEVOICE_GADGET_BRIDGE": "off"}):
            srv_off = create_server(orch_auto, host="127.0.0.1", port=0, api_token="t1")
        try:
            self.assertIsNone(srv_off.gadget_hub.realtime_bridge)
        finally:
            srv_off.server_close()

        # allow_tools=False omits tools when starting Doubao session, and shutdown leaks no threads.
        tools_seen: list = []
        audio_seen: list[bytes] = []
        started_evt = threading.Event()
        got_audio_evt = threading.Event()

        class BlockingWS:
            async def send(self, data: bytes) -> None:
                decoded = decode_realtime_frame(data)
                if decoded["event_id"] == EVENT_START_SESSION:
                    tools_seen.append(decoded["payload"].get("dialog", {}).get("tools"))
                    started_evt.set()
                elif decoded["event_id"] == EVENT_TASK_REQUEST:
                    audio_seen.append(decoded["payload"])
                    if len(audio_seen) >= 2:
                        got_audio_evt.set()

            async def recv(self) -> bytes | None:
                await asyncio.sleep(30)
                return None

        @asynccontextmanager
        async def fake_connector(_url, _headers):
            yield BlockingWS()

        bridge = GadgetRealtimeBridge(orch_auto, connector=fake_connector, max_queue_frames=2)
        hub = GadgetHub(orch_auto, realtime_bridge=bridge)
        server = create_server(orch_auto, host="127.0.0.1", port=0, api_token="shutdown-tok", gadget_hub=hub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        before_threads = {t.name for t in threading.enumerate()}
        ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": "Bearer shutdown-tok"})
        try:
            ws.send_text(json.dumps(_android_hello("shut-1")))
            ws.recv_frame()
            # Push 5 frames into max_queue_frames=2 bridge; assert oldest dropped and newest retained.
            # Test directly with pending_uplink semantics while loop is deterministically paused on paused_evt.
            g_unit = ConnectedGadget(hello=_DummyGadget(device_id="q-unit").hello, conn=_DummyConn(closed=False))
            paused_evt = threading.Event()
            unit_gate = threading.Event()
            unit_started = threading.Event()
            unit_audio: list[bytes] = []

            class GatedWS:
                async def send(self, data: bytes) -> None:
                    decoded = decode_realtime_frame(data)
                    if decoded["event_id"] == EVENT_TASK_REQUEST:
                        unit_audio.append(decoded["payload"])
                        if len(unit_audio) >= 2:
                            unit_started.set()

                async def recv(self) -> bytes | None:
                    await asyncio.sleep(30)
                    return None

            @asynccontextmanager
            async def gated_connector(_url, _headers):
                yield GatedWS()

            unit_bridge = GadgetRealtimeBridge(orch_auto, connector=gated_connector, max_queue_frames=2)
            try:
                loop = unit_bridge._ensure_loop()
                assert loop is not None
                loop.call_soon_threadsafe(lambda: (paused_evt.set(), unit_gate.wait(timeout=1.0)))
                self.assertTrue(paused_evt.wait(timeout=2.0))
                for i in range(5):
                    unit_bridge.on_audio(g_unit, bytes([i]) * 640)
                unit_gate.set()
                self.assertTrue(unit_started.wait(timeout=2.0))
                self.assertEqual(unit_audio, [bytes([3]) * 640, bytes([4]) * 640])
            finally:
                unit_gate.set()
                unit_bridge.close()

            ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x01" * 640))
            ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x02" * 640))
            self.assertTrue(started_evt.wait(timeout=2.0))
            self.assertTrue(got_audio_evt.wait(timeout=2.0))
            self.assertEqual(audio_seen, [b"\x01" * 640, b"\x02" * 640])

            # Device telemetry accepts battery_present=false without battery_pct/temp_c.
            ws.send_text(json.dumps({"v": 1, "type": "device_telemetry", "battery_present": False, "charging": True}))
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                devs = [d for d in hub.list_devices() if d["device_id"] == "shut-1"]
                if devs and devs[0]["telemetry"].get("battery_present") is False:
                    break
                time.sleep(0.02)
            dev = next(d for d in hub.list_devices() if d["device_id"] == "shut-1")
            self.assertIs(dev["telemetry"]["battery_present"], False)
            self.assertNotIn("battery_pct", dev["telemetry"])
            self.assertNotIn("temp_c", dev["telemetry"])
        finally:
            ws.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        self.assertEqual(tools_seen, [None])
        after_threads = {t.name for t in threading.enumerate()}
        self.assertNotIn("gadget-realtime-bridge", after_threads - before_threads)

    def test_on_wake_switches_doubao_upstream_session_id(self):
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        orchestrator = JarvisOrchestrator(
            config,
            MockHomeExecutor(config.devices),
            DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="demo", access_token="demo")),
        )
        session_ids_seen: list[str] = []
        second_started = threading.Event()
        first_cancelled = threading.Event()
        ws_counter = {"n": 0}

        class TrackingWS:
            def __init__(self, idx: int):
                self.idx = idx

            async def send(self, data: bytes) -> None:
                decoded = decode_realtime_frame(data)
                if decoded["event_id"] == EVENT_START_SESSION:
                    session_ids_seen.append(str(decoded["session_id"]))
                    if len(session_ids_seen) >= 2:
                        second_started.set()

            async def recv(self) -> bytes | None:
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    if self.idx == 1:
                        first_cancelled.set()
                    raise
                return None

        @asynccontextmanager
        async def fake_connector(_url, _headers):
            ws_counter["n"] += 1
            idx = ws_counter["n"]
            try:
                yield TrackingWS(idx)
            finally:
                if idx == 1:
                    first_cancelled.set()

        bridge = GadgetRealtimeBridge(orchestrator, connector=fake_connector)
        hub = GadgetHub(orchestrator, realtime_bridge=bridge)
        token = "rewake-tok"
        server = create_server(orchestrator, host="127.0.0.1", port=0, api_token=token, gadget_hub=hub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
            try:
                ws.send_text(json.dumps(_android_hello("rewake-1")))
                ws.recv_frame()  # welcome
                ws.send_text(json.dumps({"v": 1, "type": "wake_detected", "session_id": "sid-1", "turn_id": "t1"}))
                ws.recv_frame()  # listening
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and "sid-1" not in session_ids_seen:
                    time.sleep(0.02)
                self.assertEqual(session_ids_seen, ["sid-1"])

                ws.send_text(json.dumps({"v": 1, "type": "wake_detected", "session_id": "sid-2", "turn_id": "t2"}))
                ws.recv_frame()  # listening
                self.assertTrue(first_cancelled.wait(timeout=2.0))
                self.assertTrue(second_started.wait(timeout=2.0))
                self.assertEqual(session_ids_seen, ["sid-1", "sid-2"])
            finally:
                ws.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_stereo_pcm_skips_mono_resampling(self):
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        orchestrator = JarvisOrchestrator(
            config,
            MockHomeExecutor(config.devices),
            DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="demo", access_token="demo")),
        )
        bridge = GadgetRealtimeBridge(orchestrator)
        g_stereo = ConnectedGadget(
            hello=_DummyGadget(codec="pcm_s16le", sample_rate=16000, channels=2, frame_ms=20).hello,
            conn=_DummyConn(closed=False),
        )
        from homevoice.gadget_hub.realtime_bridge import _BridgeSession
        from collections import deque

        raw_audio = b"\x01\x02" * 640
        with patch("homevoice.gadget_hub.realtime_bridge.resample_pcm16_mono") as mock_resample:
            loop = asyncio.new_event_loop()
            try:
                sess = _BridgeSession(
                    gadget=g_stereo,
                    queue=asyncio.Queue(),
                    barge_in_event=asyncio.Event(),
                    pending_uplink=deque(),
                )
                norm = {
                    "audio": raw_audio,
                    "audio_rate": 24000,
                    "next_state": None,
                    "flush_tail": False,
                    "interrupted": False,
                    "error": None,
                    "tool_blocked": None,
                }
                bridge._handle_normalized_event(sess, norm, pcm_frame_bytes(g_stereo))
            finally:
                loop.close()
            mock_resample.assert_not_called()
        self.assertEqual(len(g_stereo.conn.sent_audio), 1)
        self.assertEqual(g_stereo.conn.sent_audio[0][1:], raw_audio)


if __name__ == "__main__":
    unittest.main()
