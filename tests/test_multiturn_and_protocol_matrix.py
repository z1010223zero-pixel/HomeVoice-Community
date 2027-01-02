"""Offline turn, confirmation and gadget protocol boundary tests."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import time
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gadget_hub import GadgetHub
from homevoice.gadget_hub.hub import ConnectedGadget
from homevoice.gadget_hub.protocol import parse_hello
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import load_jarvis_config
from tests.test_gadget_hub import _sample_hello


class TurnMatrix(unittest.TestCase):
    def setUp(self):
        config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(config.devices)
        self.app = JarvisOrchestrator(config, self.executor, create_brain("mock"))

    def test_chinese_utterances(self):
        for text, route in (
            ("打开客厅登", "clarify"),
            ("打开客听灯", "clarify"),
            ("打开客厅灯？", "clarify"),
            ("打开客厅灯💡", "clarify"),
            ("不要打开客厅灯🙅", "reject"),
            (" \t　\n", "invalid"),
            ("打开客厅灯！", "local_control"),
            ("　打开 客厅灯\t", "local_control"),
        ):
            with self.subTest(text=text):
                before = self.executor.write_count
                result = self.app.handle_text(text)
                self.assertEqual(result["route"], route)
                self.assertEqual(result["brain_calls"], 0)
                self.assertEqual(self.executor.write_count - before, int(route == "local_control"))
                if route == "local_control":
                    action = result["action_result"]
                    self.assertEqual(action["entity_id"], "light.living_room_main")
                    self.assertEqual(action["state"], "on")

    def test_concurrent_rooms_share_turn_numbers_with_retries(self):
        rooms = {"living": "客厅", "master": "主卧"}
        start = Barrier(4, timeout=5)

        def submit(room):
            start.wait()
            return self.app.handle_text(
                f"{rooms[room]}空调调到{targets[room]}度", session_id=room, turn_id=turn
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            for turn, targets in (("first", {"living": 23, "master": 27}),
                                  ("next", {"living": 25, "master": 22})):
                results = list(pool.map(submit, list(rooms) * 2))
                for index, room in enumerate(rooms):
                    pair = results[index::2]
                    originals = [r for r in pair if not r.get("replayed")]
                    self.assertEqual(len(originals), 1)
                    self.assertTrue(originals[0]["ok"])
                    state = self.executor.get_state(f"climate.{room}_ac")
                    self.assertEqual(state["attributes"]["temperature"], targets[room])
        self.assertEqual(self.executor.write_count, 4)

    @patch("homevoice.security.time")
    def test_tier2_replay_does_not_extend_expiry_or_repeat_approval(self, clock):
        def request(turn):
            return self.app.handle_text("打开鱼缸加热棒", session_id="desk", turn_id=turn)

        def approve(item):
            return self.app.confirm_action(item["confirm_id"], approve=True, code=item["code"])

        clock.monotonic.return_value = 100
        pending = request("first")["action_result"]
        self.assertTrue(pending["pending_confirm"])
        clock.monotonic.return_value = 159
        retry = request("first")
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["action_result"]["confirm_id"], pending["confirm_id"])
        clock.monotonic.return_value = 160
        self.assertEqual(approve(pending)["reason"], "not_found_or_expired")
        self.assertTrue(request("first")["replayed"])
        self.assertEqual(self.executor.write_count, 0)

        fresh = request("next")["action_result"]
        self.assertNotEqual(fresh["confirm_id"], pending["confirm_id"])
        clock.monotonic.return_value = 219
        self.assertTrue(approve(fresh)["ok"])
        self.assertEqual(approve(fresh)["reason"], "not_found_or_expired")
        self.assertEqual(self.executor.write_count, 1)

    def test_remote_explicit_power_commands_are_idempotent(self):
        entity = "remote.living_tv"
        for command, expected in (
            ("turn_on", "on"), ("turn_on", "on"), ("turn_off", "off"),
            ("turn_off", "off"), ("power", "on"), ("power", "off"),
        ):
            with self.subTest(command=command, expected=expected):
                result = self.executor.execute(entity, "send_command", {"command": command})
                self.assertTrue(result["dispatched"])
                self.assertEqual(result["verification"], "unverifiable")
                self.assertEqual(self.executor.get_state(entity)["state"], expected)

    def test_midnight_dnd_and_push_allowlist(self):
        hub = GadgetHub(self.app, urgent_push_agents={"pager"})
        conn = Mock(closed=False)
        gadget = ConnectedGadget(parse_hello(_sample_hello("desk")), conn)
        self.assertTrue(hub.register_external_gadget(gadget))

        def push(source, priority, respect, expected):
            conn.send_text.reset_mock()
            result = hub.push_to_device("desk", {
                "source_agent": source, "priority": priority, "respect_dnd": respect,
                "speak_text": "提醒", "card": {"body": "提醒"},
            })
            if expected == "forbidden":
                self.assertEqual(result["status"], 403)
                self.assertEqual(result["error"], "urgent_push_forbidden")
                conn.send_text.assert_not_called()
                return
            self.assertTrue(result["ok"])
            self.assertEqual(result["spoken"], expected == "proactive_push")
            self.assertEqual(result["suppressed_by_dnd"], expected == "ui_card")
            conn.send_text.assert_called_once()
            frame = json.loads(conn.send_text.call_args.args[0])
            self.assertEqual(frame["type"], expected)
            if expected == "ui_card":
                self.assertNotIn("speak_text", frame)
                self.assertEqual(frame["body"], "提醒")
            else:
                self.assertEqual(frame["speak_text"], "提醒")

        for instant, quiet in (
            (time(22, 59, 59), False), (time(23), True), (time(23, 59, 59), True),
            (time(0), True), (time(6, 59, 59), True), (time(7), False),
        ):
            with self.subTest(instant=instant):
                # The schedule owner supplies a boolean to the hub.
                active = instant >= time(23) or instant < time(7)
                self.assertTrue(hub.set_dnd("desk", active)["ok"])
                push("routine", "normal", True, "ui_card" if quiet else "proactive_push")
                push("routine", "normal", False, "forbidden" if quiet else "proactive_push")
                push("pager", "low", False, "ui_card" if quiet else "proactive_push")
                push("routine", "urgent", True, "forbidden")
                push("pager", "urgent", False, "proactive_push")
