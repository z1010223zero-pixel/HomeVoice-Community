import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gateway_server import build_orchestrator_from_env, create_server, validate_gateway_security
from homevoice.jarvis import JarvisOrchestrator
from homevoice.mcp_bridge import handle_rpc_message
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


class GatewayAndMcpTests(unittest.TestCase):
    def setUp(self):
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(self.config.devices)
        self.orchestrator = JarvisOrchestrator(self.config, self.executor, create_brain("mock"))
        self.server = create_server(self.orchestrator, host="127.0.0.1", port=0, executor_name="mock")
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_console_health_chat_confirm_and_audit(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("HomeVoice Jarvis Console", html)

        status, health = _http_json("GET", self.base + "/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])
        self.assertTrue(health["audit_valid"])

        status, chat_local = _http_json("POST", self.base + "/v1/chat", {"text": "打开客厅灯"})
        self.assertEqual(status, 200)
        self.assertEqual(chat_local["route"], "local_control")
        self.assertEqual(chat_local["brain_calls"], 0)

        status, chat_t2 = _http_json("POST", self.base + "/v1/chat", {"text": "打开鱼缸加热棒"})
        self.assertEqual(status, 200)
        pending = chat_t2["action_result"] if "action_result" in chat_t2 else chat_t2["tool_results"][0]
        self.assertTrue(pending["pending_confirm"])

        status, bad_confirm = _http_json(
            "POST",
            f"{self.base}/v1/confirm/{pending['confirm_id']}",
            {"approve": "false", "code": pending["code"]},
        )
        self.assertEqual(status, 400)
        self.assertFalse(bad_confirm["ok"])
        self.assertEqual(bad_confirm["reason"], "approve_must_be_boolean")

        status, ok_confirm = _http_json(
            "POST",
            f"{self.base}/v1/confirm/{pending['confirm_id']}",
            {"approve": True, "code": pending["code"]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(ok_confirm["ok"])

        status, audit = _http_json("GET", self.base + "/v1/audit/recent?limit=10")
        self.assertEqual(status, 200)
        self.assertTrue(audit["chain_valid"])
        self.assertEqual(audit["count"], 3)

    def test_chat_idempotency_and_conflict_http_409(self):
        status, r1 = _http_json(
            "POST",
            self.base + "/v1/chat",
            {"text": "打开客厅灯", "session_id": "http-s1", "turn_id": "t1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(r1["route"], "local_control")
        self.assertEqual(self.executor.write_count, 1)

        status, r2 = _http_json(
            "POST",
            self.base + "/v1/chat",
            {"text": "打开客厅灯", "session_id": "http-s1", "turn_id": "t1"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(r2.get("replayed"))
        self.assertEqual(self.executor.write_count, 1)

        status, conflict = _http_json(
            "POST",
            self.base + "/v1/chat",
            {"text": "关闭客厅灯", "session_id": "http-s1", "turn_id": "t1"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "turn_id_conflict")

    def test_chat_actor_conflict(self):
        url = self.base + "/v1/chat"
        body = {"text": "打开客厅灯", "session_id": "s", "turn_id": "t", "actor": "alice"}
        status, first = _http_json("POST", url, body)
        self.assertEqual(status, 200)
        self.assertEqual(_http_json("POST", url, body), (200, dict(first, replayed=True)))
        status, conflict = _http_json("POST", url, dict(body, actor="bob"))
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "turn_id_conflict")
        self.assertEqual(self.executor.write_count, 1)

    def test_chat_invalid_text_never_dispatches(self):
        self.orchestrator.executor = Mock(wraps=self.executor)
        self.orchestrator.brain = Mock(wraps=self.orchestrator.brain)
        for body in [{}, *({"text": value} for value in (None, 123, [], {}, True, False, "", "   "))]:
            with self.subTest(body=body):
                status, _ = _http_json("POST", self.base + "/v1/chat", body)
                self.assertEqual(status, 400)
        self.assertEqual(self.orchestrator.brain.mock_calls, [])
        self.assertEqual(self.orchestrator.executor.mock_calls, [])

    def test_uniform_bearer_auth_across_all_v1_endpoints(self):
        token = "test-gateway-token-123"
        auth_server = create_server(self.orchestrator, host="127.0.0.1", port=0, api_token=token, executor_name="mock")
        auth_port = auth_server.server_address[1]
        auth_base = f"http://127.0.0.1:{auth_port}"
        auth_thread = threading.Thread(target=auth_server.serve_forever, daemon=True)
        auth_thread.start()
        try:
            # Without token: all /v1/* endpoints must return 401.
            self.assertEqual(_http_json("GET", auth_base + "/v1/audit/recent")[0], 401)
            self.assertEqual(_http_json("POST", auth_base + "/v1/chat", {"text": "打开客厅灯"})[0], 401)
            self.assertEqual(_http_json("POST", auth_base + "/v1/action", {"action": "devices.list", "params": {}})[0], 401)
            self.assertEqual(_http_json("POST", auth_base + "/v1/confirm/abc", {"approve": False, "code": "000000"})[0], 401)

            # Wrong token also returns 401.
            bad_hdr = {"Authorization": "Bearer wrong-token"}
            self.assertEqual(_http_json("POST", auth_base + "/v1/chat", {"text": "打开客厅灯"}, headers=bad_hdr)[0], 401)

            # Valid token succeeds across endpoints.
            ok_hdr = {"Authorization": f"Bearer {token}"}
            self.assertEqual(_http_json("POST", auth_base + "/v1/chat", {"text": "打开客厅灯"}, headers=ok_hdr)[0], 200)
            self.assertEqual(_http_json("POST", auth_base + "/v1/action", {"action": "devices.list", "params": {}}, headers=ok_hdr)[0], 200)
            self.assertEqual(_http_json("GET", auth_base + "/v1/audit/recent", headers=ok_hdr)[0], 200)
            self.assertEqual(_http_json("POST", auth_base + "/v1/confirm/missing", {"approve": False, "code": "000000"}, headers=ok_hdr)[0], 400)
        finally:
            auth_server.shutdown()
            auth_server.server_close()
            auth_thread.join(timeout=3)

    def test_production_isolation_and_non_loopback_bind_guards(self):
        # HA mode refuses allow_inline_demo_confirm=True.
        with self.assertRaises(ValueError):
            validate_gateway_security(
                executor_name="homeassistant",
                host="127.0.0.1",
                api_token="tok",
                allow_inline_demo_confirm=True,
            )
        with self.assertRaises(ValueError):
            build_orchestrator_from_env(Path("examples/jarvis.example.json"), executor_override="homeassistant")

        # Non-loopback bind without token is rejected by default.
        with self.assertRaises(ValueError):
            validate_gateway_security(
                executor_name="mock",
                host="0.0.0.0",
                api_token="",
                allow_inline_demo_confirm=True,
                allow_unauthenticated_mock_demo=False,
            )
        # Flag never bypasses auth in homeassistant mode.
        with self.assertRaises(ValueError):
            validate_gateway_security(
                executor_name="homeassistant",
                host="0.0.0.0",
                api_token="",
                allow_inline_demo_confirm=False,
                allow_unauthenticated_mock_demo=True,
            )
        # Allowed only for explicit mock demo.
        validate_gateway_security(
            executor_name="mock",
            host="0.0.0.0",
            api_token="",
            allow_inline_demo_confirm=True,
            allow_unauthenticated_mock_demo=True,
        )

    def test_tier2_webhook_fail_closed_503_via_http(self):
        strict_policy = PolicyConfig(
            read_entities=self.config.policy.read_entities,
            safe_control_entities=self.config.policy.safe_control_entities,
            confirm_required_entities=self.config.policy.confirm_required_entities,
            protected_entities=self.config.policy.protected_entities,
            allow_inline_demo_confirm=False,
        )
        strict_cfg = JarvisConfig(self.config.devices, strict_policy, self.config.brain)
        strict_orch = JarvisOrchestrator(
            strict_cfg,
            MockHomeExecutor(self.config.devices),
            create_brain("mock"),
            alert_sender=lambda _: False,
        )
        srv = create_server(strict_orch, host="127.0.0.1", port=0, api_token="t", executor_name="mock")
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            status, body = _http_json(
                "POST",
                f"http://127.0.0.1:{port}/v1/action",
                {"action": "ha.control", "params": {"entity_id": "switch.aquarium_heater", "service": "turn_on"}},
                headers={"Authorization": "Bearer t"},
            )
            self.assertEqual(status, 503)
            self.assertFalse(body["ok"])
            self.assertNotIn("code", body)
            self.assertEqual(body["error"], "alert_delivery_failed")
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=3)

    def test_mcp_bridge_rpc_flow(self):
        init = handle_rpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, self.orchestrator)
        self.assertEqual(init["result"]["serverInfo"]["name"], "homevoice-jarvis-gateway")

        self.assertIsNone(handle_rpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}, self.orchestrator))

        listed = handle_rpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, self.orchestrator)
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        self.assertEqual(tool_names, ["home_list_devices", "home_get_state", "home_control_device"])

        safe_call = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "home_control_device", "arguments": {"entity_id": "light.living_room_main", "service": "turn_on"}},
            },
            self.orchestrator,
        )
        self.assertFalse(safe_call["result"]["isError"])
        safe_body = json.loads(safe_call["result"]["content"][0]["text"])
        self.assertTrue(safe_body["ok"])

        blocked_call = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "home_control_device", "arguments": {"entity_id": "lock.front_door", "service": "turn_on"}},
            },
            self.orchestrator,
        )
        self.assertTrue(blocked_call["result"]["isError"])
        blocked_body = json.loads(blocked_call["result"]["content"][0]["text"])
        self.assertEqual(blocked_body["tier"], "TIER_X_FORBIDDEN")


if __name__ == "__main__":
    unittest.main()
