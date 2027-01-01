import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import gadget


class LinuxCLI(unittest.TestCase):
    marker = "private-input-marker"
    address = "wss://example.invalid:443/v1/gadget/ws"

    def rejected(self, *args, token=marker):
        result = subprocess.run(
            [sys.executable, "-S", gadget.__file__, *args],
            env=dict(os.environ, GADGET_TOKEN=token), capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(self.marker.encode(), result.stdout + result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)
        return result.stderr

    def test_live_rejects_bad_addresses_before_transport_import(self):
        with patch.dict(os.environ, GADGET_TOKEN=self.marker):
            for address in ("", "wss:///missing", "ws://example.invalid", "https://example.invalid",
                            "wss://[broken", "wss://bad host", "wss://host\nname",
                            "wss://@host", "wss://:pass@host", "wss://user@host",
                            "wss://host:", "wss://host:0", "wss://host:65536",
                            self.address + "?key=value", self.address + "#fragment"):
                with self.subTest(address=address), self.assertRaises(SystemExit):
                    gadget.live_token(address)
            self.assertEqual(gadget.live_token(self.address), self.marker)
        error = self.rejected("--url", "wss://host:" + self.marker)
        self.assertIn(b"GADGET_TOKEN", error)

    def test_blank_and_invalid_header_values(self):
        for token in ("", " \t ", self.marker + "\r\n", "two words"):
            with self.subTest(length=len(token)), patch.dict(os.environ, GADGET_TOKEN=token):
                with self.assertRaises(SystemExit):
                    gadget.live_token(self.address)
        self.assertIn(b"GADGET_TOKEN", self.rejected("--url", self.address, token="  "))

    def test_fixed_audio_format_rejects_cli_overrides(self):
        audio = json.loads(gadget.hello("probe", "demo"))["audio"]
        self.assertEqual((16000, 1, 20), (audio["sample_rate"], audio["channels"], audio["frame_ms"]))
        for size in (0, 639, 641):
            with self.assertRaises(ValueError):
                gadget.pcm(1, bytes(size))
        for flag, value in (("--sample-rate", "0"), ("--sample-rate", "44100"),
                            ("--chunk-size", "-1"), ("--chunk-size", "abc")):
            with self.subTest(flag=flag, value=value):
                self.assertIn(b"invalid arguments", self.rejected("--mock-audio", flag, value))

    def test_parse_error_does_not_echo_accidental_credential(self):
        self.rejected("--mock-audio", "--token", self.marker)
