import asyncio
import os
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import gadget


class SocketError(Exception):
    pass


class TransportFailures(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.args = SimpleNamespace(url="wss://example.invalid/v1/gadget/ws",
                                    device="desk", room="study")
        self.connect = Mock()
        modules = {
            "websockets.asyncio.client": SimpleNamespace(connect=self.connect),
            "websockets.exceptions": SimpleNamespace(WebSocketException=SocketError),
        }
        self.commands = asyncio.StreamReader()
        self.client = gadget.Gadget()
        self.audio = AsyncMock(side_effect=AssertionError("unexpected audio access"))
        for change in (
            patch.dict(sys.modules, modules),
            patch.dict(os.environ, GADGET_TOKEN="sample"),
            patch.object(asyncio.get_running_loop(), "connect_read_pipe", new_callable=AsyncMock),
            patch.object(asyncio, "StreamReader", return_value=self.commands),
            patch.object(asyncio, "create_subprocess_exec", self.audio),
            patch.object(gadget, "Gadget", return_value=self.client),
        ):
            change.start()
            self.addCleanup(change.stop)

    async def test_auth_rejected_backoff_is_bounded(self):
        denied = MagicMock()
        denied.__aenter__.side_effect = SocketError("401 unauthorized")
        self.connect.return_value = denied
        with patch.object(asyncio, "sleep", side_effect=[None] * 6 + [asyncio.CancelledError()]) as sleep, \
                patch.object(gadget, "session") as session:
            with self.assertRaises(asyncio.CancelledError):
                await gadget.live(self.args)
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [1, 2, 4, 8, 16, 30, 30])
        self.assertEqual(self.connect.call_count, 7)
        for attempt in self.connect.call_args_list:
            self.assertEqual(attempt.kwargs["additional_headers"], {"Authorization": "Bearer sample"})
        session.assert_not_called()
        self.assertFalse(self.client.ready)

    async def test_bad_frame_or_close_discards_session_before_retry(self):
        for frame in ('{"type":', '[]', '{}', '{"type":null}', '{"type":" "}',
                      gadget.encode("avatar_state"), SocketError("closed")):
            with self.subTest(frame=frame):
                connection = MagicMock()
                ws = connection.__aenter__.return_value
                ws.recv.side_effect = [gadget.encode("welcome", accepted_codec="pcm_s16le"),
                                       gadget.pcm(2, bytes(640)), frame]
                self.connect.side_effect = [connection, asyncio.CancelledError()]
                delays = []

                async def sleep(delay):
                    if delay in (.01, 20):  # Park the audio and heartbeat jobs until cancelled.
                        await asyncio.Future()
                    delays.append(delay)

                with patch.object(asyncio, "sleep", sleep), patch("builtins.print"):
                    with self.assertRaises(asyncio.CancelledError):
                        await gadget.live(self.args)
                connection.__aexit__.assert_awaited_once()
                self.assertEqual(delays, [1])
                self.assertFalse(self.client.ready)
                self.assertFalse(self.client.queue)
                with self.assertRaises(ValueError):
                    self.client.wake()
                ws.send.assert_awaited_once_with(gadget.hello("desk", "study"))
                self.audio.assert_not_called()

    async def test_short_audio_read_reconnects_but_command_eof_stops(self):
        first, second = MagicMock(), MagicMock()
        self.connect.side_effect = [first, second]
        with patch.object(gadget, "session", side_effect=[
                asyncio.IncompleteReadError(b"x", 640), EOFError()]) as session, \
                patch.object(asyncio, "sleep") as sleep:
            await gadget.live(self.args)
        self.assertEqual(session.await_count, 2)
        sleep.assert_awaited_once_with(1)
        first.__aexit__.assert_awaited_once()
        second.__aexit__.assert_awaited_once()

    async def test_eof_closes_socket_and_drains_session_jobs(self):
        connection = self.connect.return_value = MagicMock()
        ws = connection.__aenter__.return_value
        waiting = asyncio.Event()

        async def recv():
            waiting.set()
            await asyncio.Future()

        ws.recv.side_effect = recv
        tasks = asyncio.all_tasks()
        threads = set(threading.enumerate())
        live = asyncio.create_task(gadget.live(self.args))
        try:
            await asyncio.wait_for(waiting.wait(), 2)
            self.commands.feed_eof()
            await asyncio.wait_for(live, 2)
        finally:
            live.cancel()
            await asyncio.gather(live, return_exceptions=True)
        connection.__aexit__.assert_awaited_once()
        self.connect.assert_called_once()
        self.assertFalse(asyncio.all_tasks() - tasks)
        self.assertFalse(set(threading.enumerate()) - threads)
        self.audio.assert_not_called()
