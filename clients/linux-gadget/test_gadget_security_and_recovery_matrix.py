import asyncio
import io
import os
import runpy
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import gadget
from protocol import Gadget, encode, pcm


WELCOME = encode("welcome", accepted_codec="pcm_s16le")
MARKER = "matrix-canary"


class GadgetMatrix(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.g = Gadget()
        self.g.receive(WELCOME)

    def test_frame_limits_and_malformed_inputs_preserve_playback(self):
        g = self.g
        g.wake()
        g.receive(pcm(2, bytes(640)))
        self.assertEqual(g.receive(encode("pong").ljust(65536)), "pong")
        for frame in (encode("pong").ljust(65537), encode("pong", extra="雪" * 22000),
                      b"\xff", "\ud800", '{"type":"' + MARKER, "[" * 2000 + "]" * 2000,
                      '{"type":"pong","ts":Infinity}', '{"type":"pong","v":true}',
                      encode("proactive_push", push_id="bad", card=["bad"]),
                      encode("ui_card", card_id="c", ttl_s=10**400),
                      encode("ui_card", card_id="c", kind="confirm_tier2", actions=[None])):
            with self.assertRaises(ValueError) as caught:
                g.receive(frame)
            self.assertNotIn(MARKER, repr(caught.exception.args))
            self.assertIsNone(caught.exception.__context__)
            self.assertEqual(list(g.queue), [bytes(640)])
            self.assertFalse(g.seen or g.card)

    def test_replay_before_wake_and_partial_or_old_stop(self):
        g = self.g
        g.wake()
        old = g.turn
        g.reset()
        g.receive(WELCOME)
        self.assertIsNone(g.receive(encode("avatar_state", state="speaking", **old)))
        self.assertEqual(g.state, "idle")
        g.wake()
        g.receive(pcm(2, bytes(640)))
        g.interrupt()
        for ids in (old, {}, dict(session_id=g.turn["session_id"]),
                    dict(g.turn, session_id=old["session_id"]), dict(g.turn, turn_id=old["turn_id"]),
                    dict(g.turn, utterance_id=old["turn_id"])):
            self.assertIsNone(g.receive(encode("tts_stop", **ids)))
            self.assertTrue(g.queue and g.muted)
        self.assertEqual(g.receive(encode("tts_stop", **g.turn)), "tts_stop")
        self.assertFalse(g.queue)

    def test_new_turn_invalidates_confirmation_and_duplicate_welcome_cannot_disable_dnd(self):
        g = self.g
        g.wake()
        g.receive(encode("ui_card", card_id="c", confirm_id="id", kind="confirm_tier2",
                         actions=[{"id": "approve"}], **g.turn))
        self.assertTrue(g.card)
        g.wake()
        with self.assertRaises(ValueError):
            g.action(True, "sample")
        with self.assertRaises(ValueError):
            g.receive(encode("welcome", accepted_codec="pcm_s16le", dnd_active=False))
        self.assertTrue(g.dnd)

    async def test_backoff_capped_and_eof_during_outage_stops_reconnect(self):
        commands = asyncio.StreamReader()
        connect = Mock(side_effect=OSError(MARKER))
        delays = []

        async def pause(delay):
            delays.append(delay)
            if len(delays) == 7:
                commands.feed_eof()
            self.assertLessEqual(len(delays), 7)

        with patch.object(asyncio, "sleep", pause), patch.object(sys, "stderr", io.StringIO()) as err, \
                self.assertNoLogs():
            await gadget.reconnect(SimpleNamespace(url="wss://example.invalid"), commands,
                                   connect, OSError, MARKER)
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30])
        self.assertEqual(connect.call_count, 7)
        self.assertNotIn(MARKER, err.getvalue())

    async def test_blank_line_is_not_eof_and_jobs_are_drained(self):
        commands = AsyncMock()
        commands.readline.side_effect = [b"\n", b""]
        ws = MagicMock()
        ws.send = AsyncMock()
        ws.recv = asyncio.Queue().get
        before = asyncio.all_tasks()
        with self.assertRaises(EOFError):
            await asyncio.wait_for(gadget.session(ws, self.g, SimpleNamespace(device="d", room="r"),
                                                  commands), 2)
        self.assertEqual(commands.readline.await_count, 2)
        self.assertFalse(asyncio.all_tasks() - before)

    def test_cli_rejects_bad_authorities_and_control_characters(self):
        for host in ("[::1]suffix", "a%0db", "a\x80b", "a\x7fb"):
            result = subprocess.run([sys.executable, "-B", "-S", gadget.__file__, "--url",
                                     "wss://" + host + "/" + MARKER],
                                    env=dict(os.environ, GADGET_TOKEN=MARKER),
                                    capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"GADGET_TOKEN", result.stderr)
            self.assertNotIn(MARKER.encode(), result.stdout + result.stderr)
            self.assertNotIn(b"Traceback", result.stderr)

    def test_cli_unexpected_transport_failure_has_fixed_diagnostic(self):
        def fail(coro):
            coro.close()
            raise RuntimeError(MARKER)

        with patch.object(sys, "argv", ["gadget.py", "--url", "wss://example.invalid"]), \
                patch.object(asyncio, "run", fail), patch.object(sys, "stderr", io.StringIO()) as err, \
                self.assertNoLogs(), self.assertRaises(SystemExit) as caught:
            runpy.run_path(gadget.__file__, run_name="__main__")
        self.assertNotIn(MARKER, str(caught.exception) + err.getvalue())
        self.assertIn("Gadget stopped", str(caught.exception))
