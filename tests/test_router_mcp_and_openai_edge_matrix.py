import json
import tempfile
import unittest
from pathlib import Path

from homevoice.brains import create_brain
from homevoice.config import load as load_sim_config
from homevoice.executors import MockHomeExecutor
from homevoice.jarvis import JarvisOrchestrator
from homevoice.mcp_bridge import handle_rpc_message
from homevoice.openai_endpoint import (
    build_chat_completion_response,
    build_models_response,
    extract_user_text,
    iter_sse_chunks,
)
from homevoice.router import Session
from homevoice.security import load_jarvis_config


class _TimeoutChat:
    def respond(self, text: str) -> str:
        raise TimeoutError("simulated timeout")


class _FixedChat:
    def respond(self, text: str) -> str:
        return "好的，已收到"


class RouterMcpOpenAiEdgeMatrixTests(unittest.TestCase):
    def setUp(self):
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(self.config.devices)
        self.orchestrator = JarvisOrchestrator(self.config, self.executor, create_brain("mock"))

    def test_mcp_bridge_rejects_invalid_ids_methods_and_notification_tool_calls(self):
        secret = "SuperSecretMethodCanary71"

        # Invalid JSON-RPC id types must return -32600 with id=None.
        for bad_id in (True, False, 1.5, {}, []):
            with self.subTest(bad_id=bad_id):
                resp = handle_rpc_message(
                    {"jsonrpc": "2.0", "id": bad_id, "method": "tools/list"},
                    self.orchestrator,
                )
                self.assertEqual(resp["id"], None)
                self.assertEqual(resp["error"]["code"], -32600)

        # Missing / non-string / blank method with valid id returns -32600.
        for bad_method in (None, "", "   ", 123, ["tools/list"]):
            with self.subTest(bad_method=bad_method):
                resp = handle_rpc_message(
                    {"jsonrpc": "2.0", "id": 7, "method": bad_method},
                    self.orchestrator,
                )
                self.assertEqual(resp["id"], 7)
                self.assertEqual(resp["error"]["code"], -32600)

        # Notification tools/call (missing id or null id) must NEVER execute.
        for notif in (
            {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "params": {"name": "home_control_device", "arguments": {"entity_id": "light.living_room_main", "service": "turn_on"}},
            },
            {
                "jsonrpc": "2.0",
                "id": None,
                "method": "tools/call",
                "params": {"name": "home_control_device", "arguments": {"entity_id": "light.living_room_main", "service": "turn_on"}},
            },
        ):
            self.assertIsNone(handle_rpc_message(notif, self.orchestrator))
        self.assertEqual(self.executor.write_count, 0)

        # Malformed tools/call params return -32602 without calling executor.
        for bad_params in (
            None,
            "not-a-dict",
            {},
            {"name": ""},
            {"name": "   "},
            {"name": 123},
            {"name": "home_list_devices", "arguments": []},
            {"name": "home_list_devices", "arguments": "bad"},
        ):
            with self.subTest(bad_params=bad_params):
                resp = handle_rpc_message(
                    {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": bad_params},
                    self.orchestrator,
                )
                self.assertEqual(resp["error"]["code"], -32602)
        self.assertEqual(self.executor.write_count, 0)

        # Unknown method must return -32601 WITHOUT echoing secret method text.
        unknown = handle_rpc_message(
            {"jsonrpc": "2.0", "id": "u1", "method": f"x/{secret}"},
            self.orchestrator,
        )
        self.assertEqual(unknown["id"], "u1")
        self.assertEqual(unknown["error"]["code"], -32601)
        self.assertNotIn(secret, json.dumps(unknown, ensure_ascii=False))

        # Unknown tool name and forbidden device return isError=True.
        unk_tool = handle_rpc_message(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
            self.orchestrator,
        )
        self.assertTrue(unk_tool["result"]["isError"])

        forbidden = handle_rpc_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "home_control_device", "arguments": {"entity_id": "lock.front_door", "service": "turn_on"}},
            },
            self.orchestrator,
        )
        self.assertTrue(forbidden["result"]["isError"])
        self.assertEqual(self.executor.write_count, 0)

    def test_openai_endpoint_edge_cases(self):
        for bad_msgs in (
            None,
            "hello",
            [],
            ["not-a-dict"],
            [{"role": "system", "content": "sys"}],
            [{"role": "assistant", "content": "hi"}],
            [{"role": "user", "content": "   "}],
            [{"role": "user", "content": [{"type": "image_url", "url": "https://example.invalid/a.png"}]}],
            [{"role": "user", "content": [{"type": "text", "text": "   "}]}],
        ):
            with self.subTest(bad_msgs=bad_msgs):
                with self.assertRaises(ValueError):
                    extract_user_text(bad_msgs)

        # Multimodal user content extracts only non-empty text blocks.
        text = extract_user_text(
            [
                {"role": "user", "content": "earlier"},
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "url": "https://example.invalid/a.png"},
                        {"type": "text", "text": "打开客厅灯"},
                        {"type": "text", "text": "谢谢"},
                    ],
                },
            ]
        )
        self.assertEqual(text, "打开客厅灯 谢谢")

        # Provider list strips whitespace, drops non-strings/blanks, and deduplicates.
        models = build_models_response(["  mock  ", "", "   ", None, 42, "mock", "homevoice-jarvis", "doubao"])
        ids = [item["id"] for item in models["data"]]
        self.assertEqual(ids, ["homevoice-jarvis", "mock", "doubao"])

        # Completion payload and SSE chunks contract.
        comp = build_chat_completion_response(
            model="homevoice-jarvis",
            reply="已完成",
            completion_id="cmpl-1",
            meta={"route": "local_control"},
        )
        self.assertEqual(comp["object"], "chat.completion")
        self.assertEqual(comp["choices"][0]["message"]["content"], "已完成")
        self.assertEqual(comp["homevoice"]["route"], "local_control")

        chunks = iter_sse_chunks(model="homevoice-jarvis", reply="你好", completion_id="cmpl-2")
        self.assertEqual(chunks[-1], b"data: [DONE]\n\n")
        first = json.loads(chunks[0].decode("utf-8").removeprefix("data: ").strip())
        last = json.loads(chunks[1].decode("utf-8").removeprefix("data: ").strip())
        self.assertEqual(first["choices"][0]["delta"]["content"], "你好")
        self.assertEqual(last["choices"][0]["finish_reason"], "stop")

    def test_router_session_and_sim_config_edge_cases(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "sim.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "devices": {
                            "demo.light_a": ["卧室灯", "台灯"],
                            "demo.light_b": ["台灯"],
                        },
                        "allow": ["demo.light_a", "demo.light_b"],
                        "mock_chat": True,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            cfg = load_sim_config(cfg_path)
            session = Session(cfg, chat=_FixedChat())

            # Non-string / blank key or text rejected.
            for k, txt in (("", "hi"), ("   ", "hi"), (None, "hi"), (123, "hi"), ("t1", ""), ("t1", "   "), ("t1", None)):
                with self.subTest(k=k, txt=txt):
                    with self.assertRaises(ValueError):
                        session.turn(k, txt)

            # Negative intent and ambiguous alias produce zero writes.
            r_neg = session.turn("neg1", "不要打开卧室灯")
            self.assertNotEqual(r_neg.route, "control")
            r_amb = session.turn("amb1", "打开台灯")
            self.assertNotEqual(r_amb.route, "control")
            self.assertEqual(session.writes, 0)

            # Idempotent retry keeps writes == 1; conflicting reuse raises ValueError.
            r1 = session.turn("ok1", "打开卧室灯")
            self.assertEqual(r1.route, "control")
            self.assertEqual(session.writes, 1)
            r1_dup = session.turn("ok1", "打开卧室灯")
            self.assertEqual(r1_dup, r1)
            self.assertEqual(session.writes, 1)
            with self.assertRaises(ValueError):
                session.turn("ok1", "关闭卧室灯")

            # Chat timeout returns timeout without crashing or writing.
            timeout_sess = Session(cfg, chat=_TimeoutChat())
            res_t = timeout_sess.turn("chat1", "给我讲个笑话")
            self.assertEqual(res_t.route, "timeout")
            self.assertEqual(timeout_sess.writes, 0)

            # Invalid simulator config shapes rejected.
            bad_configs = [
                '{"devices": {}, "devices": {}}',  # duplicate JSON key
                json.dumps({"devices": {"demo.light_a": ["灯", "灯"]}, "allow": []}),  # duplicate alias on same device
                json.dumps({"devices": {"demo.light_a": ["灯"]}, "allow": ["demo.unknown"]}),  # unknown allow entry
                json.dumps({"devices": {"bad-id": ["灯"]}, "allow": []}),  # invalid mock ID
                json.dumps({"devices": {"demo.light_a": ["lamp"]}, "allow": []}),  # non-Chinese alias
            ]
            for idx, payload in enumerate(bad_configs):
                with self.subTest(bad_config=idx):
                    bad_path = Path(td) / f"bad-{idx}.json"
                    bad_path.write_text(payload, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_sim_config(bad_path)


if __name__ == "__main__":
    unittest.main()
