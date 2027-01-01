"""Offline Chinese conversations over the loopback HTTP and gadget gateways."""

import json
import threading
import unittest
from pathlib import Path

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gadget_hub import GadgetHub, connect_websocket
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import load_jarvis_config
from tests.test_gadget_hub import _http_json, _sample_hello, _wait_for_device


class OfflineScenarios(unittest.TestCase):
    def setUp(self):
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(config.devices)
        app = JarvisOrchestrator(config, self.executor, create_brain("mock"))
        hub = GadgetHub(app, urgent_push_agents={"pager"})
        server = create_server(app, port=0, gadget_hub=hub)
        self.addCleanup(server.server_close)
        self.host, self.port = server.server_address
        self.base = f"http://{self.host}:{self.port}"
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)

    def post(self, path, payload, expected=200):
        status, result = _http_json("POST", self.base + path, payload)
        self.assertEqual(status, expected, path)
        return result

    def chat(self, turn, text):
        return self.post("/v1/chat", {"session_id": "offline", "turn_id": turn, "text": text})

    def test_approve_once_then_cancel_a_second_request(self):
        def resolve(request, approve, expected=200):
            return self.post(
                "/v1/confirm/" + request["confirm_id"],
                {"approve": approve, "code": request["code"]},
                expected,
            )

        start = self.chat("start", "打开鱼缸加热棒")["action_result"]
        self.assertTrue(start["pending_confirm"])
        self.assertEqual(self.executor.write_count, 0)
        self.assertTrue(resolve(start, True)["ok"])
        self.assertEqual(self.executor.write_count, 1)
        self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "on")

        retry = self.chat("start", "打开鱼缸加热棒")
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["action_result"]["confirm_id"], start["confirm_id"])
        stop = self.chat("stop", "关闭鱼缸加热棒")["action_result"]
        self.assertTrue(stop["pending_confirm"])
        self.assertNotEqual(start["confirm_id"], stop["confirm_id"])
        self.assertEqual(resolve(start, True, 400)["reason"], "not_found_or_expired")
        self.assertEqual(resolve(stop, False)["reason"], "rejected_by_user")
        self.assertEqual(resolve(stop, True, 400)["reason"], "not_found_or_expired")
        self.assertEqual(self.executor.write_count, 1)
        self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "on")

    def test_dnd_card_then_only_allowlisted_urgent_speech(self):
        ws = connect_websocket(self.host, self.port)
        self.addCleanup(ws.close)

        def receive():
            return json.loads(ws.recv_frame()[1])

        ws.send_text(json.dumps(_sample_hello("desk")))
        self.assertEqual(receive()["type"], "welcome")
        _wait_for_device(self.base, {}, "desk")
        self.assertTrue(self.post("/v1/devices/desk/dnd", {"dnd_active": True})["dnd_active"])
        quiet = self.post("/v1/push", {
            "room": "study", "source_agent": "routine", "respect_dnd": True,
            "speak_text": "洗衣完成", "card": {"body": "洗衣完成"},
        })
        self.assertTrue(quiet["suppressed_by_dnd"])
        self.assertFalse(quiet["spoken"])
        card = receive()
        self.assertEqual((card["type"], card["body"]), ("ui_card", "洗衣完成"))

        urgent = {"room": "study", "priority": "urgent", "respect_dnd": False}
        denied = self.post("/v1/push", dict(urgent, source_agent="routine", speak_text="请起床"), 403)
        self.assertEqual(denied["error"], "urgent_push_forbidden")
        allowed = self.post("/v1/push", dict(urgent, source_agent="pager", speak_text="厨房漏水"))
        self.assertTrue(allowed["spoken"])
        self.assertFalse(allowed["suppressed_by_dnd"])
        # The next frame must belong to the allowed request, with no intervening speech.
        push = receive()
        self.assertEqual(push["type"], "proactive_push")
        self.assertEqual(push["push_id"], allowed["push_id"])
        self.assertEqual(push["speak_text"], "厨房漏水")

    def test_room_temperatures_survive_negative_followups(self):
        def temperature(room):
            return self.executor.get_state(f"climate.{room}_ac")["attributes"]["temperature"]

        bedroom = self.executor.get_state("climate.master_ac")
        self.chat("living", "客厅空调调到26度")
        self.assertEqual(self.executor.write_count, 1)
        self.assertEqual(self.executor.get_state("climate.master_ac"), bedroom)
        self.assertEqual(temperature("living"), 26)
        self.chat("bedroom", "主卧空调调到24度")
        self.assertEqual(self.executor.write_count, 2)
        self.assertEqual((temperature("living"), temperature("master")), (26, 24))
        for turn, text in (("keep", "不要把客厅空调调到20度"), ("stay", "不要关闭主卧空调")):
            with self.subTest(text=text):
                result = self.chat(turn, text)
                self.assertEqual(result["route"], "reject")
                self.assertEqual(result["brain_calls"], 0)
                self.assertEqual(self.executor.write_count, 2)
                self.assertEqual((temperature("living"), temperature("master")), (26, 24))
