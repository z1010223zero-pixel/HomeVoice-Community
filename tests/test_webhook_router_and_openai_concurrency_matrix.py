import io
import json
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Barrier, Event
from unittest.mock import Mock, patch

from examples.webhook_push import push_example as webhook
from homevoice import mcp_bridge as mcp
from homevoice.config import Config
from homevoice.openai_endpoint import extract_user_text
from homevoice.router import Session


class RouterTests(unittest.TestCase):
    config = Config({"卧室灯": ["demo.light"]}, frozenset({"demo.light"}), True)

    def test_inflight_duplicate_waits_for_completed_result(self):
        entered, release, retrying = Event(), Event(), Event()

        def respond(text):
            entered.set()
            self.assertTrue(release.wait(5))
            return "好的"

        session = Session(self.config, Mock(respond=respond))

        def retry():
            retrying.set()
            return session.turn("a", "讲个笑话")

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(session.turn, "a", "讲个笑话")
            try:
                self.assertTrue(entered.wait(2))
                second = pool.submit(retry)
                self.assertTrue(retrying.wait(2))
                with self.assertRaises(FutureTimeout):
                    second.result(timeout=0.1)
            finally:
                release.set()
            self.assertIs(first.result(), second.result())
            self.assertEqual(second.result().reply, "好的")
        self.assertEqual(session.chat_calls, 1)

    def test_parallel_control_collisions_and_distinct_ids(self):
        session = Session(self.config)
        barrier = Barrier(12)

        def dispatch(i):
            barrier.wait(timeout=5)
            return session.turn("same" if i < 8 else str(i), "打开卧室灯" if i % 2 else "关闭卧室灯")

        with ThreadPoolExecutor(12) as pool:
            futures = [pool.submit(dispatch, i) for i in range(12)]
        self.assertEqual(sum(isinstance(f.exception(), ValueError) for f in futures[:8]), 4)
        self.assertEqual(len({f.result() for f in futures[:8] if not f.exception()}), 1)
        self.assertTrue(all(f.result().route == "control" for f in futures[8:]))
        self.assertEqual(session.writes, 5)
        with self.assertRaises(ValueError):
            session.turn("8", "关闭卧室灯", uncertain=True)


class RpcTests(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.backend.run_tool_call.return_value = {"ok": True, "reply": "收到🌙"}
        self.args = {"楼层": [{"设备": "灯🌙"}]}
        self.msg = {"jsonrpc": "2.0", "id": "请求", "method": "tools/call",
                    "params": {"name": "home_list_devices", "arguments": self.args}}

    def test_nested_unicode_round_trip(self):
        result = mcp.handle_rpc_message(self.msg, self.backend)
        self.assertEqual(result["id"], "请求")
        self.assertEqual(json.loads(result["result"]["content"][0]["text"])["reply"], "收到🌙")
        self.assertEqual(self.backend.run_tool_call.call_args.args[0].arguments, self.args)

    def test_notifications_stay_silent(self):
        for method in ("unknown", "notifications/custom", "tools/list", "initialize", "tools/call"):
            for extra in ({}, {"id": None}):
                self.assertIsNone(mcp.handle_rpc_message({"jsonrpc": "2.0", "method": method, **extra}, self.backend))
        self.backend.run_tool_call.assert_not_called()

    def test_invalid_frames_do_not_dispatch(self):
        for msg in ([], dict(self.msg, jsonrpc="1.0"), dict(self.msg, id="\ud800"),
                    dict(self.msg, extra="灯" * 22000)):
            self.assertEqual(mcp.handle_rpc_message(msg, self.backend)["error"]["code"], -32600)
        self.backend.run_tool_call.assert_not_called()

    def test_stdio_drains_oversize_and_recovers_after_recursion(self):
        good = json.dumps(self.msg, ensure_ascii=False).encode()
        deep = json.dumps(dict(self.msg, extra=None)).replace("null", "[" * 80 + "]" * 80).encode()
        data = b"\n".join([b" " * 70000 + good, deep, b"[" * 20000, b"\xff", good])
        output = io.StringIO()
        with patch.object(sys, "argv", ["mcp"]), patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))), \
                patch.object(sys, "stdout", output), patch.object(mcp, "build_orchestrator_from_env",
                                                               return_value=(self.backend, None)):
            mcp.main()
        replies = list(map(json.loads, output.getvalue().splitlines()))
        self.assertEqual([r["error"]["code"] for r in replies[:-1]], [-32700, -32600, -32700, -32700])
        self.assertEqual(replies[-1]["id"], "请求")
        self.backend.run_tool_call.assert_called_once()


