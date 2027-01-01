import io
import os
import sys
import unittest
from http.client import BadStatusLine, HTTPException
from unittest.mock import patch

from examples.webhook_push import push_example as webhook


class PushEdges(unittest.TestCase):
    def setUp(self):
        self.origin = "https://example.invalid"
        self.credential = "<PUSH_TOKEN>"
        transport = patch.object(webhook, "HTTPSConnection")
        self.connect = transport.start()
        self.addCleanup(transport.stop)
        self.conn = self.connect.return_value

    def send(self, origin=None, credential=None):
        return webhook.push(origin or self.origin, "desk", credential or self.credential, "你好", "event")

    def test_unsafe_origins_never_connect(self):
        with patch.object(webhook, "HTTPConnection") as plain:
            for origin in ("http://example.invalid", "https://user@example.invalid",
                           "https://example.invalid/path", self.origin + "?query", self.origin + "#part",
                           self.origin + ":99999", self.origin + "\\suffix", "https://exam\nple.invalid"):
                with self.subTest(origin=origin), self.assertRaises(ValueError):
                    self.send(origin)
            plain.assert_not_called()
        self.connect.assert_not_called()

    def test_header_controls_rejected_before_transport(self):
        for suffix in ("\r\n Injected", "\n", "\x00", "\t", "雪"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError) as error:
                self.send(credential=self.credential + suffix)
            self.assertNotIn(self.credential, str(error.exception))
        self.connect.assert_not_called()

    def test_redirect_and_error_bodies_are_never_followed_or_echoed(self):
        for status in (301, 302, 303, 307, 308, 400, 503):
            self.connect.reset_mock()
            response = self.conn.getresponse.return_value
            response.status = status
            response.reason = response.read.return_value = "Bearer " + self.credential
            response.getheader.return_value = "https://other.invalid"
            with self.subTest(status=status), self.assertRaisesRegex(HTTPException, str(status)) as error:
                self.send()
            self.assertNotIn(self.credential, str(error.exception))
            self.connect.assert_called_once()
            self.conn.request.assert_called_once()
            response.read.assert_not_called()
            self.conn.close.assert_called_once()

    def test_transport_errors_do_not_retain_credentials(self):
        for kind in (TimeoutError, BadStatusLine):
            self.conn.reset_mock()
            self.conn.getresponse.side_effect = kind("Bearer " + self.credential)
            with self.subTest(kind=kind), self.assertRaises((TimeoutError, HTTPException)) as error:
                self.send()
            self.assertNotIn(self.credential, repr(error.exception))
            self.assertIsNone(error.exception.__context__)
            self.conn.close.assert_called_once()

    def test_cli_never_prints_transport_details(self):
        env = dict(GATEWAY_URL=self.origin, DEVICE_ID="desk", PUSH_TOKEN=self.credential)
        self.conn.getresponse.side_effect = BadStatusLine("Bearer " + self.credential)
        with patch.dict(os.environ, env), patch.object(sys, "argv", ["push", "hi", "--idempotency-key", "event"]), \
                patch.object(sys, "stderr", io.StringIO()) as stderr, self.assertRaises(SystemExit) as error:
            webhook.main()
        self.assertEqual(error.exception.code, 1)
        self.assertNotIn(self.credential, stderr.getvalue())
