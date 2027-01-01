"""Offline HA transport faults and deployment diagnostic boundaries."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from homevoice.executors import HomeAssistantExecutor
from tools import doctor
try:
    from tools import verify_release
except ModuleNotFoundError:
    verify_release = None

ORIGIN = "https://example.invalid"
ENTITY = "light.sample"
SECRET = "fixture-only-value"
AUTH = "Bearer " + SECRET
CONFIG = Path("examples/jarvis.example.json").resolve()


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.ha = HomeAssistantExecutor(ORIGIN, SECRET, {}, timeout_sec=2)
        opener = patch("urllib.request.build_opener")
        self.open = opener.start().return_value.open
        self.addCleanup(opener.stop)

    def assert_safe(self, value):
        self.assertNotIn(SECRET, str(value))
        self.assertNotIn("Bearer", str(value))

    def action(self, replies, dispatched, verification, entity=ENTITY,
               service="turn_on", **params):
        self.open.reset_mock()
        self.open.side_effect = replies
        result = self.ha.execute(entity, service, params)
        self.assert_safe(result)
        self.assertEqual((result["dispatched"], result["verification"], result["ok"]),
                         (dispatched, verification, verification == "verified"))
        calls = self.open.call_args_list
        self.assertEqual(len(calls), len(replies))
        post = calls[0].args[0]
        self.assertEqual(post.get_method(), "POST")
        self.assertEqual(post.full_url, f"{ORIGIN}/api/services/{entity.split('.')[0]}/{service}")
        self.assertEqual(json.loads(post.data), {"entity_id": entity, **params})
        self.assertEqual(post.get_header("Authorization"), AUTH)
        if len(calls) == 2:
            get = calls[1].args[0]
            self.assertEqual((get.get_method(), get.full_url), ("GET", ORIGIN + "/api/states/" + entity))
            self.assertEqual(calls[1].kwargs["timeout"], 0.5)

    def test_http_failures_on_either_leg(self):
        for code in (401, 404, 500, 503):
            for sent in (False, True):
                with self.subTest(code=code, sent=sent):
                    error = urllib.error.HTTPError(ORIGIN, code, AUTH, {}, io.BytesIO(AUTH.encode()))
                    replies = [io.BytesIO(b"[]"), error] if sent else [error]
                    self.action(replies, sent, "readback_failed" if sent else "unverifiable")
                    self.assertTrue(error.closed)

    def test_timeout_during_read_after_ack(self):
        class Partial(io.BytesIO):
            def read(self, size):
                super().read(4)
                raise TimeoutError(AUTH)

        stream = Partial(b'{"state":"on"}')
        self.action([io.BytesIO(b"[]"), stream], True, "readback_failed")
        self.assertTrue(stream.closed)
        self.action([TimeoutError(AUTH)], False, "unverifiable")

    def test_bad_body_on_either_leg(self):
        for body in (b'{"state":', b"\xff"):
            self.action([io.BytesIO(body)], False, "unverifiable")
            self.action([io.BytesIO(b"[]"), io.BytesIO(body)], True, "readback_failed")

    def test_strict_readback_and_reflected_credentials(self):
        for snapshot, outcome in [
            ({"state": "on", "attributes": {"brightness": 128}}, "verified"),
            ({"state": "on", "attributes": {"brightness": 100}}, "mismatch"),
            ({"state": "off"}, "mismatch"),
            ({"state": "on", "entity_id": "light.other"}, "readback_failed"),
            ({"state": AUTH}, "readback_failed"),
        ]:
            self.action([io.BytesIO(b"[]"), io.BytesIO(json.dumps(snapshot).encode())],
                        True, outcome, brightness_pct=50)

    def test_stateless_dispatch_has_no_get(self):
        self.action([io.BytesIO(b"[]")], True, "unverifiable",
                    "remote.sample", "send_command", command="power")
        for domain in ("scene", "script"):
            self.action([io.BytesIO(b"[]")], True, "unverifiable", domain + ".sample")

    def test_invalid_entity_never_reaches_transport(self):
        for fragment in ("../", "?", "#", " ", "\t", "\n", "%2f"):
            for entity in (fragment + ENTITY, ENTITY + fragment):
                with self.subTest(entity=entity):
                    self.assertIsNone(self.ha.get_state(entity))
                    self.assertFalse(self.ha.execute(entity, "turn_on", {})["dispatched"])
        self.open.assert_not_called()

    def test_unsafe_url_rejected(self):
        for url in ("file:///sample", "ftp://example.invalid", "data:,sample", "https://[" + SECRET,
                    ORIGIN + ":bad", ORIGIN + "?key=" + SECRET, ORIGIN + "#fragment"):
            with self.assertRaises(ValueError) as caught:
                HomeAssistantExecutor(url, SECRET, {})
            self.assert_safe(caught.exception)
        self.open.assert_not_called()

    def test_request_errors_and_direct_reads_are_safe(self):
        for fault in (urllib.error.URLError(AUTH), TimeoutError(AUTH), ValueError(AUTH)):
            with self.subTest(kind=type(fault)):
                self.open.side_effect = fault
                with self.assertRaises(RuntimeError) as caught:
                    self.ha._request("GET", "/api/states/" + ENTITY)
                self.assert_safe(caught.exception)
                self.assertIsNone(self.ha.get_state(ENTITY))
        self.open.side_effect = [io.BytesIO(b"{")]
        self.assertIsNone(self.ha.get_state(ENTITY))


class RedirectTests(unittest.TestCase):
    def test_redirect_never_sends_second_request(self):
        from email.message import Message
        from urllib.response import addinfourl

        headers = Message()
        headers["Location"] = "https://other.invalid/target"
        response = addinfourl(io.BytesIO(), headers, ORIGIN, 307)
        response.msg = AUTH
        ha = HomeAssistantExecutor(ORIGIN, SECRET, {})
        with patch("urllib.request.HTTPSHandler.https_open", side_effect=[response]) as transport:
            self.assertIsNone(ha.get_state(ENTITY))
            transport.assert_called_once()


class DiagnosticTests(unittest.TestCase):
    def test_report_never_echoes_misplaced_credentials(self):
        key = "fixture-api-value"
        for extra in ({}, {"HOMEVOICE_API_TOKEN": SECRET}):
            report = doctor.run_doctor({
                "HA_TOKEN": SECRET, "GEMINI_API_KEY": key, "HOMEVOICE_HOST": AUTH,
                "HOMEVOICE_BRAIN": key, "HOMEVOICE_EXECUTOR": SECRET, **extra,
            }, CONFIG)
            self.assertFalse(report["ok"])
            for value in (SECRET, key, "Bearer"):
                self.assertNotIn(value, json.dumps(report))

    def test_malformed_endpoint_is_a_safe_diagnostic(self):
        report = doctor.run_doctor({
            "HOMEVOICE_EXECUTOR": "homeassistant", "HA_URL": "https://[" + SECRET,
            "HA_TOKEN": SECRET, "HOMEVOICE_ALERT_WEBHOOK_URL": "https://[",
        }, CONFIG)
        errors = {c["name"] for c in report["checks"] if c["status"] == "error"}
        self.assertTrue({"executor", "alert_webhook"} <= errors)
        self.assertNotIn(SECRET, json.dumps(report))

    def test_optional_env_and_offline_checks(self):
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True), \
                patch("socket.getaddrinfo", side_effect=TimeoutError(AUTH)) as lookup:
            os.chdir(tmp)
            try:
                for body in (None, b"\xff", ("HA_TOKEN " + SECRET).encode(), b'HA_TOKEN="unfinished'):
                    if body is not None:
                        Path(".env").write_bytes(body)
                    with redirect_stdout(io.StringIO()) as output:
                        code = doctor.main(["--json", "--config", str(CONFIG)])
                    self.assertEqual(code, int(body is not None))
                    self.assertEqual(json.loads(output.getvalue())["ok"], body is None)
                    self.assertNotIn(SECRET, output.getvalue())
                    if verify_release is not None:
                        with redirect_stdout(io.StringIO()) as release:
                            verify_release.main()
                        self.assertNotIn(SECRET, release.getvalue())
                lookup.assert_not_called()
            finally:
                os.chdir(previous)

    @unittest.skipIf(verify_release is None, "verify_release requires Python 3.11+ tomllib")
    def test_release_missing_document_or_broken_link(self):
        for failure in (FileNotFoundError(AUTH), "版本 1.2.3 [link](" + SECRET + ")"):
            with patch.object(Path, "read_text", side_effect=['[project]\nversion="1.2.3"', failure]), \
                    patch.dict(os.environ, GITHUB_REF_TYPE="branch"):
                with self.assertRaises(SystemExit) as caught:
                    verify_release.main()
                self.assertIn("README.md", str(caught.exception))
                self.assertNotIn(SECRET, str(caught.exception))

    @unittest.skipIf(verify_release is None, "verify_release requires Python 3.11+ tomllib")
    def test_release_missing_or_malformed_metadata_and_tag(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(verify_release, "ROOT", Path(tmp)):
            for body in (None, b"[project", b"[project]\nversion=1", b""):
                if body is not None:
                    (Path(tmp) / "pyproject.toml").write_bytes(body)
                with self.assertRaises(SystemExit) as caught:
                    verify_release.main()
                self.assertNotIn(tmp, str(caught.exception))
        with patch.dict(os.environ, GITHUB_REF_TYPE="tag", GITHUB_REF_NAME=SECRET):
            with self.assertRaises(SystemExit) as caught:
                verify_release.main()
            self.assertNotIn(SECRET, str(caught.exception))
