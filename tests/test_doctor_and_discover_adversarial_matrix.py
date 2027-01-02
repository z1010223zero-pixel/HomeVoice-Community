import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import doctor, ha_discover as ha


MARKER = "private_fixture_marker"
CONFIG = Path("examples/jarvis.example.json")


class DoctorAndDiscoverAdversarialMatrix(unittest.TestCase):
    def test_bad_utf8_duplicate_and_nul_env_are_atomic_and_silent(self):
        read_text = Path.read_text

        def read_fixture(path, encoding=None, **kwargs):
            if path == Path(".env"):
                return raw.decode(encoding)
            return read_text(path, encoding=encoding, **kwargs)

        for suffix in (b"\xff", b"export HV_PROBE = other", b"OTHER=a\x00b"):
            raw = f"HV_PROBE={MARKER}\n".encode() + suffix
            for flags in ([], ["--json"]):
                output = io.StringIO()
                with (
                    patch.dict(os.environ, {}, clear=True),
                    patch.object(Path, "exists", return_value=True),
                    patch.object(Path, "read_text", read_fixture),
                    patch.object(doctor, "load_dotenv_file") as loader,
                    redirect_stdout(output), redirect_stderr(output),
                ):
                    self.assertEqual(doctor.main(flags), 1)
                    loader.assert_not_called()
                    self.assertNotIn("HV_PROBE", os.environ)
                self.assertFalse(MARKER in output.getvalue())
                self.assertIn("invalid or unreadable .env", output.getvalue())

    def executor_status(self, origin):
        env = {"HA_URL": origin, "HA_TOKEN": MARKER, "HOMEVOICE_EXECUTOR": "homeassistant",
               "HOMEVOICE_ALERT_WEBHOOK_URL": "https://alerts.invalid/" + MARKER}
        report = doctor.run_doctor(env, CONFIG)
        self.assertFalse(MARKER in json.dumps(report))
        return next(c["status"] for c in report["checks"] if c["name"] == "executor")

    def test_ipv6_and_punycode_preserve_authority(self):
        for origin in ("https://[2001:db8::1]:8123", "https://[::1]", "https://xn--bcher-kva.invalid"):
            self.assertEqual(self.executor_status(origin), "ok")
            with patch.object(ha, "build_opener") as opener:
                send = opener.return_value.open
                send.return_value.__enter__.return_value.read.return_value = b"[]"
                self.assertEqual(ha.states(origin + "/", MARKER), [])
                self.assertEqual(send.call_args.args[0].full_url, origin + "/api/states")

    def test_ambiguous_authorities_blocked_before_transport(self):
        with patch.object(ha, "build_opener") as opener:
            for host in ("[::1]suffix", "[::1]:", "[::1", "ha.invalid%2fother",
                         "ha.invalid\\other", MARKER + "@ha.invalid", "ha.invalid?", "ha.invalid#"):
                origin = "https://" + host
                self.assertEqual(self.executor_status(origin), "error")
                with self.assertRaises(ValueError):
                    ha.states(origin, MARKER)
            opener.assert_not_called()

    def test_duplicate_json_keys_and_invalid_utf8_never_create_draft_or_echo(self):
        for raw in (b'[{"entity_id":"light.a","entity_id":"light.b","attributes":{"friendly_name":"A"}}]',
                    b'[{"entity_id":"light.a","attributes":{"friendly_name":"A","friendly_name":"B"}}]',
                    b'["\xff"]'):
            output = io.StringIO()
            with (
                patch.dict(os.environ, HA_URL="https://ha.invalid", HA_TOKEN=MARKER),
                patch.object(sys, "argv", ["discover", "--output", "unused.json"]),
                patch.object(ha, "build_opener") as opener,
                patch.object(os, "open") as create,
                redirect_stdout(output), redirect_stderr(output),
            ):
                response = opener.return_value.open.return_value.__enter__.return_value
                response.read.return_value = raw.replace(b'[{', b'[{"note":"' + MARKER.encode() + b'",')
                self.assertEqual(ha.main(), 1)
                create.assert_not_called()
            self.assertFalse(MARKER in output.getvalue())
