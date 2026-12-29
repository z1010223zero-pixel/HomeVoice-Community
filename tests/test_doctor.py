import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.doctor import run_doctor


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Path("examples/jarvis.example.json")

    def _by_name(self, report: dict) -> dict[str, dict]:
        return {item["name"]: item for item in report["checks"]}

    def test_default_mock_config_is_ready(self):
        report = run_doctor({}, self.cfg, websockets_available=False)
        self.assertTrue(report["ok"])
        checks = self._by_name(report)
        self.assertEqual(checks["brain"]["status"], "ok")
        self.assertEqual(checks["executor"]["status"], "ok")
        self.assertEqual(checks["tls"]["status"], "warn")
        self.assertEqual(checks["optional_websockets"]["status"], "warn")

    def test_cli_json_exit_code_zero(self):
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "tools/doctor.py", "--json", "--config", str(self.cfg)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])

    def test_blocks_unsafe_non_loopback_and_ha_inline_confirm(self):
        r_bind = run_doctor({"HOMEVOICE_HOST": "0.0.0.0"}, self.cfg)
        self.assertFalse(r_bind["ok"])
        self.assertEqual(self._by_name(r_bind)["gateway_security"]["status"], "error")

        r_ha = run_doctor(
            {
                "HOMEVOICE_EXECUTOR": "homeassistant",
                "HA_URL": "http://example.invalid:8123",
                "HA_TOKEN": "super-secret-ha-token",
            },
            self.cfg,
        )
        self.assertFalse(r_ha["ok"])
        self.assertEqual(self._by_name(r_ha)["gateway_security"]["status"], "error")
        self.assertNotIn("super-secret-ha-token", json.dumps(r_ha))

    def test_realtime_brain_checks_and_zero_secret_leak(self):
        r_missing = run_doctor({"HOMEVOICE_BRAIN": "doubao-realtime"}, self.cfg, websockets_available=False)
        self.assertFalse(r_missing["ok"])
        self.assertEqual(self._by_name(r_missing)["brain"]["status"], "error")

        secret = "GEMINI_SUPER_SECRET_TOKEN_XYZ"
        r_gem = run_doctor(
            {"HOMEVOICE_BRAIN": "gemini-live", "GEMINI_API_KEY": secret},
            self.cfg,
            websockets_available=True,
        )
        self.assertTrue(r_gem["ok"])
        self.assertNotIn(secret, json.dumps(r_gem))

        r_no_ws = run_doctor(
            {"HOMEVOICE_BRAIN": "gemini-live", "GEMINI_API_KEY": secret},
            self.cfg,
            websockets_available=False,
        )
        self.assertFalse(r_no_ws["ok"])
        self.assertNotIn(secret, json.dumps(r_no_ws))

    def test_partial_tls_and_ha_without_primary_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert = Path(tmp) / "cert.pem"
            cert.write_text("dummy", encoding="utf-8")
            r_tls = run_doctor({"HOMEVOICE_TLS_CERT": str(cert)}, self.cfg)
            self.assertFalse(r_tls["ok"])
            self.assertEqual(self._by_name(r_tls)["tls"]["status"], "error")

            raw = json.loads(self.cfg.read_text(encoding="utf-8"))
            raw["policy"]["allow_inline_demo_confirm"] = False
            strict_cfg = Path(tmp) / "strict.json"
            strict_cfg.write_text(json.dumps(raw), encoding="utf-8")

            r_no_alert = run_doctor(
                {
                    "HOMEVOICE_EXECUTOR": "homeassistant",
                    "HA_URL": "http://example.invalid:8123",
                    "HA_TOKEN": "tok-hidden",
                    "HOMEVOICE_API_TOKEN": "api-hidden",
                    "HOMEVOICE_SCREEN_ALERT_DEVICE": "desk-1",
                },
                strict_cfg,
            )
            self.assertFalse(r_no_alert["ok"])
            self.assertEqual(self._by_name(r_no_alert)["executor"]["status"], "error")
            dumped = json.dumps(r_no_alert)
            self.assertNotIn("tok-hidden", dumped)
            self.assertNotIn("api-hidden", dumped)

    def test_malformed_webhook_url_privacy_failure_and_valid_tls(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = json.loads(self.cfg.read_text(encoding="utf-8"))
            raw["policy"]["allow_inline_demo_confirm"] = False
            strict_cfg = Path(tmp) / "strict.json"
            strict_cfg.write_text(json.dumps(raw), encoding="utf-8")

            bad_url = "not-a-valid-url-SECRET_URL"
            r_bad_wh = run_doctor(
                {
                    "HOMEVOICE_EXECUTOR": "homeassistant",
                    "HA_URL": "http://example.invalid:8123",
                    "HA_TOKEN": "tok-hidden",
                    "HOMEVOICE_API_TOKEN": "api-hidden",
                    "HOMEVOICE_ALERT_WEBHOOK_URL": bad_url,
                },
                strict_cfg,
            )
            self.assertFalse(r_bad_wh["ok"])
            checks = self._by_name(r_bad_wh)
            self.assertEqual(checks["alert_webhook"]["status"], "error")
            self.assertEqual(checks["executor"]["status"], "error")
            self.assertNotIn(bad_url, json.dumps(r_bad_wh))

            r_priv = run_doctor({}, self.cfg, check_privacy_fn=lambda: 1)
            self.assertFalse(r_priv["ok"])
            self.assertEqual(self._by_name(r_priv)["privacy"]["status"], "error")

            if shutil.which("openssl"):
                cert_path = Path(tmp) / "cert.pem"
                key_path = Path(tmp) / "key.pem"
                subprocess.run(
                    [
                        "openssl",
                        "req",
                        "-x509",
                        "-newkey",
                        "rsa:2048",
                        "-nodes",
                        "-keyout",
                        str(key_path),
                        "-out",
                        str(cert_path),
                        "-days",
                        "1",
                        "-subj",
                        "/CN=127.0.0.1",
                    ],
                    check=True,
                    capture_output=True,
                    timeout=15,
                )
                r_tls_ok = run_doctor(
                    {"HOMEVOICE_TLS_CERT": str(cert_path), "HOMEVOICE_TLS_KEY": str(key_path)},
                    self.cfg,
                )
                self.assertTrue(r_tls_ok["ok"])
                self.assertEqual(self._by_name(r_tls_ok)["tls"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