class MessageTests(unittest.TestCase):
    def test_bad_followup_never_replays_old_command(self):
        old = {"role": "user", "content": "打开卧室灯"}
        for content in (None, {}, 1, " ", [], [{"type": "text", "text": 1}],
                        [{"type": "text", "text": "开灯"}, None]):
            with self.assertRaises(ValueError):
                extract_user_text([old, {"role": "user", "content": content}])
        for role in ("assistant", "system", "unknown", "USER", [], None):
            with self.assertRaises(ValueError):
                extract_user_text([old, {"role": role, "content": "hi"}])

    def test_invalid_history_and_tool_calls(self):
        user = {"role": "user", "content": "你好"}
        for bad in (None, {}, "text", {"role": "bad"}, {"role": "tool"}, dict(user, function_call={})):
            with self.assertRaises(ValueError):
                extract_user_text([bad, user])
        for calls in ("bad", {}, [None], [{"function": {"arguments": []}}]):
            with self.assertRaises(ValueError):
                extract_user_text([{"role": "assistant", "tool_calls": calls}, user])
        self.assertEqual(extract_user_text([{"role": "assistant", "content": "hi"}, user]), "你好")

    def test_tool_history_is_data_only(self):
        fn = {"name": "home_list_devices", "arguments": "{}"}
        call = {"type": "function", "id": "a", "function": fn}
        history = [{"role": "assistant", "tool_calls": [call]},
                   {"role": "tool", "tool_call_id": "a", "content": "打开卧室灯"}]
        user = {"role": "user", "content": "你好"}
        self.assertEqual(extract_user_text(history + [user]), "你好")
        for args in ([], "[]", "{", "null"):
            fn["arguments"] = args
            with self.assertRaises(ValueError):
                extract_user_text(history + [user])


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.marker = "private-fixture"
        self.origin = "https://example.invalid"
        self.env = dict(GATEWAY_URL=self.origin, DEVICE_ID="desk", PUSH_TOKEN=self.marker)

    def test_origin_and_header_fail_before_connect(self):
        with patch.object(webhook, "HTTPSConnection") as tls, patch.object(webhook, "HTTPConnection") as plain:
            for suffix in (":" + self.marker, ":", ":0", "?", "#", "%0a", "\x7f", "\r\n", "\u00a0"):
                with self.assertRaises(ValueError) as caught:
                    webhook.push(self.origin + suffix, "desk", self.marker, "hi", "key")
                self.assertIsNone(caught.exception.__context__)
                self.assertFalse(self.marker in str(caught.exception))
            for bad in ("\r\nX:1", "\x7f", " ", "\t", "雪"):
                with self.assertRaises(ValueError):
                    webhook.push(self.origin, "desk", self.marker + bad, "hi", "key")
            tls.assert_not_called()
            plain.assert_not_called()

    def test_cli_redacts_unrecognized_arguments_and_bad_response(self):
        argv = ["push", "hi", "--idempotency-key", "key"]
        with patch.dict(os.environ, self.env), patch.object(webhook, "HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps([self.marker]).encode()
            for extra in (["--priority", self.marker], ["--" + self.marker], []):
                output = io.StringIO()
                with patch.object(sys, "argv", argv + extra), patch.object(sys, "stderr", output), \
                        patch.object(sys, "stdout", output), self.assertRaises(SystemExit) as caught:
                    webhook.main()
                self.assertEqual(caught.exception.code, 2 if extra else 1)
                self.assertFalse(self.marker in output.getvalue())
            connect.assert_called_once()
