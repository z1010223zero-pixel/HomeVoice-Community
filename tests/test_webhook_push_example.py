import json
import threading
import unittest
from http.client import HTTPException
from unittest.mock import Mock

from examples.webhook_push.push_example import push
from homevoice.gadget_hub import GadgetHub
from homevoice.gateway_server import create_server


class WebhookPushTests(unittest.TestCase):
    def setUp(self):
        orchestrator = Mock()
        orchestrator.config.policy.allow_inline_demo_confirm = False
        self.hub = GadgetHub(orchestrator, urgent_push_agents=set())
        self.device = Mock(dnd_active=False)
        self.device.hello.capabilities.proactive_push = True
        self.hub._devices["<DEVICE_ID>"] = self.device
        server = create_server(orchestrator, port=0, api_token="<PUSH_TOKEN>", gadget_hub=self.hub)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        self.args = (self.origin, "<DEVICE_ID>", "<PUSH_TOKEN>", "完成 ✓", "<EVENT_ID>")

    def test_event_key_is_forwarded_without_gateway_deduplication(self):
        for _ in range(2):
            result = push(*self.args, priority="low")
            self.assertTrue(result["spoken"])
            self.assertEqual(result["push_id"], "<EVENT_ID>")
        self.assertEqual(self.device.send_json.call_count, 2)
        frame = self.device.send_json.call_args.args[0]
        self.assertEqual(frame["type"], "proactive_push")
        self.assertEqual(frame["speak_text"], "完成 ✓")
        self.assertEqual(frame["source_agent"], "webhook")
        self.assertEqual(frame["priority"], "low")
        self.assertIs(frame["respect_dnd"], True)
        self.assertNotIn("<PUSH_TOKEN>", json.dumps(frame))

    def test_dnd_and_urgent_policy(self):
        self.device.dnd_active = True
        result = push(*self.args)
        self.assertTrue(result["suppressed_by_dnd"])
        self.assertFalse(result["spoken"])
        with self.assertRaisesRegex(HTTPException, "403"):
            push(*self.args, priority="urgent")
        self.device.send_json.assert_not_called()

    def test_bad_bearer_is_rejected(self):
        with self.assertRaisesRegex(HTTPException, "401"):
            push(self.origin, "<DEVICE_ID>", "<INVALID_TOKEN>", "Done", "<EVENT_ID>")
        self.device.send_json.assert_not_called()
