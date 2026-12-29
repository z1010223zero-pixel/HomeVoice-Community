import importlib.util
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gadget_hub import GadgetHub, connect_websocket
from homevoice.gadget_hub.ws_transport import OPCODE_BINARY, OPCODE_TEXT, WebSocketError
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import load_jarvis_config


def _http_raw(method: str, url: str, payload: dict | None = None, headers: dict[str, str] | None = None) -> tuple[int, str, bytes]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def _http_json(method: str, url: str, payload: dict | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    status, _ctype, raw = _http_raw(method, url, payload, headers)
    return status, json.loads(raw.decode("utf-8"))


def _load_linux_gadget_protocol():
    spec = importlib.util.spec_from_file_location(
        "gpt_linux_gadget_protocol",
        Path("clients/linux-gadget/protocol.py"),
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class M3OpenAIXiaozhiAndInteropTests(unittest.TestCase):
    def setUp(self):
        self.token = "m3-secret-token"
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(self.config.devices)
        self.orchestrator = JarvisOrchestrator(self.config, self.executor, create_brain("mock"))
        self.hub = GadgetHub(
            self.orchestrator,
            urgent_push_agents={"pager-agent"},
            audio_handler=lambda gadget, chunk: chunk if len(chunk) == 640 else b"xz:" + chunk,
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

    def test_openai_models_and_chat_completions_json_sse_and_security(self):
        # Auth enforced
        self.assertEqual(_http_json("GET", f"{self.base}/v1/models")[0], 401)
        self.assertEqual(
            _http_json("POST", f"{self.base}/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}]})[0],
            401,
        )

        # GET /v1/models
        st, models = _http_json("GET", f"{self.base}/v1/models", headers=self.headers)
        self.assertEqual(st, 200)
        self.assertEqual(models["object"], "list")
        self.assertTrue(any(m["id"] == "homevoice-jarvis" for m in models["data"]))

        # Standard JSON completion with idempotency and 409 conflict
        st, r1 = _http_json(
            "POST",
            f"{self.base}/v1/chat/completions",
            {
                "model": "homevoice-jarvis",
                "messages": [{"role": "user", "content": "打开客厅灯"}],
                "session_id": "oai-1",
                "turn_id": "t1",
            },
            headers=self.headers,
        )
        self.assertEqual(st, 200)
        self.assertEqual(r1["object"], "chat.completion")
        self.assertEqual(r1["choices"][0]["message"]["role"], "assistant")
        self.assertEqual(r1["homevoice"]["route"], "local_control")
        self.assertEqual(self.executor.write_count, 1)

        st, r1_dup = _http_json(
            "POST",
            f"{self.base}/v1/chat/completions",
            {
                "model": "homevoice-jarvis",
                "messages": [{"role": "user", "content": "打开客厅灯"}],
                "session_id": "oai-1",
                "turn_id": "t1",
            },
            headers=self.headers,
        )
        self.assertEqual(st, 200)
        self.assertTrue(r1_dup["homevoice"]["replayed"])
        self.assertEqual(self.executor.write_count, 1)

        st, conflict = _http_json(
            "POST",
            f"{self.base}/v1/chat/completions",
            {
                "model": "homevoice-jarvis",
                "messages": [{"role": "user", "content": "关闭客厅灯"}],
                "session_id": "oai-1",
                "turn_id": "t1",
            },
            headers=self.headers,
        )
        self.assertEqual(st, 409)
        self.assertEqual(conflict["error"], "turn_id_conflict")

        # Negation guard protects OpenAI-compatible clients identically.
        st, neg = _http_json(
            "POST",
            f"{self.base}/v1/chat/completions",
            {
                "model": "homevoice-jarvis",
                "messages": [{"role": "user", "content": [{"type": "text", "text": "不要把客厅灯亮度调到50%"}]}],
            },
            headers=self.headers,
        )
        self.assertEqual(st, 200)
        self.assertEqual(neg["homevoice"]["route"], "reject")
        self.assertEqual(self.executor.write_count, 1)

        # Falsy non-string session_id / turn_id must return 400 (never silently ignored).
        for bad_payload in (
            {"messages": [{"role": "user", "content": "hi"}], "session_id": False},
            {"messages": [{"role": "user", "content": "hi"}], "turn_id": 0},
            {"messages": [{"role": "user", "content": "hi"}], "session_id": []},
        ):
            with self.subTest(bad_payload=bad_payload):
                st_bad, _ = _http_json("POST", f"{self.base}/v1/chat/completions", bad_payload, headers=self.headers)
                self.assertEqual(st_bad, 400)

        # SSE streaming mode
        st, ctype, raw = _http_raw(
            "POST",
            f"{self.base}/v1/chat/completions",
            {
                "model": "homevoice-jarvis",
                "stream": True,
                "messages": [{"role": "user", "content": "讲个笑话"}],
            },
            headers=self.headers,
        )
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", ctype)
        sse_text = raw.decode("utf-8")
        self.assertIn("chat.completion.chunk", sse_text)
        self.assertTrue(sse_text.rstrip().endswith("data: [DONE]"))

    def test_xiaozhi_ws_compat_and_mcp_zero_trust(self):
        # Missing token rejected
        with self.assertRaises(WebSocketError) as ctx:
            connect_websocket("127.0.0.1", self.port, "/v1/xiaozhi/ws")
        self.assertIn("401", str(ctx.exception))

        ws = connect_websocket(
            "127.0.0.1",
            self.port,
            "/v1/xiaozhi/ws",
            headers={**self.headers, "Device-Id": "esp32-s3-box"},
        )
        try:
            ws.send_text(json.dumps({
                "type": "hello",
                "version": 1,
                "transport": "websocket",
                "audio_params": {"format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60},
                "features": {"aec": True, "display": True},
            }))
            op, raw = ws.recv_frame()
            self.assertEqual(op, OPCODE_TEXT)
            welcome = json.loads(raw.decode("utf-8"))
            self.assertEqual(welcome["type"], "hello")
            self.assertEqual(welcome["transport"], "websocket")

            # Visible in unified /v1/gadgets registry as xiaozhi_esp32
            st, g_list = _http_json("GET", f"{self.base}/v1/gadgets", headers=self.headers)
            self.assertEqual(st, 200)
            self.assertTrue(any(d["device_id"] == "esp32-s3-box" and d["device_type"] == "xiaozhi_esp32" for d in g_list["devices"]))

            # Binary audio frame echoed via audio_handler
            ws.send_binary(b"\xde\xad\xbe\xef")
            op_b, raw_b = ws.recv_frame()
            self.assertEqual(op_b, OPCODE_BINARY)
            self.assertEqual(raw_b, b"xz:\xde\xad\xbe\xef")

            # Abort triggers tts stop
            ws.send_text(json.dumps({"type": "abort", "reason": "wake_word_detected"}))
            _, abort_raw = ws.recv_frame()
            self.assertEqual(json.loads(abort_raw.decode("utf-8"))["type"], "tts")

            # Listen start returns stt frame
            ws.send_text(json.dumps({"type": "listen", "state": "start"}))
            _, stt_raw = ws.recv_frame()
            self.assertEqual(json.loads(stt_raw.decode("utf-8"))["type"], "stt")

            # MCP tool call: safe control allowed, lock hard-blocked.
            ws.send_text(json.dumps({
                "type": "mcp",
                "payload": {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {"name": "home_control_device", "arguments": {"entity_id": "light.living_room_main", "service": "turn_on"}},
                },
            }))
            _, mcp_ok = ws.recv_frame()
            mcp_ok_obj = json.loads(mcp_ok.decode("utf-8"))
            self.assertEqual(mcp_ok_obj["type"], "mcp")
            self.assertFalse(mcp_ok_obj["payload"]["result"]["isError"])

            ws.send_text(json.dumps({
                "type": "mcp",
                "payload": {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {"name": "home_control_device", "arguments": {"entity_id": "lock.front_door", "service": "turn_on"}},
                },
            }))
            _, mcp_blk = ws.recv_frame()
            mcp_blk_obj = json.loads(mcp_blk.decode("utf-8"))
            self.assertTrue(mcp_blk_obj["payload"]["result"]["isError"])
            blk_body = json.loads(mcp_blk_obj["payload"]["result"]["content"][0]["text"])
            self.assertEqual(blk_body["tier"], "TIER_X_FORBIDDEN")
        finally:
            ws.close()

    def test_xiaozhi_pre_hello_tracked_and_closed_by_close_all(self):
        ws = connect_websocket(
            "127.0.0.1",
            self.port,
            "/v1/xiaozhi/ws",
            headers={**self.headers, "Device-Id": "idle-xz-01"},
        )
        try:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with self.hub._lock:
                    if len(self.hub._pre_hello_conns) == 1:
                        break
                time.sleep(0.02)
            with self.hub._lock:
                self.assertEqual(len(self.hub._pre_hello_conns), 1)
            self.hub.close_all()
            with self.hub._lock:
                self.assertEqual(len(self.hub._pre_hello_conns), 0)
            # Socket must now be closed server-side so no frame comes back.
            self.assertIsNone(ws.recv_frame())
        finally:
            ws.close()

    def test_e2e_interop_with_gpt_linux_gadget_client(self):
        gp = _load_linux_gadget_protocol()
        client = gp.Gadget()
        ws = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        try:
            # 1. hello -> welcome (with urgent_sources synced!)
            ws.send_text(gp.hello("interop-linux-01", "study"))
            _, raw_welcome = ws.recv_frame()
            client.receive(raw_welcome.decode("utf-8"))
            self.assertTrue(client.ready)
            self.assertEqual(client.urgent, ["pager-agent"])

            # 2. wake -> avatar_state(listening)
            ws.send_text(client.wake())
            _, raw_avatar = ws.recv_frame()
            client.receive(raw_avatar.decode("utf-8"))
            self.assertEqual(client.state, "listening")

            # 3. 20ms mono PCM16 (640B) uplink -> downlink echo into client queue
            sample = b"\x01\x00" * 320
            ws.send_binary(gp.pcm(1, sample))
            op_a, raw_a = ws.recv_frame()
            self.assertEqual(op_a, OPCODE_BINARY)
            client.receive(raw_a)
            self.assertEqual(len(client.queue), 1)

            # 4. interrupt -> tts_stop clears queue and marks stop latency
            ws.send_text(client.interrupt())
            _, raw_stop = ws.recv_frame()
            client.receive(raw_stop.decode("utf-8"))
            _, raw_av2 = ws.recv_frame()
            client.receive(raw_av2.decode("utf-8"))
            self.assertEqual(len(client.queue), 0)
            self.assertIn("stop", client.metrics)

            # 5. Proactive push from hub
            st, push_res = _http_json(
                "POST",
                f"{self.base}/v1/devices/interop-linux-01/push",
                {"source_agent": "workflow", "priority": "normal", "speak_text": "hello from hub"},
                headers=self.headers,
            )
            self.assertEqual(st, 200)
            self.assertTrue(push_res["spoken"])
            _, raw_push = ws.recv_frame()
            self.assertEqual(client.receive(raw_push.decode("utf-8")), "alert")

            # 6. Tier-2 confirm_tier2 card (top-level confirm_id!) -> client.action -> hub executes!
            t2 = self.orchestrator.execute_action(
                actor="brain:mock",
                action="ha.control",
                params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
            )
            self.assertTrue(t2["pending_confirm"])
            card_res = self.hub.send_tier2_confirm_card(
                "interop-linux-01",
                card_id="c-t2-interop",
                confirm_id=t2["confirm_id"],
                title="Heater confirm",
                body="Confirm heater",
            )
            self.assertTrue(card_res["ok"])
            _, raw_card = ws.recv_frame()
            client.receive(raw_card.decode("utf-8"))
            ws.send_text(client.action(True, t2["code"]))
            _, raw_res_card = ws.recv_frame()
            res_card = json.loads(raw_res_card.decode("utf-8"))
            self.assertIn("已执行", res_card["title"])
            self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "on")
        finally:
            ws.close()


if __name__ == "__main__":
    unittest.main()
