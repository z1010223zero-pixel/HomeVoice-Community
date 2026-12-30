import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from homevoice.security import (
    AuditLog,
    ConfirmationStore,
    SecurityPolicy,
    Tier,
    load_jarvis_config,
)


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.policy = SecurityPolicy(self.config.policy)

    def test_tiers_and_hard_blocks(self):
        self.assertEqual(self.policy.evaluate("devices.list").tier, Tier.TIER_0_READ)
        self.assertTrue(self.policy.evaluate("ha.get_state", {"entity_id": "light.living_room_main"}).allowed)

        safe = self.policy.evaluate("ha.control", {"entity_id": "light.living_room_main", "service": "turn_on", "brightness_pct": 50})
        self.assertTrue(safe.allowed)
        self.assertEqual(safe.tier, Tier.TIER_1_SAFE_CONTROL)
        self.assertFalse(safe.requires_confirm)

        t2 = self.policy.evaluate("ha.control", {"entity_id": "switch.aquarium_heater", "service": "turn_on"})
        self.assertTrue(t2.allowed)
        self.assertEqual(t2.tier, Tier.TIER_2_HIGH_RISK)
        self.assertTrue(t2.requires_confirm)

        for action, params in [
            ("shell.exec", {"cmd": "id"}),
            ("ha.control", {"entity_id": "lock.front_door", "service": "turn_on"}),
            ("ha.control", {"entity_id": "switch.nas_plug", "service": "turn_off"}),
            ("ha.control", {"entity_id": "light.unknown", "service": "turn_on"}),
        ]:
            decision = self.policy.evaluate(action, params)
            self.assertFalse(decision.allowed)
            self.assertEqual(decision.tier, Tier.TIER_X_FORBIDDEN)

    def test_ac_temperature_bounds_and_types(self):
        for ok_temp in (16, 24, 30):
            d = self.policy.evaluate(
                "ha.control",
                {"entity_id": "climate.master_ac", "service": "set_temperature", "temperature": ok_temp},
            )
            self.assertTrue(d.allowed)

        for bad_temp in (15, 31, True, "24", 24.5):
            d = self.policy.evaluate(
                "ha.control",
                {"entity_id": "climate.master_ac", "service": "set_temperature", "temperature": bad_temp},
            )
            self.assertFalse(d.allowed)
            self.assertEqual(d.tier, Tier.TIER_X_FORBIDDEN)

    def test_confirmation_strict_bool_single_use_and_ttl(self):
        store = ConfirmationStore()
        item = store.create("owner", "ha.control", {"entity_id": "switch.aquarium_heater", "service": "turn_on"}, ttl_sec=60.0)
        for non_bool in ("false", "true", 1, 0, None):
            with self.assertRaises(ValueError):
                store.consume(item.confirm_id, approve=non_bool, code=item.code)

        # Wrong code does not approve, and locks out after 5 failed attempts.
        ok, _, reason = store.consume(item.confirm_id, approve=True, code="000000")
        self.assertFalse(ok)
        self.assertEqual(reason, "code_mismatch")

        # Domain/capability enforcement on control params.
        for bad_params in (
            {"entity_id": "light.living_room_main", "service": "send_command", "command": "power"},
            {"entity_id": "climate.living_ac", "service": "turn_on", "brightness_pct": 50},
            {"entity_id": "climate.living_ac", "service": "turn_on", "kelvin": 4000},
        ):
            d_bad = self.policy.evaluate("ha.control", bad_params)
            self.assertFalse(d_bad.allowed)
            self.assertEqual(d_bad.tier, Tier.TIER_X_FORBIDDEN)

        # Brute-force lockout destroys item on 5th mismatch.
        lock_item = store.create("owner", "ha.control", {"entity_id": "switch.aquarium_heater", "service": "turn_on"}, ttl_sec=60.0)
        wrong = "999999" if lock_item.code != "999999" else "888888"
        for _ in range(4):
            ok_w, _, r_w = store.consume(lock_item.confirm_id, approve=True, code=wrong)
            self.assertFalse(ok_w)
            self.assertEqual(r_w, "code_mismatch")
        ok_lock, _, r_lock = store.consume(lock_item.confirm_id, approve=True, code=wrong)
        self.assertFalse(ok_lock)
        self.assertEqual(r_lock, "max_attempts_exceeded")
        ok_after, _, r_after = store.consume(lock_item.confirm_id, approve=True, code=lock_item.code)
        self.assertFalse(ok_after)
        self.assertEqual(r_after, "not_found_or_expired")

        # Correct approval succeeds once and is then consumed.
        ok, resolved, reason = store.consume(item.confirm_id, approve=True, code=item.code)
        self.assertTrue(ok)
        self.assertIsNotNone(resolved)
        self.assertEqual(reason, "approved")

        ok_again, _, reason_again = store.consume(item.confirm_id, approve=True, code=item.code)
        self.assertFalse(ok_again)
        self.assertEqual(reason_again, "not_found_or_expired")

        expired = store.create("owner", "ha.control", {}, ttl_sec=-1.0)
        ok_exp, _, reason_exp = store.consume(expired.confirm_id, approve=True, code=expired.code)
        self.assertFalse(ok_exp)
        self.assertEqual(reason_exp, "not_found_or_expired")

    def test_audit_chain_integrity_and_secret_redaction(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "audit.jsonl"
            audit = AuditLog(path)
            entry = audit.append(
                actor="tester",
                action="ha.control",
                tier=Tier.TIER_1_SAFE_CONTROL,
                outcome="ok",
                reason="ok",
                params={"entity_id": "light.living_room_main", "api_token": "should-hide", "nested": {"password": "abc"}},
            )
            self.assertEqual(entry["params"]["api_token"], "[REDACTED]")
            self.assertEqual(entry["params"]["nested"]["password"], "[REDACTED]")

            valid, count = audit.verify_chain()
            self.assertTrue(valid)
            self.assertEqual(count, 1)

            # Reload from disk and verify intact.
            reloaded = AuditLog(path)
            self.assertEqual(reloaded.verify_chain(), (True, 1))

            # Tamper file and confirm chain check fails.
            tampered = json.loads(path.read_text(encoding="utf-8").strip())
            tampered["reason"] = "forged"
            path.write_text(json.dumps(tampered) + "\n", encoding="utf-8")
            broken = AuditLog(path)
            self.assertFalse(broken.verify_chain()[0])


if __name__ == "__main__":
    unittest.main()
