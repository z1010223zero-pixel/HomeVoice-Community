import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import gadget


WELCOME = gadget.encode("welcome", accepted_codec="pcm_s16le")
AUDIO = gadget.pcm(2, bytes(640))


class Resilience(unittest.IsolatedAsyncioTestCase):
    async def test_fragmented_messages_reassembled_before_protocol(self):
        try:
            from websockets.asyncio.client import connect
            from websockets.asyncio.server import serve
        except ImportError:
            self.skipTest("optional transport missing")

        async def peer(ws):
            await ws.send([WELCOME[:5], WELCOME[5:]])
            await ws.send([AUDIO[:1], AUDIO[1:301], AUDIO[301:]])

        g = gadget.Gadget()
        async with serve(peer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}", proxy=None) as ws:
                self.assertEqual(g.receive(await asyncio.wait_for(ws.recv(), 2)), "welcome")
                g.receive(await asyncio.wait_for(ws.recv(), 2))
        self.assertEqual(list(g.queue), [AUDIO[1:]])

    def test_partial_messages_and_unexpected_binary_never_enter_queue(self):
        g = gadget.Gadget()
        with self.assertRaises(ValueError):
            g.receive(AUDIO)
        g.receive(WELCOME)
        g.receive(AUDIO)
        for frame in (WELCOME[:5], WELCOME[5:], b"", AUDIO[:1], AUDIO[1:], AUDIO[:-1],
                      AUDIO + b"x", WELCOME.encode(), gadget.pcm(1, bytes(640)), b"\xff" + bytes(640)):
            with self.subTest(size=len(frame)), self.assertRaises(ValueError):
                g.receive(frame)
            self.assertEqual(list(g.queue), [AUDIO[1:]])

    def test_burst_stays_muted_until_matching_stop(self):
        now = 0
        g = gadget.Gadget(lambda: now)
        g.receive(WELCOME)
        g.wake()
        speaking = gadget.encode("avatar_state", state="speaking", **g.turn)
        g.receive(speaking)
        for i in range(200):
            g.receive(gadget.pcm(2, bytes([i]) * 640))
        self.assertEqual([frame[0] for frame in g.queue], list(range(100, 200)))
        g.interrupt()
        g.receive(gadget.encode("tts_stop", turn_id="stale"))
        g.receive(speaking)
        for _ in range(150):
            g.receive(AUDIO)
        self.assertTrue(g.muted)
        self.assertEqual(g.queue[0][0], 100)
        now = .125
        g.receive(gadget.encode("tts_stop", **g.turn))
        g.receive(AUDIO)
        self.assertFalse(g.queue)
        self.assertEqual(g.metrics["stop"], 125)
        g.wake()
        g.receive(AUDIO)
        self.assertEqual(list(g.queue), [AUDIO[1:]])

    async def test_welcome_disconnect_storm_caps_and_stable_session_resets(self):
        args = SimpleNamespace(url="wss://example.invalid")
        modules = {
            "websockets.asyncio.client": SimpleNamespace(connect=MagicMock()),
            "websockets.exceptions": SimpleNamespace(WebSocketException=OSError),
        }
        now = 0
        client = gadget.Gadget(lambda: now)
        delays = []

        async def disconnect(ws, g, args, commands):
            nonlocal now
            self.assertFalse(g.ready or g.queue)
            g.receive(WELCOME)
            g.receive(AUDIO)
            now += 60 if len(delays) == 20 else .01
            raise OSError("closed")

        async def pause(seconds):
            delays.append(seconds)
            if len(delays) == 22:
                raise asyncio.CancelledError

        with patch.dict(sys.modules, modules), patch.dict(os.environ, GADGET_TOKEN="demo"), \
                patch.object(asyncio.get_running_loop(), "connect_read_pipe",
                             new=AsyncMock(return_value=(MagicMock(), None))), \
                patch.object(gadget, "Gadget", return_value=client), \
                patch.object(gadget, "session", disconnect), patch.object(asyncio, "sleep", pause):
            with self.assertRaises(asyncio.CancelledError):
                await gadget.live(args)
        self.assertEqual(delays, [1, 2, 4, 8, 16] + [30] * 15 + [1, 2])
        self.assertFalse(client.ready or client.queue)
