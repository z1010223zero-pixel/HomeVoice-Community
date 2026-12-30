import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
from homevoice.security import load_jarvis_config
import ha_discover as ha
from bridge import Bridge, config, ask


def query(stamp, text, key="demo"):
    return {"timestamp_ms": stamp, "request_id": key,
            "response": {"answer": [{"question": text}]}}


class SpeakerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.speaker = AsyncMock()
        self.speaker.text_to_speech.return_value = True
        self.gateway = AsyncMock(return_value="已收到")
        self.clock = 100
        self.b = Bridge(self.speaker, "sample", "助手", self.gateway, lambda: self.clock)
        self.clock += 1

    async def test_skip_stale_and_unaddressed(self):
        self.speaker.get_latest_ask.return_value = [
            query(99999, "助手历史"), query(100001, "其他内容"), query(100002, "助手", "empty")]
        self.assertFalse(await self.b.poll())
        self.gateway.assert_not_called()

    async def test_once_newest_only(self):
        self.speaker.get_latest_ask.return_value = [
            query(100002, "助手第二句", "two"), query(100001, "助手第一句")]
        self.assertTrue(await self.b.poll())
        self.assertFalse(await self.b.poll())
        self.assertEqual(self.gateway.await_args.args[0], "第二句")
        self.speaker.text_to_speech.assert_awaited_once_with("sample", "已收到")

    async def test_no_retry_after_timeout(self):
        self.speaker.get_latest_ask.return_value = [query(100004, "助手测试")]
        self.gateway.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            await self.b.poll()
        self.assertFalse(await self.b.poll())
        self.gateway.assert_awaited_once()
        self.speaker.text_to_speech.assert_not_called()

    def test_no_credential_in_reply(self):
        with patch("bridge.build_opener") as opener:
            res = opener.return_value.open.return_value.__enter__.return_value
            res.read.return_value = b'{"ok":true,"reply":"sample-private"}'
            self.assertIsNone(ask("https://example.invalid", "sample-private", "q", "s", "t"))
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url, "https://example.invalid/v1/chat")
            self.assertEqual(json.loads(req.data)["turn_id"], "t")

            # Brain-path nested pending_confirm/code must NEVER be spoken aloud.
            res.read.return_value = json.dumps({
                "ok": True,
                "reply": "需要二次确认",
                "tool_results": [{"pending_confirm": True, "code": "123456"}],
            }).encode()
            self.assertIsNone(ask("https://example.invalid", "tok", "q", "s", "t2"))

            res.read.return_value = json.dumps({
                "ok": True,
                "reply": "需要二次确认",
                "action_result": {"pending_confirm": True},
            }).encode()
            self.assertIsNone(ask("https://example.invalid", "tok", "q", "s", "t3"))

    def test_blank_template_rejected(self):
        with self.assertRaises(ValueError):
            config(Path(__file__).with_name(".env.example"))


class DiscoveryTests(unittest.TestCase):
    rows = [
        {"entity_id": "light.demo", "attributes": {"friendly_name": "示例灯", "extra": "omit"}},
        {"entity_id": "lock.sample", "attributes": {"friendly_name": "锁"}},
        {"entity_id": "switch.bad", "attributes": {"friendly_name": "sensitive"}},
        {"entity_id": "sensor.test", "attributes": {"friendly_name": "值"}},
    ]

    def test_get_only(self):
        with patch.object(ha, "build_opener") as opener:
            res = opener.return_value.open.return_value.__enter__.return_value
            res.read.return_value = json.dumps(self.rows).encode()
            self.assertEqual(ha.states("https://example.invalid/", "sample"), self.rows)
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.full_url, "https://example.invalid/api/states")
            self.assertIsNone(ha.NoRedirect().redirect_request(None))

    def test_invalid_origin(self):
        for url in ("http://example.invalid", "https://example.invalid/another", "https://example.invalid?q"):
            with self.assertRaises(ValueError):
                ha.states(url, "demo")

    def test_private_draft(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ha, "states", return_value=self.rows), \
                patch.dict(os.environ, HA_URL="https://example.invalid", HA_TOKEN="sensitive"):
            path = Path(tmp) / "draft.json"
            output = io.StringIO()
            with patch.object(sys, "argv", ["discover", "--output", str(path)]), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                self.assertEqual(ha.main(), 0)
                self.assertEqual(ha.main(), 1)
            draft = load_jarvis_config(path)
            self.assertEqual(list(draft.devices), ["light.demo"])
            self.assertNotIn("sensitive", output.getvalue() + path.read_text(encoding="utf-8"))
            self.assertFalse(draft.policy.safe_control_entities or draft.policy.confirm_required_entities
                             or draft.policy.read_entities or draft.brain.allow_tools)
