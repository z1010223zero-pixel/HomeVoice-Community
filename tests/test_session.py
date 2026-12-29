import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from homevoice.config import load
from homevoice.router import Session


class Routing(unittest.TestCase):
    def setUp(self):
        self.chat = Mock()
        self.chat.respond.return_value = "ok"
        self.s = Session(load(Path("examples/demo.json")), self.chat)

    def test_followup_and_replay(self):
        first = self.s.turn("1", "打开客厅灯")
        self.assertEqual(first.readback, "on")
        self.assertEqual(self.s.turn("2", "关灯").readback, "off")
        self.assertEqual(first, self.s.turn("1", "打开客厅灯"))
        self.assertEqual(self.s.state, {"demo.lantern": "off"})
        self.assertEqual(self.s.writes, 2)
        self.chat.respond.assert_not_called()

    def test_uncertain(self):
        self.assertEqual(self.s.turn("a", "开灯", uncertain=True).route, "clarify")
        with self.assertRaises(ValueError):
            self.s.turn("a", "开灯")
        self.assertFalse(self.s.state)
        self.chat.respond.assert_not_called()

    def test_rejected(self):
        for i, (text, expected) in enumerate([
            ("不要开灯", "reject"), ("打开台灯", "clarify"), ("关闭书房空调", "denied"),
            ("打开客厅灯然后关灯", "clarify"), ("打开走廊灯", "clarify")
        ]):
            self.assertEqual(self.s.turn(str(i), text).route, expected)
        self.assertEqual(self.s.writes, 0)
        self.chat.respond.assert_not_called()

    def test_timeout(self):
        self.chat.respond.side_effect = [TimeoutError(), "ok"]
        for _ in range(2):
            self.assertEqual(self.s.turn("a", "讲故事").route, "timeout")
        self.chat.respond.assert_called_once()
        self.assertEqual(self.s.turn("b", "开灯").route, "chat")
        self.assertEqual(self.s.writes, 0)

    def test_switch(self):
        other = Session(load(Path("examples/alternate.json")))
        self.assertEqual(other.turn("1", "开灯").route, "clarify")
        self.assertEqual(other.turn("2", "打开走廊灯").device, "demo.hall")
        self.assertEqual(other.turn("3", "讲故事").route, "disabled")
        self.assertEqual(other.writes, 1)

    def test_default_deny(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            path.write_text(json.dumps({"devices": {"demo.a": ["灯"]}}))
            session = Session(load(path))
            self.assertEqual(session.turn("1", "开灯").route, "denied")
            self.assertEqual(session.writes, 0)

    def test_bad_config(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.json"
            for raw in ['{"allow":[],"allow":[]}', '{"allow":["demo.a"]}',
                        '{"devices":{"light.a":["灯"]}}', '{"endpoint":"x"}',
                        '{"mock_chat":"false"}', '{"allow":"*"}']:
                path.write_text(raw, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load(path)
