import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

from tools import ha_discover as ha


def row(entity, name):
    return {"entity_id": entity, "attributes": {"friendly_name": name}}


class DiscoveryTests(unittest.TestCase):
    credential = "synthetic_ha_credential"
    origin = "https://example.invalid"

    def discover(self, body, status=200):
        headers = Message()
        if 300 <= status < 400:
            headers["Location"] = "https://other.invalid/states"
        response = addinfourl(io.BytesIO(body), headers, self.origin, status)
        response.msg = self.credential
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.json"
            # Keep urllib's HTTP error and redirect handlers in the request path.
            with patch.object(HTTPSHandler, "https_open", return_value=response) as send, \
                    patch.dict(os.environ, HA_URL=self.origin, HA_TOKEN=self.credential), \
                    patch.object(sys, "argv", ["discover", "--output", str(path)]), \
                    redirect_stdout(output), redirect_stderr(output):
                code = ha.main()
            send.assert_called_once()
            request = send.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer " + self.credential)
            self.assertNotIn(self.credential, output.getvalue())
            if code:
                self.assertEqual(1, code)
                self.assertFalse(path.exists())
                return None
            draft = path.read_text(encoding="utf-8")
            self.assertNotIn(self.credential, draft)
            return json.loads(draft)

    def test_invalid_responses_leave_no_draft(self):
        valid = json.dumps(row("light.demo", "Lamp")).encode()
        for body in (b'[{"entity_id":', b'\xff', b'null', b'{}', b'"text"', b'42',
                     b'[' + valid + b', NaN]',
                     b'[]', b'[null, [], 1, {"entity_id": "light.a", "attributes": []}]'):
            with self.subTest(body=body):
                self.assertIsNone(self.discover(body))

    def test_http_errors_and_redirects_stop_after_one_request(self):
        valid = json.dumps([row("light.demo", "Lamp")]).encode()
        for status in (401, 403, 500, 502, 503, 301, 302, 307, 308):
            with self.subTest(status=status):
                self.assertIsNone(self.discover(valid, status))

    def test_size_limit_includes_trailing_whitespace(self):
        valid = json.dumps([row("light.demo", "Lamp")]).encode()
        with patch.object(ha, "MAX_STATE_BYTES", len(valid)):
            self.assertIsNotNone(self.discover(valid))
            self.assertIsNone(self.discover(valid + b" "))

    def test_large_unicode_draft_grants_nothing(self):
        name = "灯 💡 Café e\u0301 العربية"
        rows = [row(f"light.demo_{i}", name) for i in range(5000)]
        rows.extend([None, {}, row([], "Wrong type"), row("light.a", {}),
                     row("light.b", "a\u202eb"), row("light.c", "x" * 81),
                     row("light.d", "Lamp " + self.credential),
                     row("switch." + self.credential, "Switch"), row("lock.demo", "Door")])
        draft = self.discover(json.dumps(rows, ensure_ascii=False).encode())
        self.assertEqual(list(draft["devices"]), sorted(f"light.demo_{i}" for i in range(5000)))
        for device in draft["devices"].values():
            self.assertEqual(device, {"aliases": [name], "room": "", "capabilities": []})
        self.assertEqual(draft["policy"], {
            "read_entities": [], "safe_control_entities": [], "protected_entities": [],
            "confirm_required_entities": [], "allow_inline_demo_confirm": False,
        })
        self.assertEqual(draft["brain"], {"provider": "mock", "allow_tools": False})
