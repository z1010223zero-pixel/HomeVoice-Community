import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from homevoice.alerts import TelegramAlertSender, WebhookAlertSender, build_alert_sender_from_env
from homevoice.env_loader import load_dotenv_file
from tools.check_privacy import scan_repository


class PrivacyDotenvAndAlertsTests(unittest.TestCase):
    def test_privacy_scanner_detects_synthetic_leaks_and_passes_repo(self):
        # Current repository must have zero findings.
        self.assertEqual(scan_repository(Path("."), use_git=True), [])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_ip = "192" + ".168.1.99"
            fake_sk = "sk" + "-" + ("A" * 24)
            fake_sk_proj = "sk" + "-proj-" + ("B" * 24)
            fake_model = "\u8363\u8000" + "8"
            (root / "sample.txt").write_text(
                f"host={fake_ip}\nkey={fake_sk}\nproj={fake_sk_proj}\ndevice={fake_model}\n",
                encoding="utf-8",
            )
            findings = scan_repository(root, use_git=False)
            rules = {item[2] for item in findings}
            self.assertIn("private_ipv4", rules)
            self.assertIn("secret_openai_key", rules)
            self.assertEqual(sum(1 for item in findings if item[2] == "secret_openai_key"), 2)
            self.assertIn("personal_device_model", rules)
            # Secrets must be redacted in findings output.
            for _, _, rule, snippet in findings:
                if rule.startswith("secret_"):
                    self.assertEqual(snippet, "[REDACTED]")

    def test_dotenv_loader_respects_existing_env_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "# comment\n"
                "HV_TEST_NEW=hello # inline comment\n"
                'HV_TEST_QUOTED="line1\\nline2"\n'
                'HV_TEST_BSLASH="a\\\\nb"\n'
                'HV_TEST_QCOMMENT="val" # trailing\n'
                "export HV_TEST_EXISTING=from_file\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"HV_TEST_EXISTING": "from_env"}, clear=False):
                for k in ("HV_TEST_NEW", "HV_TEST_QUOTED", "HV_TEST_BSLASH", "HV_TEST_QCOMMENT"):
                    os.environ.pop(k, None)
                load_dotenv_file(env_file)
                self.assertEqual(os.environ["HV_TEST_NEW"], "hello")
                self.assertEqual(os.environ["HV_TEST_QUOTED"], "line1\nline2")
                self.assertEqual(os.environ["HV_TEST_BSLASH"], r"a\nb")
                self.assertEqual(os.environ["HV_TEST_QCOMMENT"], "val")
                self.assertEqual(os.environ["HV_TEST_EXISTING"], "from_env")

                load_dotenv_file(env_file, override=True)
                self.assertEqual(os.environ["HV_TEST_EXISTING"], "from_file")
                for k in ("HV_TEST_NEW", "HV_TEST_QUOTED", "HV_TEST_BSLASH", "HV_TEST_QCOMMENT", "HV_TEST_EXISTING"):
                    os.environ.pop(k, None)

    def test_webhook_and_telegram_alert_senders(self):
        payload = {"confirm_id": "cid1", "code": "123456", "action": "ha.control", "tier": "TIER_2_HIGH_RISK", "params": {"entity_id": "switch.aquarium_heater", "service": "turn_on"}}

        ok_hook = WebhookAlertSender("https://example.invalid/hook", transport=lambda u, p, h, t: (200, "ok"))
        self.assertTrue(ok_hook(payload))

        fail_hook = WebhookAlertSender("https://example.invalid/hook", transport=lambda u, p, h, t: (502, "bad"))
        self.assertFalse(fail_hook(payload))

        def boom(*_args):
            raise RuntimeError("network down")

        err_hook = WebhookAlertSender("https://example.invalid/hook", transport=boom)
        self.assertFalse(err_hook(payload))

        bad_scheme = WebhookAlertSender("file:///etc/passwd", transport=lambda u, p, h, t: (200, "ok"))
        self.assertFalse(bad_scheme(payload))

        tg = TelegramAlertSender("123456:fake_token", "999", transport=lambda u, p, h, t: (200, '{"ok": true}'))
        self.assertTrue(tg(payload))
        self.assertNotIn("fake_token", repr(tg))

        tg_fail = TelegramAlertSender("123456:fake_token", "999", transport=lambda u, p, h, t: (200, '{"ok": false}'))
        self.assertFalse(tg_fail(payload))

        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(build_alert_sender_from_env())
        with patch.dict(os.environ, {"HOMEVOICE_ALERT_WEBHOOK_URL": "https://example.invalid/h"}, clear=True):
            self.assertIsInstance(build_alert_sender_from_env(), WebhookAlertSender)
        with patch.dict(os.environ, {"HOMEVOICE_TELEGRAM_BOT_TOKEN": "tok", "HOMEVOICE_TELEGRAM_CHAT_ID": "1"}, clear=True):
            self.assertIsInstance(build_alert_sender_from_env(), TelegramAlertSender)


if __name__ == "__main__":
    unittest.main()
