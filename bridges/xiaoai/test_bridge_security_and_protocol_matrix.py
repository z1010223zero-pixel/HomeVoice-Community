import asyncio
import io
import json
import sys
import traceback
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

import bridge


ORIGIN = "https://example.invalid"
MARKER = "matrix-canary"


def item(stamp, key):
    return dict(timestamp_ms=100000 + stamp, request_id=key,
                response={"answer": [{"question": "ask " + key}]})


class BridgeMatrix(unittest.IsolatedAsyncioTestCase):
    def ask(self, raw):
        with patch.object(bridge, "build_opener") as opener:
            stream = io.BytesIO(raw)
            opener.return_value.open.return_value = stream
            try:
                return bridge.ask(ORIGIN, MARKER, "question", "s", "t")
            finally:
                self.assertTrue(stream.closed)

    def test_byte_boundary_and_bad_json_are_safe(self):
        good = b'{"ok":true,"reply":"yes"}'
        self.assertEqual(self.ask(good.ljust(65536)), "yes")
        self.assertIsNone(self.ask(good.ljust(65537)))
        for raw in (b'{"x":"' + MARKER.encode(), MARKER.encode() + b"\xff",
                    b"[" * 30000, b'{"ok":true,"reply":"yes","n":NaN}'):
            with self.assertRaises(ValueError) as caught:
                self.ask(raw)
            exc = caught.exception
            self.assertIsNone(exc.__context__)
            self.assertNotIn(MARKER, repr(exc.args) + "".join(traceback.format_exception(exc)))

    def test_mismatched_echoes_are_never_spoken(self):
        for ids in (dict(session_id="old"), dict(turn_id="old"), dict(turn_id=None)):
            self.assertIsNone(self.ask(json.dumps(dict(ok=True, reply="yes", **ids)).encode()))

    def test_invalid_gateway_and_header_rejected_before_transport(self):
        with patch.object(bridge, "build_opener") as opener:
            for origin, header in (("https://[::1]suffix", MARKER), ("https://a%0db", MARKER),
                                   (ORIGIN + "\x80", MARKER), (ORIGIN, MARKER + "\r\nx")):
                with self.assertRaises(ValueError) as caught:
                    bridge.ask(origin, header, "q", "s", "t")
                self.assertNotIn(MARKER, str(caught.exception))
            opener.assert_not_called()

    async def test_out_of_order_completion_and_invalid_ids(self):
        speaker = AsyncMock()
        speaker.get_latest_ask.side_effect = [[item(1, "first")],
            [item(4, "\ud800"), item(5, " "), item(3, "latest"), item(2, "middle")],
            [item(6, "latest"), item(2, "late")]]
        entered, release = asyncio.Event(), asyncio.Event()

        async def gateway(text, session, turn):
            if text == "first":
                entered.set()
                await release.wait()
            return text

        poller = bridge.Bridge(speaker, "desk", "ask ", gateway, lambda: 100)
        first = asyncio.create_task(poller.poll())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await poller.poll()
        finally:
            release.set()
            await first
        self.assertFalse(await poller.poll())
        speaker.text_to_speech.assert_awaited_once_with("desk", "latest")

    async def test_provider_backoff_and_terminal_error_are_redacted(self):
        sdk = Mock()
        sdk.MiNAService.return_value.get_latest_ask = AsyncMock(side_effect=OSError(MARKER))
        values = dict(MI_USER=MARKER, MI_PASS=MARKER, MI_DEVICE_ID="desk", PREFIX="ask ")
        with patch.dict(sys.modules, miservice=sdk), patch.object(bridge, "config", return_value=values), \
                patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep, \
                patch.object(sys, "stderr", io.StringIO()) as err, self.assertNoLogs(), \
                self.assertRaises(RuntimeError) as caught:
            await bridge.run()
        self.assertEqual(sleep.await_args_list, [call(5), call(10)])
        self.assertNotIn(MARKER, err.getvalue() + "".join(traceback.format_exception(caught.exception)))
