import asyncio
import base64
import importlib.util
import json
import struct
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

from homevoice.alerts import CompositeAlertSender
from homevoice.brains.doubao_realtime import (
    COMPRESS_NONE,
    EVENT_CHAT_TTS_CANCEL,
    EVENT_TASK_REQUEST,
    EVENT_TOOL_RESULT,
    FLAG_WITH_EVENT,
    HEADER_SIZE_WORDS,
    MSG_AUDIO_ONLY_RESPONSE,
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
    GadgetHub,
    GadgetRealtimeBridge,
    connect_websocket,
    encode_audio_frame,
    resample_pcm16_mono,
)
from homevoice.gadget_hub.protocol import AudioSpec, GadgetCapabilities, GadgetHello
from homevoice.gadget_hub.realtime_bridge import pcm_frame_bytes
from homevoice.gadget_hub.ws_transport import OPCODE_BINARY, OPCODE_TEXT
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import JarvisConfig, PolicyConfig, load_jarvis_config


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


class _DummyGadget:
    def __init__(self, codec: str = "pcm_s16le", sample_rate: int = 16000, channels: int = 1, frame_ms: int = 20):
        self.hello = GadgetHello(
            device_id="d1",
            device_type="linux_daemon",
            room="desk",
            fw_version="0.1",
            audio=AudioSpec(codec=codec, sample_rate=sample_rate, channels=channels, frame_ms=frame_ms),
            capabilities=GadgetCapabilities(),
        )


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
    def test_pcm_frame_bytes_and_resample(self):
        self.assertEqual(pcm_frame_bytes(_DummyGadget("pcm_s16le", 16000, 1, 20)), 640)
        self.assertEqual(pcm_frame_bytes(_DummyGadget("opus", 16000, 1, 20)), 0)

        pcm_16k = struct.pack("<320h", *([1000] * 320))
        self.assertEqual(resample_pcm16_mono(pcm_16k, 16000, 16000), pcm_16k)

        # 24kHz -> 16kHz downsampling keeps exact 2:3 ratio and amplitude envelope.
        pcm_24k = struct.pack("<960h", *([1200] * 960))
        out = resample_pcm16_mono(pcm_24k, 24000, 16000)
        self.assertEqual(len(out), 1280)
        samples = struct.unpack("<640h", out)
        self.assertEqual(samples[0], 1200)
        self.assertEqual(samples[-1], 1200)

        # Trailing odd byte is safely ignored.
        odd_pcm = pcm_24k + b"\x7f"
        self.assertEqual(len(resample_pcm16_mono(odd_pcm, 24000, 16000)), 1280)

    def test_doubao_realtime_bridge_e2e_and_linux_gadget_interop(self):
        lgp = _load_linux_gadget_protocol()
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        executor = MockHomeExecutor(config.devices)
        brain = DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="demo", access_token="demo"))
        orchestrator = JarvisOrchestrator(config, executor, brain)

        tool_results_seen: dict[str, dict] = {}
        barge_in_seen = threading.Event()

        class FakeDoubaoWS:
            def __init__(self):
                self._out: asyncio.Queue[bytes | None] = asyncio.Queue()
                self._audio_triggered = False

            async def send(self, data: bytes) -> None:
                decoded = decode_realtime_frame(data)
                eid = decoded["event_id"]
                if eid == EVENT_TASK_REQUEST and not self._audio_triggered:
                    self._audio_triggered = True
                    # Send Tier-1 safe command and Tier-X lock command.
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
                        # 700 bytes => one 640-byte frame + 60-byte tail padded to 640 on turn_complete.
                        await self._out.put(_encode_server_frame(MSG_AUDIO_ONLY_RESPONSE, 352, b"\x01\x02" * 350, is_audio=True))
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

                # Collect downlink frames until we see the final avatar_state: listening after audio.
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
                            if evt["state"] == "listening" and len(audio_frames) == 2:
                                break
                self.assertEqual(len(audio_frames), 2)
                self.assertEqual(audio_frames[0][1:], b"\x01\x02" * 320)
                self.assertEqual(audio_frames[1][1:], (b"\x01\x02" * 30) + (b"\x00" * 580))

                # Critical invariant: avatar_state: speaking must precede first binary frame.
                first_audio_idx = seen_events.index("audio")
                self.assertIn("state:speaking", seen_events[:first_audio_idx])

                # Tier-1 light turned on; Tier-X lock denied and audited.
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

                # barge_in forwards EVENT_CHAT_TTS_CANCEL upstream and emits tts_stop.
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
                    # 1) Tool call that MUST be blocked by Gemini allow_home_tools=False.
                    await self._out.put(json.dumps({
                        "toolCall": {
                            "functionCalls": [{
                                "id": "gc-1",
                                "name": "home_control_device",
                                "args": {"entity_id": "light.living_room_main", "service": "turn_on"},
                            }]
                        }
                    }))
                    # 2) 24kHz PCM (960 samples = 1920 bytes) -> resampled to 16kHz (1280 bytes = 2x641B frames).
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
                    # 3) Upstream interruption -> tts_stop + avatar_state: listening.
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
                            break

                self.assertTrue(saw_speaking_before_audio)
                self.assertEqual(len(audio_frames), 2)
                self.assertTrue(saw_tts_stop)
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

    def test_screen_alert_device_and_composite_alert_sender(self):
        # Unit checks on CompositeAlertSender
        self.assertFalse(CompositeAlertSender([])({}))

        def _boom(_p):
            raise RuntimeError("boom")

        self.assertFalse(CompositeAlertSender([_boom, lambda _p: False])({}))
        self.assertTrue(CompositeAlertSender([_boom, lambda _p: True])({}))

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
        captured_codes: list[str] = []

        def _capture_sender(alert_payload: dict) -> bool:
            captured_codes.append(str(alert_payload.get("code", "")))
            return False  # Force reliance on screen alert gadget when online.

        orchestrator = JarvisOrchestrator(config, executor, DoubaoRealtimeBrain(), alert_sender=_capture_sender)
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
            # Offline screen device + failing backup sender => fail-closed 503.
            offline_res = orchestrator.execute_action(
                actor="brain:test",
                action="ha.control",
                params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
            )
            self.assertFalse(offline_res["ok"])
            self.assertEqual(offline_res["status"], 503)
            self.assertEqual(executor.get_state("switch.aquarium_heater")["state"], "off")

            # Bring screen gadget online; Tier-2 card routes to it and approves cleanly.
            ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
            try:
                ws.send_text(json.dumps(_android_hello("desk-screen-1")))
                ws.recv_frame()  # welcome
                _wait_online(server.gadget_hub, "desk-screen-1")

                captured_codes.clear()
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

                ws.send_text(json.dumps({
                    "v": 1,
                    "type": "ui_action",
                    "card_id": card["card_id"],
                    "confirm_id": card["confirm_id"],
                    "action": "tier2_confirm",
                    "approve": True,
                    "code": captured_codes[-1],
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

    def test_bridge_clean_shutdown_no_resource_warnings(self):
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        executor = MockHomeExecutor(config.devices)
        orchestrator = JarvisOrchestrator(config, executor, DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="d", access_token="d")))
        started_evt = threading.Event()

        class BlockingWS:
            async def send(self, _data: bytes) -> None:
                started_evt.set()

            async def recv(self) -> bytes | None:
                await asyncio.sleep(30)
                return None

        @asynccontextmanager
        async def fake_connector(_url, _headers):
            yield BlockingWS()

        bridge = GadgetRealtimeBridge(orchestrator, connector=fake_connector)
        hub = GadgetHub(orchestrator, realtime_bridge=bridge)
        token = "shutdown-tok"
        server = create_server(orchestrator, host="127.0.0.1", port=0, api_token=token, gadget_hub=hub)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        before_threads = {t.name for t in threading.enumerate()}
        ws = connect_websocket("127.0.0.1", port, "/v1/gadget/ws", headers={"Authorization": f"Bearer {token}"})
        try:
            ws.send_text(json.dumps(_android_hello("shut-1")))
            ws.recv_frame()
            ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, b"\x00\x00" * 320))
            self.assertTrue(started_evt.wait(timeout=2.0))
        finally:
            ws.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        after_threads = {t.name for t in threading.enumerate()}
        self.assertNotIn("gadget-realtime-bridge", after_threads - before_threads)


if __name__ == "__main__":
    unittest.main()
