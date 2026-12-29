import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.mcp_bridge import handle_rpc_message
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
