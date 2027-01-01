import asyncio
import unittest
from unittest.mock import AsyncMock

from bridge import Bridge


class UtteranceEdges(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.speaker = AsyncMock()
        self.gateway = AsyncMock(return_value="收到 ✓")
        self.speaker.text_to_speech.return_value = True
        self.bridge = Bridge(self.speaker, "demo", "助手", self.gateway, lambda: 100)

    def feed(self, text, key="demo"):
        self.speaker.get_latest_ask.return_value = [
            {"timestamp_ms": 100001, "request_id": key,
             "response": {"answer": [{"question": text}]}}]

    async def test_empty_or_overlong_utterances_never_forward(self):
        for i, text in enumerate(("", "助手", "助手 \t\u3000", "助手" + "雪" * 513, None)):
            self.feed(text, str(i))
            self.assertFalse(await self.bridge.poll())
        self.gateway.assert_not_awaited()
        self.speaker.text_to_speech.assert_not_awaited()

    async def test_unicode_boundary_preserves_combining_marks_and_emoji(self):
        question = "灯💡e\u0301" * 128
        self.feed("助手\u3000" + question + "\n", "请求一")
        self.assertTrue(await self.bridge.poll())
        self.assertEqual(self.gateway.await_args.args[0], question)
        self.speaker.text_to_speech.assert_awaited_once_with("demo", "收到 ✓")

    async def test_cancel_during_gateway_call_does_not_speak_or_replay(self):
        self.feed("助手开灯")
        self.gateway.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.bridge.poll()
        self.assertFalse(await self.bridge.poll())
        self.gateway.assert_awaited_once()
        self.speaker.text_to_speech.assert_not_awaited()
