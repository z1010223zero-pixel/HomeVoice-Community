import asyncio
import json
import unittest

from gadget import Gadget, Wire, encode, heartbeat, hello, loopback, mock, pcm, peer


class Protocol(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.g = Gadget(lambda: self.now)
        self.g.receive(encode("welcome", accepted_codec="pcm_s16le", dnd_active=True,
                              urgent_sources=["trusted"]))

    def test_manifest(self):
        h = json.loads(hello("desk", "study"))
        self.assertEqual(h["device_type"], "linux_daemon")
        self.assertEqual(len(h["capabilities"]), 9)
        with self.assertRaises(ValueError):
            self.g.receive(encode("welcome", accepted_codec="opus"))

    def test_flush(self):
        g = self.g
        g.wake()
        g.receive(pcm(2, bytes(640)))
        g.interrupt()
        g.receive(encode("tts_stop", turn_id="old"))
        self.assertEqual(len(g.queue), 1)
        self.now = .15
        g.receive(encode("tts_stop", **g.turn))
        g.receive(pcm(2, bytes(640)))
        self.assertFalse(g.queue)
        self.assertEqual(g.metrics["stop"], 150)
        for frame in (pcm(1, bytes(640)), bytes(22)):
            with self.assertRaises(ValueError):
                g.receive(frame)

    def test_card(self):
        card = dict(card_id="c", kind="confirm_tier2", actions=[{"id": "reject"}])
        self.g.show(card)
        with self.assertRaises(ValueError):
            self.g.action(False, "sample")
        self.g.show(dict(card, confirm_id="r"))
        for invalid in ("false", 0, None, True):
            with self.assertRaises(ValueError):
                self.g.action(invalid, "sample")
        self.assertIs(json.loads(self.g.action(False, "sample"))["approve"], False)
        with self.assertRaises(ValueError):
            self.g.action(False, "sample")
        self.g.show(dict(card, confirm_id="r"))
        self.now = 61
        with self.assertRaises(ValueError):
            self.g.action(False, "sample")

    def test_dnd(self):
        for i, (source, respect, expected) in enumerate([
                ("other", False, "silent"), ("trusted", True, "silent"),
                ("trusted", False, "alert")]):
            frame = encode("proactive_push", source_agent=source, priority="urgent",
                           push_id=str(i), respect_dnd=respect)
            self.assertEqual(self.g.receive(frame), expected)
            self.assertIsNone(self.g.receive(frame))
        # DND must keep silent proactive pushes muted, while active-turn speaking unmutes after tts_stop.
        self.g.wake()
        self.g.receive(encode("tts_stop", **self.g.turn))
        self.assertTrue(self.g.muted)
        self.g.receive(encode("avatar_state", state="speaking"))
        self.assertFalse(self.g.muted)
        self.g.receive(encode("proactive_push", source_agent="other", priority="normal",
                              push_id="dnd-keep", respect_dnd=True))
        self.assertTrue(self.g.muted)
        self.g.receive(encode("avatar_state", state="speaking"))
        self.assertTrue(self.g.muted)
        self.g.reset()
        self.assertIsNone(self.g.card)
        self.assertFalse(self.g.ready)


class Transport(unittest.IsolatedAsyncioTestCase):
    async def test_mock(self):
        await loopback()

    async def test_timeout(self):
        ws = Wire()
        ws.other = ws
        g = Gadget()
        g.ready, g.ping = True, None
        with self.assertRaises(TimeoutError):
            await heartbeat(ws, g, .001)
        self.assertEqual(json.loads(await ws.recv())["type"], "ping")

    async def test_local_websocket(self):
        try:
            from websockets.asyncio.client import connect
            from websockets.asyncio.server import serve
        except ImportError:
            self.skipTest("optional transport missing")
        async with serve(peer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}/v1/gadget/ws") as ws:
                await asyncio.wait_for(mock(ws), 5)
