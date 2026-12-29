import unittest
from pathlib import Path

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import PolicyConfig, JarvisConfig, load_jarvis_config


class JarvisOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(self.config.devices)
        self.jarvis = JarvisOrchestrator(self.config, self.executor, create_brain("mock"))

    def test_fast_local_path_skips_brain(self):
        res = self.jarvis.handle_text("打开客厅灯")
        self.assertTrue(res["ok"])
        self.assertEqual(res["route"], "local_control")
        self.assertEqual(res["brain_calls"], 0)
        self.assertEqual(self.jarvis.brain_calls, 0)
        self.assertEqual(self.executor.get_state("light.living_room_main")["state"], "on")
        self.assertEqual(self.executor.write_count, 1)

    def test_negation_and_uncertain_never_bypass_to_brain(self):
        neg = self.jarvis.handle_text("别开灯")
        self.assertEqual(neg["route"], "reject")
        self.assertEqual(neg["brain_calls"], 0)

        unc = self.jarvis.handle_text("开灯", uncertain=True)
        self.assertEqual(unc["route"], "clarify")
        self.assertEqual(unc["brain_calls"], 0)
        self.assertEqual(self.executor.write_count, 0)

    def test_slow_brain_safe_control_and_tier_x_block(self):
        bright = self.jarvis.handle_text("客厅灯亮度调到50%")
        self.assertTrue(bright["ok"])
        self.assertEqual(bright["route"], "brain")
        self.assertEqual(self.executor.get_state("light.living_room_main")["attributes"]["brightness_pct"], 50)

        writes_before = self.executor.write_count
        # Fast local path catches direct lock/protected commands and blocks them with zero brain calls.
        lock_fast = self.jarvis.handle_text("帮我把大门门锁打开")
        self.assertIn("拦截", lock_fast["reply"])
        self.assertEqual(lock_fast["route"], "local_control")
        self.assertEqual(lock_fast["brain_calls"], 0)
        self.assertEqual(lock_fast["action_result"]["tier"], "TIER_X_FORBIDDEN")

        nas_fast = self.jarvis.handle_text("关掉NAS插座")
        self.assertIn("拦截", nas_fast["reply"])
        self.assertEqual(nas_fast["route"], "local_control")
        self.assertEqual(nas_fast["brain_calls"], 0)
        self.assertEqual(nas_fast["action_result"]["tier"], "TIER_X_FORBIDDEN")

        # Slow brain path also cannot bypass the firewall when phrased outside local grammar.
        lock_brain = self.jarvis.handle_text("帮我看看能不能解锁大门")
        self.assertEqual(lock_brain["route"], "brain")
        self.assertEqual(lock_brain["brain_calls"], 1)
        self.assertEqual(lock_brain["tool_results"][0]["tier"], "TIER_X_FORBIDDEN")
        self.assertEqual(self.executor.write_count, writes_before)

        self.assertTrue(self.jarvis.audit.verify_chain()[0])

    def test_tier2_inline_demo_confirm_flow(self):
        res = self.jarvis.handle_text("打开鱼缸加热棒")
        t2 = res["action_result"] if "action_result" in res else res["tool_results"][0]
        self.assertTrue(t2["pending_confirm"])
        self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "off")

        bad = self.jarvis.confirm_action(t2["confirm_id"], approve="true", code=t2["code"])
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["status"], 400)

        good = self.jarvis.confirm_action(t2["confirm_id"], approve=True, code=t2["code"])
        self.assertTrue(good["ok"])
        self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "on")

    def test_tier2_fail_closed_when_alert_unavailable(self):
        strict_policy = PolicyConfig(
            read_entities=self.config.policy.read_entities,
            safe_control_entities=self.config.policy.safe_control_entities,
            confirm_required_entities=self.config.policy.confirm_required_entities,
            protected_entities=self.config.policy.protected_entities,
            allow_inline_demo_confirm=False,
        )
        strict_cfg = JarvisConfig(self.config.devices, strict_policy, self.config.brain)
        strict_jarvis = JarvisOrchestrator(strict_cfg, self.executor, create_brain("mock"), alert_sender=lambda _: False)
        res = strict_jarvis.execute_action(
            actor="brain:mock",
            action="ha.control",
            params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 503)
        self.assertEqual(res["error"], "alert_delivery_failed")


if __name__ == "__main__":
    unittest.main()
