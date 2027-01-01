import io
import json
import sys
import unittest
from unittest.mock import AsyncMock, Mock, call, patch
from urllib.error import HTTPError

import bridge


class Failures(unittest.IsolatedAsyncioTestCase):
    def test_missing_and_blank_credentials(self):
        values = dict(MI_USER="demo", MI_PASS="sample", MI_DEVICE_ID="speaker",
                      GATEWAY_URL="https://example.invalid", GADGET_TOKEN="sample", PREFIX="助手")
        for key in ("MI_USER", "MI_PASS", "GADGET_TOKEN"):
            for value in (None, "", "   "):
                with self.subTest(key=key, value=value):
                    fields = dict(values)
                    if value is None:
                        del fields[key]
                    else:
                        fields[key] = value
                    file = Mock()
                    file.read_text.return_value = "\n".join(f"{k}={v}" for k, v in fields.items())
                    with self.assertRaises(ValueError):
                        bridge.config(file)

    async def test_bad_gateway_response_never_spoken_or_retried(self):
        async def gateway(*args):
            return bridge.ask("https://example.invalid", "sample", *args)

        for failure in (json.JSONDecodeError, TimeoutError, HTTPError):
            with self.subTest(failure=failure), patch.object(bridge, "build_opener") as opener:
                request = opener.return_value.open
                if failure is TimeoutError:
                    request.side_effect = TimeoutError()
                elif failure is HTTPError:
                    request.side_effect = HTTPError("https://example.invalid", 503, "offline", {}, None)
                else:
                    response = request.return_value.__enter__.return_value
                    response.read.return_value = b'{"ok":true,"reply":"partial"'
                speaker = AsyncMock()
                speaker.get_latest_ask.return_value = [
                    dict(timestamp_ms=100001, request_id="demo",
                         response={"answer": [{"question": "助手测试"}]})]
                poller = bridge.Bridge(speaker, "demo", "助手", gateway, lambda: 100)
                with self.assertRaises(failure):
                    await poller.poll()
                self.assertFalse(await poller.poll())
                request.assert_called_once()
                self.assertEqual(request.call_args.kwargs["timeout"], 12)
                speaker.text_to_speech.assert_not_called()

    async def test_backoff_resets_and_third_consecutive_error_stops(self):
        sdk = Mock()
        sdk.MiNAService.return_value.get_latest_ask = AsyncMock(
            side_effect=[TimeoutError(), [], TimeoutError(), TimeoutError(), OSError("offline")])
        with patch.dict(sys.modules, miservice=sdk), patch.object(bridge, "config", return_value=dict(
                MI_USER="demo", MI_PASS="sample", MI_DEVICE_ID="speaker", PREFIX="助手")), \
                patch.object(bridge.asyncio, "sleep", new_callable=AsyncMock) as sleep, \
                patch.object(sys, "stderr", io.StringIO()):
            with self.assertRaisesRegex(OSError, "offline"):
                await bridge.run()
        self.assertEqual(sleep.await_args_list, [call(5), call(2.5), call(5), call(10)])
        sdk.MiAccount.assert_called_once()
