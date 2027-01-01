from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

import bridge


class BridgeCLI(unittest.TestCase):
    marker = "private-input-marker"

    def settings(self, origin, token=marker):
        return (f"MI_USER=demo\nMI_PASS={self.marker}\nMI_DEVICE_ID=speaker\n"
                f"GATEWAY_URL={origin}\nGADGET_TOKEN={token}\nPREFIX=demo\n")

    def test_only_https_origins_with_valid_ports(self):
        file = Mock()
        for origin in ("https://example.invalid", "https://example.invalid:8443/"):
            file.read_text.return_value = self.settings(origin)
            self.assertEqual(bridge.config(file)["GATEWAY_URL"], origin)
        for origin in ("https:///missing", "ws://host", "wss://host", "http://host",
                       "https://[broken", "https://bad host", "https://host\tname",
                       "https://@host", "https://user@host", "https://host:0",
                       "https://host:", "https://host:65536", "https://host:" + self.marker,
                       "https://host/path", "https://host?query", "https://host#fragment"):
            file.read_text.return_value = self.settings(origin)
            with self.subTest(origin=origin), self.assertRaises(ValueError) as caught:
                bridge.config(file)
            self.assertNotIn(self.marker, str(caught.exception))
            self.assertIsNone(caught.exception.__context__)

    def test_startup_errors_never_echo_secrets(self):
        # Isolate the real entry point from local credentials and optional SDKs.
        with tempfile.TemporaryDirectory() as directory:
            script = shutil.copy(bridge.__file__, directory)
            for args, settings in (
                (["--enable-cloud"], self.settings("https://example.invalid", " \t ")),
                (["--enable-cloud"], self.settings("https://host:" + self.marker)),
                (["--enable-cloud", "--token", self.marker], self.settings("https://example.invalid")),
            ):
                Path(directory, ".env").write_text(settings, encoding="utf-8")
                result = subprocess.run([sys.executable, "-I", "-S", script, *args],
                                        capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(self.marker.encode(), result.stdout + result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)
