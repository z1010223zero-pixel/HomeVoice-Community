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
from homevoice.security import JarvisConfig, PolicyConfig, load_jarvis_config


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


def _hello(device_id: str, room: str, *, screen: bool = True, tools: list[str] | None = None) -> dict:
    return {
        "v": 1,
        "type": "hello",
        "device_id": device_id,
        "device_type": "android_kiosk",
        "room": room,
        "audio": {"codec": "pcm_s16le", "sample_rate": 16000, "channels": 1, "frame_ms": 20},
        "capabilities": {
            "audio_in": True,
            "audio_out": True,
            "hardware_aec": True,
            "screen": screen,
            "camera": False,
            "ir_blaster": False,
            "local_mcp_tools": list(tools or []),
            "proactive_push": True,
            "battery_monitor": True,
        },
        "fw_version": "0.1.0",
    }


def _wait_online(hub: GadgetHub, device_id: str, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(d["device_id"] == device_id for d in hub.list_devices()):
            return
        time.sleep(0.02)
    raise AssertionError(f"device {device_id} did not come online")


class M4MultiRoomAndOpenXiaoAITests(unittest.TestCase):
    def setUp(self):
        self.token = "m4-secret-token"
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(self.config.devices)
        self.orchestrator = JarvisOrchestrator(self.config, self.executor, create_brain("mock"))
        self.hub = GadgetHub(
            self.orchestrator,
            urgent_push_agents={"pager"},
            audio_handler=lambda gadget, chunk: b"ox:" + chunk,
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

    def test_multiroom_push_routing_and_broadcast_dnd(self):
        # Auth enforced
        self.assertEqual(_http_json("POST", f"{self.base}/v1/push", {"source_agent": "a", "speak_text": "hi"})[0], 401)
        # No online devices -> 404
        st, body = _http_json(
            "POST",
            f"{self.base}/v1/push",
            {"source_agent": "wf", "speak_text": "hi"},
            headers=self.headers,
        )
        self.assertEqual(st, 404)
        self.assertEqual(body["error"], "no_online_device")

        ws_lr_old = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        ws_lr_new = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        ws_study = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        try:
            for ws, did, room in (
                (ws_lr_old, "lr-old", "living"),
                (ws_lr_new, "lr-new", "living"),
                (ws_study, "study-1", "study"),
            ):
                ws.send_text(json.dumps(_hello(did, room)))
                ws.recv_frame()  # welcome
                _wait_online(self.hub, did)

            # Bump activity on lr-new, then study-1.
            ws_lr_new.send_text(json.dumps({"type": "wake_detected", "session_id": "s", "turn_id": "t"}))
            ws_lr_new.recv_frame()  # avatar_state
            time.sleep(0.02)
            ws_study.send_text(json.dumps({"type": "wake_detected", "session_id": "s2", "turn_id": "t2"}))
            ws_study.recv_frame()  # avatar_state

            # strategy=room picks lr-new (most recently active in living room).
            st, r_room = _http_json(
                "POST",
                f"{self.base}/v1/push",
                {"source_agent": "wf", "room": "living", "speak_text": "living update"},
                headers=self.headers,
            )
            self.assertEqual(st, 200)
            self.assertEqual(r_room["device_id"], "lr-new")
            self.assertEqual(r_room["strategy"], "room")
            _, raw_lr = ws_lr_new.recv_frame()
            self.assertEqual(json.loads(raw_lr.decode("utf-8"))["speak_text"], "living update")

            # Missing room -> 404
            st_miss, miss_body = _http_json(
                "POST",
                f"{self.base}/v1/push",
                {"source_agent": "wf", "room": "garage", "speak_text": "hi"},
                headers=self.headers,
            )
            self.assertEqual(st_miss, 404)
            self.assertEqual(miss_body["error"], "no_device_in_room")

            # default strategy=last_active picks study-1.
            st_la, r_la = _http_json(
                "POST",
                f"{self.base}/v1/push",
                {"source_agent": "wf", "speak_text": "latest"},
                headers=self.headers,
            )
            self.assertEqual(st_la, 200)
            self.assertEqual(r_la["device_id"], "study-1")
            _, raw_s = ws_study.recv_frame()
            self.assertEqual(json.loads(raw_s.decode("utf-8"))["speak_text"], "latest")

            # Enable DND on study-1, then broadcast normal push -> study-1 suppressed, others spoken.
            _http_json("POST", f"{self.base}/v1/devices/study-1/dnd", {"dnd_active": True}, headers=self.headers)
            st_bc, r_bc = _http_json(
                "POST",
                f"{self.base}/v1/push",
                {"source_agent": "wf", "strategy": "broadcast", "respect_dnd": True, "speak_text": "all hands"},
                headers=self.headers,
            )
            self.assertEqual(st_bc, 200)
            self.assertEqual(r_bc["delivered_count"], 3)
            by_dev = {item["device_id"]: item for item in r_bc["results"]}
            self.assertTrue(by_dev["study-1"]["suppressed_by_dnd"])
            self.assertFalse(by_dev["lr-old"]["suppressed_by_dnd"])
            self.assertFalse(by_dev["lr-new"]["suppressed_by_dnd"])

            # Unauthorized urgent broadcast returns 403 across all devices.
            st_403, _ = _http_json(
                "POST",
                f"{self.base}/v1/push",
                {"source_agent": "untrusted", "strategy": "broadcast", "priority": "urgent", "speak_text": "nope"},
                headers=self.headers,
            )
            self.assertEqual(st_403, 403)
        finally:
            ws_lr_old.close()
            ws_lr_new.close()
            ws_study.close()

    def test_open_xiaoai_ws_streaming_zero_trust_and_close_all(self):
        with self.assertRaises(WebSocketError) as ctx:
            connect_websocket("127.0.0.1", self.port, "/v1/open-xiaoai/ws")
        self.assertIn("401", str(ctx.exception))

        ws = connect_websocket(
            "127.0.0.1",
            self.port,
            "/v1/open-xiaoai/ws",
            headers={**self.headers, "Device-Id": "living-xiaoai", "X-Room": "living"},
        )
        try:
            ws.send_text(json.dumps({"type": "hello", "version": "1.0", "audio": {"codec": "pcm_s16le", "sample_rate": 16000}}))
            _, raw_h = ws.recv_frame()
            h_obj = json.loads(raw_h.decode("utf-8"))
            self.assertEqual(h_obj["status"], "ok")
            self.assertEqual(h_obj["room"], "living")

            _wait_online(self.hub, "living-xiaoai")
            dev = next(d for d in self.hub.list_devices() if d["device_id"] == "living-xiaoai")
            self.assertEqual(dev["device_type"], "xiaoai_stream")

            # kws / abort / binary audio
            ws.send_text(json.dumps({"type": "kws", "session_id": "ox-s1", "turn_id": "t0"}))
            self.assertEqual(json.loads(ws.recv_frame()[1].decode("utf-8"))["state"], "listening")

            ws.send_text(json.dumps({"type": "abort", "reason": "barge_in"}))
            self.assertEqual(json.loads(ws.recv_frame()[1].decode("utf-8"))["action"], "stop")

            ws.send_binary(b"\x01\x02\x03")
            op_b, raw_b = ws.recv_frame()
            self.assertEqual(op_b, OPCODE_BINARY)
            self.assertEqual(raw_b, b"ox:\x01\x02\x03")

            # Safe instruction routes cleanly
            ws.send_text(json.dumps({"type": "instruction", "text": "打开客厅灯", "turn_id": "ox-t1"}))
            ok_reply = json.loads(ws.recv_frame()[1].decode("utf-8"))
            self.assertTrue(ok_reply["ok"])
            self.assertEqual(ok_reply["route"], "local_control")
            self.assertEqual(self.executor.write_count, 1)

            # Reusing turn_id with different text returns turn_id_conflict
            ws.send_text(json.dumps({"type": "instruction", "text": "关闭客厅灯", "turn_id": "ox-t1"}))
            conf_reply = json.loads(ws.recv_frame()[1].decode("utf-8"))
            self.assertEqual(conf_reply["error"], "turn_id_conflict")

            # Negation guard blocks before any brain/write
            ws.send_text(json.dumps({"type": "instruction", "text": "不要把客厅灯亮度调到50%"}))
            neg_reply = json.loads(ws.recv_frame()[1].decode("utf-8"))
            self.assertEqual(neg_reply["route"], "reject")
            self.assertEqual(self.executor.write_count, 1)

            # Hard-blocked lock domain
            ws.send_text(json.dumps({"type": "instruction", "text": "打开大门门锁"}))
            lock_reply = json.loads(ws.recv_frame()[1].decode("utf-8"))
            self.assertFalse(lock_reply["ok"])
            self.assertEqual(self.executor.write_count, 1)

            # uncertain=true must return clarify with 0 writes (and echo custom session_id).
            ws.send_text(json.dumps({
                "type": "instruction",
                "text": "打开客厅灯",
                "uncertain": True,
                "session_id": "custom-ox-sid",
                "turn_id": "ox-unc-1",
            }))
            unc_reply = json.loads(ws.recv_frame()[1].decode("utf-8"))
            self.assertEqual(unc_reply["route"], "clarify")
            self.assertEqual(unc_reply["session_id"], "custom-ox-sid")
            self.assertEqual(self.executor.write_count, 1)
        finally:
            ws.close()

        # Pre-hello tracking and close_all()
        ws_idle = connect_websocket("127.0.0.1", self.port, "/v1/open-xiaoai/ws", headers=self.headers)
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
            self.assertIsNone(ws_idle.recv_frame())
        finally:
            ws_idle.close()

    def test_device_tool_invocation_allowlist_timeout_and_forbidden(self):
        # Auth enforced
        self.assertEqual(_http_json("POST", f"{self.base}/v1/devices/d/tool", {"tool": "device.set_volume"})[0], 401)

        ws = connect_websocket("127.0.0.1", self.port, "/v1/gadget/ws", headers=self.headers)
        try:
            ws.send_text(json.dumps(_hello("tool-dev", "study", tools=["device.set_volume"])))
            ws.recv_frame()  # welcome
            _wait_online(self.hub, "tool-dev")

            # Undeclared tool -> 403
            st_u, body_u = _http_json(
                "POST",
                f"{self.base}/v1/devices/tool-dev/tool",
                {"tool": "device.factory_reset"},
                headers=self.headers,
            )
            self.assertEqual(st_u, 403)
            self.assertEqual(body_u["error"], "tool_not_allowlisted")

            # Forbidden shell/eval/system/cmd/file variants -> 403
            for bad_tool in ("shell.exec", "shell_exec", "shell/exec", "exec_cmd", "eval.run", "system.reboot", "cmd.exec", "file", "file/read"):
                with self.subTest(bad_tool=bad_tool):
                    st_s, body_s = _http_json(
                        "POST",
                        f"{self.base}/v1/devices/tool-dev/tool",
                        {"tool": bad_tool},
                        headers=self.headers,
                    )
                    self.assertEqual(st_s, 403)
                    self.assertEqual(body_s["error"], "tool_forbidden")

            # Declared tool round-trip succeeds
            def _responder():
                op, raw = ws.recv_frame()
                self.assertEqual(op, OPCODE_TEXT)
                req = json.loads(raw.decode("utf-8"))
                self.assertEqual(req["type"], "tool_invoke")
                self.assertEqual(req["tool"], "device.set_volume")
                ws.send_text(json.dumps({
                    "v": 1,
                    "type": "tool_result",
                    "call_id": req["call_id"],
                    "ok": True,
                    "result": {"volume": 40},
                }))

            t = threading.Thread(target=_responder, daemon=True)
            t.start()
            st_ok, body_ok = _http_json(
                "POST",
                f"{self.base}/v1/devices/tool-dev/tool",
                {"tool": "device.set_volume", "params": {"volume": 40}, "timeout_s": 2.0},
                headers=self.headers,
            )
            t.join(timeout=2)
            self.assertEqual(st_ok, 200)
            self.assertTrue(body_ok["ok"])
            self.assertEqual(body_ok["result"], {"volume": 40})

            # Timeout returns 504 and clears pending_tools
            st_to, body_to = _http_json(
                "POST",
                f"{self.base}/v1/devices/tool-dev/tool",
                {"tool": "device.set_volume", "params": {"volume": 10}, "timeout_s": 0.15},
                headers=self.headers,
            )
            self.assertEqual(st_to, 504)
            self.assertEqual(body_to["error"], "tool_timeout")
            with self.hub._lock:
                gadget = self.hub._devices["tool-dev"]
                self.assertEqual(len(gadget.pending_tools), 0)

            # Closed socket still in registry must fail closed immediately with 503 (no timeout hang).
            with self.hub._lock:
                gadget = self.hub._devices["tool-dev"]
                gadget.conn._closed = True
            st_closed, body_closed = _http_json(
                "POST",
                f"{self.base}/v1/devices/tool-dev/tool",
                {"tool": "device.set_volume", "params": {"volume": 10}, "timeout_s": 2.0},
                headers=self.headers,
            )
            self.assertEqual(st_closed, 503)
            self.assertEqual(body_closed["error"], "device_disconnected")
            sender = self.hub.build_screen_alert_sender("tool-dev")
            self.assertFalse(sender({"confirm_id": "cid-x", "action": "ha.control", "params": {}}))
        finally:
            ws.close()

    def test_screen_alert_sender_and_xiaozhi_actor_attribution(self):
        strict_policy = PolicyConfig(
            read_entities=self.config.policy.read_entities,
            safe_control_entities=self.config.policy.safe_control_entities,
            confirm_required_entities=self.config.policy.confirm_required_entities,
            protected_entities=self.config.policy.protected_entities,
            allow_inline_demo_confirm=False,
        )
        strict_cfg = JarvisConfig(self.config.devices, strict_policy, self.config.brain)
        strict_orch = JarvisOrchestrator(strict_cfg, self.executor, create_brain("mock"))
        strict_hub = GadgetHub(strict_orch)
        strict_orch.alert_sender = strict_hub.build_screen_alert_sender("screen-01")

        # Offline screen device -> fail-closed 503
        res_off = strict_orch.execute_action(
            actor="brain:mock",
            action="ha.control",
            params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
        )
        self.assertFalse(res_off["ok"])
        self.assertEqual(res_off["status"], 503)

        # Online screen device receives confirm_tier2 card (no token/code leaked in card body)
        strict_srv = create_server(strict_orch, host="127.0.0.1", port=0, executor_name="mock", gadget_hub=strict_hub)
        strict_port = strict_srv.server_address[1]
        st_thread = threading.Thread(target=strict_srv.serve_forever, daemon=True)
        st_thread.start()
        try:
            ws = connect_websocket("127.0.0.1", strict_port, "/v1/gadget/ws")
            try:
                ws.send_text(json.dumps(_hello("screen-01", "living", screen=True)))
                ws.recv_frame()  # welcome
                _wait_online(strict_hub, "screen-01")

                res_on = strict_orch.execute_action(
                    actor="brain:mock",
                    action="ha.control",
                    params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
                )
                self.assertEqual(res_on["status"], 202)
                self.assertTrue(res_on["pending_confirm"])
                self.assertNotIn("code", res_on)
                _, card_raw = ws.recv_frame()
                card = json.loads(card_raw.decode("utf-8"))
                self.assertEqual(card["kind"], "confirm_tier2")
                self.assertEqual(card["confirm_id"], res_on["confirm_id"])
            finally:
                ws.close()
        finally:
            strict_srv.shutdown()
            strict_srv.server_close()
            st_thread.join(timeout=3)

        # Xiaozhi MCP audit actor attribution
        ws_xz = connect_websocket(
            "127.0.0.1",
            self.port,
            "/v1/xiaozhi/ws",
            headers={**self.headers, "Device-Id": "esp32-audit"},
        )
        try:
            ws_xz.send_text(json.dumps({"type": "hello", "transport": "websocket"}))
            ws_xz.recv_frame()
            ws_xz.send_text(json.dumps({
                "type": "mcp",
                "payload": {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": "home_list_devices", "arguments": {}},
                },
            }))
            ws_xz.recv_frame()
            entries = self.orchestrator.audit.recent(10)
            self.assertTrue(any(e.get("actor") == "xiaozhi:esp32-audit" and e.get("action") == "devices.list" for e in entries))
        finally:
            ws_xz.close()


if __name__ == "__main__":
    unittest.main()
