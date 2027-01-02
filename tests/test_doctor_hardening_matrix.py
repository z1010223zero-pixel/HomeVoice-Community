import json
import os
import tempfile
import unittest
from pathlib import Path

from tools import doctor


class DoctorHardeningMatrixTests(unittest.TestCase):
    def test_rejects_webhook_url_with_credentials_or_control_chars_without_echo(self):
        cfg = Path("examples/jarvis.example.json")
        secret = "SuperSecretWebhookCred75"
        for bad_url in (
            f"https://user:{secret}@example.invalid/hook",
            f"https://{secret}@example.invalid/hook",
            f"https://example.invalid/hook?t={secret}\r\nX-Inject: 1",
            f"https://example.invalid/hook with {secret}",
        ):
            with self.subTest(bad_url=bad_url):
                report = doctor.run_doctor({"HOMEVOICE_ALERT_WEBHOOK_URL": bad_url}, cfg, websockets_available=True)
                self.assertFalse(report["ok"])
                self.assertNotIn(secret, json.dumps(report, ensure_ascii=False))
                self.assertTrue(any(c["name"] == "alert_webhook" and c["status"] == "error" for c in report["checks"]))

    def test_flags_partial_telegram_configuration_even_in_mock_mode(self):
        cfg = Path("examples/jarvis.example.json")
        for env in (
            {"HOMEVOICE_EXECUTOR": "mock", "HOMEVOICE_TELEGRAM_BOT_TOKEN": "tok-only"},
            {"HOMEVOICE_EXECUTOR": "mock", "HOMEVOICE_TELEGRAM_CHAT_ID": "12345"},
        ):
            with self.subTest(env=list(env.keys())):
                report = doctor.run_doctor(env, cfg, websockets_available=True)
                self.assertFalse(report["ok"])
                self.assertTrue(any(c["name"] == "alert_telegram" and c["status"] == "error" for c in report["checks"]))

        both_ok = doctor.run_doctor(
            {
                "HOMEVOICE_EXECUTOR": "mock",
                "HOMEVOICE_TELEGRAM_BOT_TOKEN": "tok-both",
                "HOMEVOICE_TELEGRAM_CHAT_ID": "12345",
            },
            cfg,
            websockets_available=True,
        )
        self.assertTrue(both_ok["ok"])
        self.assertFalse(any(c["name"] == "alert_telegram" for c in both_ok["checks"]))

        none_ok = doctor.run_doctor({"HOMEVOICE_EXECUTOR": "mock"}, cfg, websockets_available=True)
        self.assertTrue(none_ok["ok"])

    def test_load_environment_matches_env_loader_export_and_rejects_malformed(self):
        old_cwd = Path.cwd()
        old_val = os.environ.pop("HV_T75_EXPORT_OK", None)
        try:
            with tempfile.TemporaryDirectory() as td:
                try:
                    os.chdir(td)
                    Path(".env").write_text("export HV_T75_EXPORT_OK=ok\n", encoding="utf-8")
                    self.assertTrue(doctor._load_environment())
                    self.assertEqual(os.environ.get("HV_T75_EXPORT_OK"), "ok")

                    # env_loader only strips "export "; tab-separated export would be silently skipped.
                    Path(".env").write_text("export\tHV_T75_EXPORT_TAB=bad\n", encoding="utf-8")
                    self.assertFalse(doctor._load_environment())

                    Path(".env").write_text("export 1INVALID=bad\n", encoding="utf-8")
                    self.assertFalse(doctor._load_environment())
                finally:
                    os.chdir(old_cwd)
        finally:
            if old_val is None:
                os.environ.pop("HV_T75_EXPORT_OK", None)
            else:
                os.environ["HV_T75_EXPORT_OK"] = old_val


if __name__ == "__main__":
    unittest.main()
