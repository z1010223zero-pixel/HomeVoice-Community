import asyncio
import json
import unittest
from contextlib import asynccontextmanager

from homevoice.brains import HOMEVOICE_TOOLS
from homevoice.brains.doubao_realtime import (
    EVENT_CHAT_TTS_CANCEL,
    EVENT_TOOL_RESULT,
    DoubaoRealtimeBrain,
    DoubaoRealtimeConfig,
    decode_realtime_frame,
    encode_realtime_frame,
)
from homevoice.brains.gemini_live import GeminiLiveBrain, GeminiLiveConfig


class _FakeDuplexWS:
    """In-memory full-duplex WebSocket stub for testing concurrent send/recv without lockstep."""

    def __init__(self, incoming: list[bytes | str]) -> None:
        self.sent: list[bytes | str] = []
        self._incoming: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        for item in incoming:
            self._incoming.put_nowait(item)
        self._incoming.put_nowait(None)

    async def send(self, frame: bytes | str) -> None:
        self.sent.append(frame)

    async def recv(self) -> bytes | str | None:
        await asyncio.sleep(0.005)
        return await self._incoming.get()


class RealtimeDuplexTests(unittest.IsolatedAsyncioTestCase):
    async def test_doubao_realtime_concurrent_stream_barge_in_and_tool_callback(self):
        tool_call_frame = encode_realtime_frame(
            200,
            json.dumps({
                "tool_calls": [{
                    "call_id": "d-tc-1",
                    "name": "home_get_state",
                    "arguments": {"entity_id": "light.living_room_main"},
                }]
            }).encode("utf-8"),
            session_id="sess-rt",
        )
        audio_down_1 = encode_realtime_frame(200, b"\x11\x22", session_id="sess-rt", is_audio=True)
        audio_down_2 = encode_realtime_frame(200, b"\x33\x44", session_id="sess-rt", is_audio=True)
        audio_down_3 = encode_realtime_frame(200, b"\x55\x66", session_id="sess-rt", is_audio=True)
        fake_ws = _FakeDuplexWS([audio_down_1, audio_down_2, tool_call_frame, audio_down_3])

        @asynccontextmanager
        async def fake_connector(_url, _headers):
            yield fake_ws

        barge_in = asyncio.Event()
        tool_calls_seen = []

        async def audio_gen():
            yield b"\x00\x01" * 10
            barge_in.set()
            await asyncio.sleep(0.06)

        brain = DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="a", access_token="t"))
        events = []
        async for ev in brain.stream_session(
            audio_gen(),
            session_id="sess-rt",
            connect_id="conn-rt",
            tools=HOMEVOICE_TOOLS,
            barge_in_event=barge_in,
            tool_runner=lambda tc: (tool_calls_seen.append(tc) or {"ok": True, "state": "on"}),
            connector=fake_connector,
        ):
            events.append(ev)

        # Received all 4 server frames even though client sent only 1 audio chunk (true full-duplex).
        self.assertEqual(len([e for e in events if "event_id" in e]), 4)
        self.assertTrue(any(e.get("type") == "barge_in_sent" for e in events))
        self.assertEqual(len(tool_calls_seen), 1)
        self.assertEqual(tool_calls_seen[0].name, "home_get_state")

        decoded_sent = [decode_realtime_frame(f) for f in fake_ws.sent if isinstance(f, bytes)]
        sent_event_ids = [d["event_id"] for d in decoded_sent]
        self.assertIn(EVENT_CHAT_TTS_CANCEL, sent_event_ids)
        self.assertIn(EVENT_TOOL_RESULT, sent_event_ids)

    async def test_gemini_live_concurrent_stream_and_tool_isolation(self):
        server_tool_msg = json.dumps({
            "toolCall": {
                "functionCalls": [{"id": "g-tc-1", "name": "home_control_device", "args": {"entity_id": "lock.front_door", "service": "turn_on"}}]
            }
        })
        server_text_msg = json.dumps({"serverContent": {"turnComplete": True}})
        fake_ws = _FakeDuplexWS([server_tool_msg, server_text_msg])

        @asynccontextmanager
        async def fake_connector(_url, _headers):
            yield fake_ws

        barge_in = asyncio.Event()
        called = []

        async def audio_gen():
            yield b"\x02\x03" * 8
            barge_in.set()
            await asyncio.sleep(0.06)

        # Default allow_home_tools=False must block tool execution even if server emits toolCall.
        isolated_brain = GeminiLiveBrain(GeminiLiveConfig(api_key="k", allow_home_tools=False))
        events = []
        async for ev in isolated_brain.stream_session(
            audio_gen(),
            tools=HOMEVOICE_TOOLS,
            tool_runner=lambda tc: (called.append(tc) or {"ok": True}),
            barge_in_event=barge_in,
            connector=fake_connector,
        ):
            events.append(ev)

        self.assertEqual(called, [])
        self.assertTrue(any(e.get("type") == "tool_blocked" for e in events))
        self.assertTrue(any(e.get("type") == "barge_in_sent" for e in events))
        setup_sent = json.loads(fake_ws.sent[0])
        self.assertNotIn("tools", setup_sent["setup"])

        # With allow_home_tools=True, tool_runner is invoked and toolResponse is sent back.
        fake_ws2 = _FakeDuplexWS([server_tool_msg])

        @asynccontextmanager
        async def fake_connector2(_url, _headers):
            yield fake_ws2

        async def audio_gen2():
            yield b"\x04\x05" * 8

        allowed_brain = GeminiLiveBrain(GeminiLiveConfig(api_key="k", allow_home_tools=True))
        async for _ in allowed_brain.stream_session(
            audio_gen2(),
            tools=HOMEVOICE_TOOLS,
            tool_runner=lambda tc: (called.append(tc) or {"ok": False, "tier": "TIER_X_FORBIDDEN"}),
            connector=fake_connector2,
        ):
            pass

        self.assertEqual(len(called), 1)
        sent_objs = [json.loads(m) for m in fake_ws2.sent if isinstance(m, str)]
        self.assertTrue(any("toolResponse" in obj for obj in sent_objs))

    async def test_realtime_error_propagation_and_malformed_tool_args(self):
        class _BoomWS:
            def __init__(self):
                self.sent = []

            async def send(self, frame):
                self.sent.append(frame)

            async def recv(self):
                await asyncio.sleep(0.005)
                raise ValueError("corrupt frame")

        boom_ws = _BoomWS()

        @asynccontextmanager
        async def boom_connector(_url, _headers):
            yield boom_ws

        async def slow_audio():
            yield b"\x01\x02"
            await asyncio.sleep(1.0)

        brain = DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="a", access_token="t"))
        with self.assertRaises(ValueError):
            async for _ in brain.stream_session(slow_audio(), session_id="s-err", connect_id="c-err", connector=boom_connector):
                pass
        # Start frames + optional first audio chunk only; NO finish frames on abort.
        sent_ids = [decode_realtime_frame(f)["event_id"] for f in boom_ws.sent]
        self.assertEqual(sent_ids[:2], [1, 100])
        self.assertNotIn(102, sent_ids)
        self.assertNotIn(2, sent_ids)

        # Malformed non-dict tool args on Gemini must not crash receiver or bypass tool_blocked.
        bad_tool_msg = json.dumps({
            "toolCall": {
                "functionCalls": [{"id": "g-bad", "name": "home_control_device", "args": ["bad"]}]
            }
        })
        fake_ws = _FakeDuplexWS([bad_tool_msg])

        @asynccontextmanager
        async def bad_connector(_url, _headers):
            yield fake_ws

        async def short_audio():
            yield b"\x01\x02"

        called = []
        iso_brain = GeminiLiveBrain(GeminiLiveConfig(api_key="k", allow_home_tools=False))
        events = []
        async for ev in iso_brain.stream_session(
            short_audio(),
            tools=HOMEVOICE_TOOLS,
            tool_runner=lambda tc: called.append(tc),
            connector=bad_connector,
        ):
            events.append(ev)
        self.assertEqual(called, [])
        self.assertTrue(any(e.get("type") == "tool_blocked" for e in events))


if __name__ == "__main__":
    unittest.main()
