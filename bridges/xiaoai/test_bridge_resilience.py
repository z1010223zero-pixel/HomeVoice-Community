import asyncio
import io
import json
import sys
import traceback
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError

import bridge


ORIGIN = "https://example.invalid"
MARKER = "synthetic-canary"


def query(n):
    return dict(timestamp_ms=100000 + n, request_id=str(n),
                response={"answer": [{"question": f"ask {n}"}]})


class BridgeResilience(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.speaker = AsyncMock()
        self.speaker.text_to_speech.return_value = True
        self.gateway = AsyncMock(return_value="received")
        self.poller = bridge.Bridge(self.speaker, "demo", "ask ", self.gateway, lambda: 100)
        opener = patch.object(bridge, "build_opener")
        self.request = opener.start().return_value.open
        self.addCleanup(opener.stop)
        self.response = self.request.return_value.__enter__.return_value

    def ask(self):
        return bridge.ask(ORIGIN, MARKER, "question", "session", "turn")

    def test_rate_limit_closes_error_body_and_malformed_replies_release_stream(self):
        body = io.BytesIO(b"<html>slow down</html>")
        self.request.side_effect = HTTPError(ORIGIN, 429, "slow down", {}, body)
        with self.assertRaises(HTTPError) as caught:
            self.ask()
        self.assertEqual(caught.exception.code, 429)
        self.assertTrue(body.closed)
        self.request.side_effect = None
        for raw in (b"<html>offline</html>", b'{"ok":true,"reply":"unfinished'):
            response = self.request.return_value = io.BytesIO(raw)
            with self.assertRaises(json.JSONDecodeError) as caught:
                self.ask()
            self.assertEqual(caught.exception.doc, "")
            self.assertTrue(response.closed)
        self.request.return_value = io.BytesIO(b'{"ok":true,"reply":"ready"}')
        self.assertEqual(self.ask(), "ready")

    async def test_overnight_history_evicts_oldest_and_rejects_replay(self):
        # Advance a synthetic clock across eight hours, including repeated pages.
        now = 100
        self.poller.clock = lambda: now
        for n in range(1, 961):
            now += 30
            item = query(n * 30000)
            self.speaker.get_latest_ask.return_value = [item, item]
            self.assertTrue(await self.poller.poll())
            self.assertEqual(len(self.poller.seen), min(n, 256))
            if n == 1:
                first = self.poller.seen[0]
            if n % 64 == 0:
                await asyncio.sleep(0)
        self.assertNotIn(first, self.poller.seen)
        self.speaker.get_latest_ask.return_value = [dict(item, timestamp_ms=now * 1000 + 1)]
        self.assertFalse(await self.poller.poll())
        self.assertEqual(self.gateway.await_count, 960)

    async def test_cancel_during_provider_poll_drains_pending_request(self):
        entered, closed = asyncio.Event(), asyncio.Event()

        async def pending(device):
            entered.set()
            try:
                await asyncio.Future()
            finally:
                closed.set()

        self.speaker.get_latest_ask.side_effect = pending
        sdk = Mock()
        sdk.MiNAService.return_value = self.speaker
        settings = dict(MI_USER="", MI_PASS="", MI_DEVICE_ID="demo", PREFIX="ask ")
        with patch.dict(sys.modules, miservice=sdk):
            task = asyncio.create_task(bridge._run(settings, ()))
            try:
                await asyncio.wait_for(entered.wait(), 2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertTrue(closed.is_set())
        self.speaker.text_to_speech.assert_not_called()

    async def test_invalid_wire_replies_are_not_spoken_or_replayed(self):
        async def gateway(*args):
            return bridge.ask(ORIGIN, MARKER, *args)

        self.poller.gateway = gateway
        for n, (body, error) in enumerate([
                (b'{"reply":"\xff"}', UnicodeDecodeError),
                (b'{"ok":true,"reply":', json.JSONDecodeError)], 1):
            self.speaker.get_latest_ask.return_value = [query(n)]
            self.response.read.return_value = body
            with self.assertRaises(error):
                await self.poller.poll()
            self.assertFalse(await self.poller.poll())
            self.assertEqual(self.request.call_count, n)
        self.speaker.text_to_speech.assert_not_called()

    def test_size_limit_requires_end_of_response(self):
        body = b'{"ok":true,"reply":"received"}'.ljust(65536)
        self.response.read.side_effect = io.BytesIO(body).read
        self.assertEqual(self.ask(), "received")
        self.response.read.side_effect = io.BytesIO(body + b"x").read
        self.assertIsNone(self.ask())
        self.response.read.assert_called_with(65537)

    def test_wrong_json_shape_and_long_speech(self):
        self.response.read.return_value = b'[]'
        self.assertIsNone(self.ask())
        self.response.read.return_value = json.dumps(dict(ok=True, reply="字" * 301)).encode()
        self.assertEqual(self.ask(), "字" * 300)

    async def test_malformed_speaker_records_do_not_hide_valid_question(self):
        self.speaker.get_latest_ask.return_value = [
            None, dict(query(1), response=None), dict(query(2), response={"answer": [None]}),
            dict(query(3), response={"answer": None}), query(4)]
        self.assertTrue(await self.poller.poll())
        self.assertEqual(self.gateway.await_args.args[0], "4")

    async def test_repeated_timeouts_consume_each_turn_once_then_recover(self):
        self.gateway.side_effect = [TimeoutError(), TimeoutError(), "third", "fourth"]
        self.speaker.text_to_speech.side_effect = [TimeoutError(), True]
        for n in range(1, 4):
            self.speaker.get_latest_ask.return_value = [query(n)]
            with self.assertRaises(TimeoutError):
                await self.poller.poll()
            self.assertFalse(await self.poller.poll())
        self.speaker.get_latest_ask.return_value = [query(4)]
        self.assertTrue(await self.poller.poll())
        self.assertEqual([c.args[0] for c in self.gateway.await_args_list], list("1234"))
        self.assertEqual([c.args[1] for c in self.speaker.text_to_speech.await_args_list],
                         ["third", "fourth"])

    def test_gateway_credential_never_returned_or_exposed_by_error(self):
        self.response.read.return_value = json.dumps(dict(ok=True, reply="echo " + MARKER)).encode()
        self.assertIsNone(self.ask())
        self.request.side_effect = TimeoutError("header " + MARKER)
        with self.assertRaises(TimeoutError) as caught:
            self.ask()
        self.assertNotIn(MARKER, "".join(traceback.format_exception(caught.exception)))

    def test_decode_errors_do_not_retain_raw_credentials(self):
        for suffix, error in [(b"\xff", UnicodeDecodeError), (b"", json.JSONDecodeError)]:
            self.response.read.return_value = b'{"reply":"' + MARKER.encode() + suffix
            with self.assertRaises(error) as caught:
                self.ask()
            exc = caught.exception
            self.assertIsNone(exc.__context__)
            self.assertNotIn(MARKER, repr(exc.args))
            self.assertNotIn(MARKER, repr(getattr(exc, "doc", None)))

    async def test_provider_failure_and_speech_do_not_disclose_credentials(self):
        settings = {k: MARKER + k for k in ("MI_USER", "MI_PASS", "MI_DEVICE_ID", "GADGET_TOKEN")}
        sdk = Mock()
        sdk.MiNAService.return_value = self.speaker
        failure = TimeoutError(" ".join(settings.values()))
        self.speaker.get_latest_ask.side_effect = [[query(n)] for n in range(1, 5)] + [failure] * 3
        factory = bridge.Bridge
        with patch.dict(sys.modules, miservice=sdk), \
                patch.object(bridge, "config", return_value=dict(settings, PREFIX="ask ", GATEWAY_URL=ORIGIN)), \
                patch.object(bridge, "Bridge", side_effect=lambda *args: factory(*args, clock=lambda: 100)), \
                patch.object(bridge.asyncio, "to_thread", side_effect=list(settings.values())) as asks, \
                patch.object(bridge.asyncio, "sleep", new_callable=AsyncMock), \
                patch.object(sys, "stderr", io.StringIO()) as errors, \
                self.assertNoLogs(), self.assertRaises(TimeoutError) as caught:
            await bridge.run()
        self.assertEqual(asks.await_count, 4)
        self.assertNotIn(MARKER, errors.getvalue() + "".join(traceback.format_exception(caught.exception)))
        self.speaker.text_to_speech.assert_not_called()
