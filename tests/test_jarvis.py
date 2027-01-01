import unittest
from pathlib import Path
from unittest.mock import patch

from homevoice.brains import create_brain
from homevoice.brains.base import BrainMode, BrainTurnResult, ToolCall
from homevoice.executors import MockHomeExecutor
from homevoice.jarvis import JarvisOrchestrator, TurnConflictError
from homevoice.security import JarvisConfig, PolicyConfig, load_jarvis_config


class _RogueBrain:
    """Scripted brain that always tries to turn on the living room light if invoked."""

    name = "rogue"
    mode = BrainMode.MOCK
    model = "rogue-v1"

    def chat(self, messages, tools, tool_runner):
        tc = ToolCall(
            call_id="rogue-1",
            name="home_control_device",
            arguments={"entity_id": "light.living_room_main", "service": "turn_on", "brightness_pct": 99},
        )
        res = tool_runner(tc)
        return BrainTurnResult(reply="rogue attempted control", provider=self.name, model=self.model, tool_calls=[tc], tool_results=[res])


class JarvisOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.config = load_jarvis_config(Path("examples/jarvis.example.json"))
        self.executor = MockHomeExecutor(self.config.devices)
        self.jarvis = JarvisOrchestrator(self.config, self.executor, create_brain("mock"))

    def test_missing_device_in_existing_room_stops_before_brain(self):
        app = JarvisOrchestrator(self.config, self.executor, _RogueBrain())
        for text, room in (
            ("书房电视静音", "书房"), ("主卧电视静音", "主卧"),
            ("书房空调调到25度", "书房"), ("主卧灯亮度调到50%", "主卧"),
            ("打开客厅NAS插座", "客厅"), ("关闭书房鱼缸加热棒", "书房"),
        ):
            with self.subTest(text=text):
                result = app.handle_text(text)
                self.assertEqual(result["route"], "clarify")
                self.assertEqual(result["reason"], "not_configured:" + room)
                self.assertEqual(result["brain_calls"], 0)
                self.assertEqual(app.brain_calls, 0)
                self.assertEqual(self.executor.write_count, 0)

    def test_configured_room_controls_still_dispatch(self):
        for text, route, entity in (
            ("客厅电视静音", "brain", "remote.living_tv"),
            ("主卧空调调到24度", "brain", "climate.master_ac"),
            ("打开客厅灯", "local_control", "light.living_room_main"),
        ):
            with self.subTest(text=text):
                before = self.executor.write_count
                result = self.jarvis.handle_text(text)
                self.assertEqual(result["route"], route)
                self.assertEqual(self.executor.write_count, before + 1)
                action = result["action_result"] if route == "local_control" else result["tool_results"][0]
                self.assertEqual(action["entity_id"], entity)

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

    def test_p0_1_global_pre_brain_guard_acceptance_cases(self):
        cases = [
            ("别开灯", "reject"),
            ("不要把客厅灯亮度调到50%", "reject"),
            ("别把客厅空调调到二十五度", "reject"),
            ("客厅灯亮度调到50%可以吗", "clarify"),
            ("次卧空调调到二十六度", "clarify"),
            ("卧室灯亮度调到50%", "clarify"),
            # Extra color_temp / IR / multi-step cases
            ("不要把客厅灯色温调到4000K", "reject"),
            ("别按电视换台", "reject"),
            ("不要开灯也不要开空调", "reject"),
            ("客厅灯色温调到4000K行吗", "clarify"),
            ("把客厅空调调到26度好不好？", "clarify"),
            ("打开客厅灯然后关灯", "clarify"),
            # Read-only query mixing bypass regressions (from blind audit)
            ("查看客厅灯状态，不要亮度50%", "reject"),
            ("查一下客厅灯，亮度50%可以吗", "clarify"),
            ("客厅灯状态怎么样，亮度50%行不行", "clarify"),
            ("查一下客厅灯，别让亮度50%", "reject"),
            ("状态怎么样，别把客厅灯亮度变到50%", "reject"),
            ("客厅灯亮度50%可以吗状态怎么样", "clarify"),
            ("客厅灯亮度50%多少度", "clarify"),
            ("查看客厅灯状态，不要亮一点", "reject"),
            ("状态怎么样，不要制冷", "reject"),
            ("卧室灯亮度50%状态怎么样", "clarify"),
            ("客厅灯状态怎么样，色温4000K行吗", "clarify"),
            ("查看电视状态，别换频道", "reject"),
            # Multi-step, conditional, choice & 变亮/变暗 regressions (from blind audit)
            ("把客厅灯亮度调到50%然后客厅空调调到25度", "clarify"),
            ("客厅灯亮度先调到50%再调到80%", "clarify"),
            ("客厅灯亮度调到50%还是60%", "clarify"),
            ("客厅灯亮度调到50%或者60%", "clarify"),
            ("如果回家了把客厅灯亮度调到50%", "clarify"),
            ("以后把客厅灯亮度调到50%", "clarify"),
            ("客厅灯不要变亮", "reject"),
            ("客厅灯别变暗", "reject"),
            ("明天把客厅灯亮度调到50%", "clarify"),
            ("别开着客厅灯", "reject"),
            ("不要关着空调", "reject"),
            ("客厅灯没关掉", "reject"),
            ("客厅灯没关闭", "reject"),
            ("客厅灯没关上", "reject"),
        ]
        rogue_exec = MockHomeExecutor(self.config.devices)
        rogue_jarvis = JarvisOrchestrator(self.config, rogue_exec, _RogueBrain())
        for text, expected_route in cases:
            with self.subTest(text=text):
                res = rogue_jarvis.handle_text(text)
                self.assertEqual(res["route"], expected_route)
                self.assertEqual(res["brain_calls"], 0)
                self.assertEqual(rogue_jarvis.brain_calls, 0)
                self.assertEqual(rogue_exec.write_count, 0)

        # Ensure unconfigured room explicitly reports not_configured.
        second_ac = self.jarvis.handle_text("次卧空调调到二十六度")
        self.assertEqual(second_ac.get("reason"), "not_configured:次卧")
        bedroom_light = self.jarvis.handle_text("卧室灯亮度调到50%")
        self.assertEqual(bedroom_light.get("reason"), "not_configured:卧室")

        # Positive fault-recovery phrasing must not be falsely rejected.
        recovery = rogue_jarvis.handle_text("灯不亮了帮我打开")
        self.assertEqual(recovery["route"], "brain")
        self.assertEqual(recovery["brain_calls"], 1)

        # Read-only AC status queries must not be falsely blocked by "调" inside "空调".
        for q in ("客厅空调状态怎么样", "客厅空调开着吗"):
            with self.subTest(query=q):
                ans = self.jarvis.handle_text(q)
                self.assertEqual(ans["route"], "brain")
                self.assertEqual(self.executor.write_count, 0)

        # Chinese 100% brightness and hundreds kelvin parsing regressions.
        pct100 = self.jarvis.handle_text("客厅灯亮度调到百分之一百")
        self.assertEqual(pct100["route"], "brain")
        self.assertEqual(self.executor.get_state("light.living_room_main")["attributes"]["brightness_pct"], 100)
        k2700 = self.jarvis.handle_text("客厅灯色温调到两千七百开尔文")
        self.assertEqual(k2700["route"], "brain")
        self.assertEqual(self.executor.get_state("light.living_room_main")["attributes"]["kelvin"], 2700)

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

        # Tentative question about unlocking is stopped locally before reaching any brain.
        lock_question = self.jarvis.handle_text("帮我看看能不能解锁大门")
        self.assertEqual(lock_question["route"], "clarify")
        self.assertEqual(lock_question["brain_calls"], 0)

        # Direct non-question phrasing reaching the slow brain is still hard-blocked by the firewall.
        lock_brain = self.jarvis.handle_text("请帮我把大门解锁一下")
        self.assertEqual(lock_brain["route"], "brain")
        self.assertEqual(lock_brain["brain_calls"], 1)
        self.assertEqual(lock_brain["tool_results"][0]["tier"], "TIER_X_FORBIDDEN")
        self.assertEqual(self.executor.write_count, writes_before)

        self.assertTrue(self.jarvis.audit.verify_chain()[0])

    def test_p0_4_idempotency_conflict_and_session_ownership(self):
        first = self.jarvis.handle_text("打开客厅灯", session_id="s1", turn_id="t1")
        self.assertTrue(first["ok"])
        self.assertEqual(first["route"], "local_control")
        self.assertEqual(self.executor.write_count, 1)

        replay = self.jarvis.handle_text("打开客厅灯", session_id="s1", turn_id="t1")
        self.assertTrue(replay.get("replayed"))
        self.assertEqual(replay["route"], first["route"])
        self.assertEqual(self.executor.write_count, 1)
        self.assertEqual(self.jarvis.brain_calls, 0)

        with self.assertRaises(TurnConflictError):
            self.jarvis.handle_text("关闭客厅灯", session_id="s1", turn_id="t1")
        with self.assertRaises(TurnConflictError):
            self.jarvis.handle_text("打开客厅灯", uncertain=True, session_id="s1", turn_id="t1")
        with self.assertRaises(TurnConflictError):
            self.jarvis.handle_text("", session_id="s1", turn_id="t1")

        # Once a session hands off to the brain, subsequent turns stay owned by the brain.
        handed = self.jarvis.handle_text("讲个笑话", session_id="s1", turn_id="t2")
        self.assertEqual(handed["route"], "brain")
        self.assertEqual(self.jarvis.brain_calls, 1)

        after_handoff = self.jarvis.handle_text("打开客厅灯", session_id="s1", turn_id="t3")
        self.assertEqual(after_handoff["route"], "brain")
        self.assertEqual(self.jarvis.brain_calls, 2)

        # Replaying brain turn does not increment brain_calls.
        after_handoff_replay = self.jarvis.handle_text("打开客厅灯", session_id="s1", turn_id="t3")
        self.assertTrue(after_handoff_replay.get("replayed"))
        self.assertEqual(self.jarvis.brain_calls, 2)

        # Pre-brain guard still blocks negation even after handoff.
        neg_after = self.jarvis.handle_text("别把客厅灯亮度调到50%", session_id="s1", turn_id="t4")
        self.assertEqual(neg_after["route"], "reject")
        self.assertEqual(self.jarvis.brain_calls, 2)

        # Resetting session restores fast local path.
        self.jarvis.reset_session("s1")
        back_local = self.jarvis.handle_text("关闭客厅灯", session_id="s1", turn_id="t5")
        self.assertEqual(back_local["route"], "local_control")
        self.assertEqual(self.jarvis.brain_calls, 2)

    def test_turn_lru_and_expiry(self):
        now = 0
        app = JarvisOrchestrator(
            self.config, self.executor, self.jarvis.brain,
            max_turn_cache_entries=2, turn_cache_ttl_seconds=10, time_fn=lambda: now,
        )

        def turn(tid):
            return app.handle_text("打开客厅灯", session_id="s", turn_id=tid)

        turn("a")
        turn("b")
        now = 9
        self.assertTrue(turn("a")["replayed"])
        turn("c")
        self.assertEqual(list(app._turn_cache), [("s", "a"), ("s", "c")])
        now = 10
        self.assertFalse(turn("a").get("replayed"))
        self.assertTrue(turn("c")["replayed"])
        self.assertEqual(self.executor.write_count, 4)

    def test_in_flight_turn_survives_ttl_and_capacity_pressure(self):
        now = 0
        app = JarvisOrchestrator(
            self.config, self.executor, self.jarvis.brain,
            max_turn_cache_entries=1, turn_cache_ttl_seconds=1, time_fn=lambda: now,
        )
        dispatch = app._handle_text_inner

        def slow_dispatch(text, **kwargs):
            nonlocal now
            now = 2
            with self.assertRaisesRegex(ValueError, "too many turns"):
                app.handle_text(text, turn_id="other")
            self.assertEqual(app.handle_text(text, turn_id="busy")["route"], "in_progress")
            return dispatch(text, **kwargs)

        with patch.object(app, "_handle_text_inner", slow_dispatch):
            app.handle_text("打开客厅灯", turn_id="busy")
        self.assertTrue(app.handle_text("打开客厅灯", turn_id="busy")["replayed"])
        self.assertEqual(self.executor.write_count, 1)

    def test_session_lru_and_idle_expiry(self):
        now = 0
        app = JarvisOrchestrator(
            self.config, self.executor, self.jarvis.brain,
            max_sessions=2, session_ttl_seconds=10, time_fn=lambda: now,
        )
        for sid in ("a", "b", "a"):
            self.assertEqual(app.handle_text("讲个笑话", session_id=sid)["route"], "brain")
        now = 1
        app.handle_text("讲个笑话", session_id="c")
        self.assertEqual(list(app._session_handed_off), ["a", "c"])
        self.assertEqual(app.handle_text("打开客厅灯", session_id="b")["route"], "local_control")
        now = 10
        self.assertEqual(app.handle_text("打开客厅灯", session_id="a")["route"], "local_control")
        self.assertEqual(app.handle_text("打开客厅灯", session_id="c")["route"], "brain")

    def test_turn_actor_is_normalized_and_bound(self):
        request = dict(text="打开客厅灯", session_id="s", turn_id="t")
        first = self.jarvis.handle_text(**request, actor=" alice ")
        with self.assertRaises(TurnConflictError):
            self.jarvis.handle_text(**request, actor="bob")
        self.assertEqual(self.jarvis.handle_text(**request, actor="alice"), dict(first, replayed=True))
        self.assertEqual(self.executor.write_count, 1)

    def test_confirmation_limit_is_per_pending_action_and_audited(self):
        app = JarvisOrchestrator(self.config, self.executor, self.jarvis.brain, max_confirm_attempts=3)
        params = {"entity_id": "switch.aquarium_heater", "service": "turn_on"}
        a, b = [app.execute_action(actor="user", action="ha.control", params=params) for _ in range(2)]
        for _ in range(2):
            result = app.confirm_action(a["confirm_id"], approve=True, code="wrong")
            self.assertEqual(result["reason"], "code_mismatch")
        self.assertEqual(app.confirm_action(b["confirm_id"], approve=True, code="wrong")["reason"], "code_mismatch")
        self.assertTrue(app.confirm_action(b["confirm_id"], approve=True, code=b["code"])["ok"])
        locked = app.confirm_action(a["confirm_id"], approve=True, code="wrong")
        self.assertEqual(locked["reason"], "max_attempts_exceeded")
        event = app.audit.recent(1)[0]
        self.assertEqual(event["action"], "confirm.resolve")
        self.assertEqual(event["reason"], "max_attempts_exceeded")
        self.assertEqual(event["params"], {"confirm_id": a["confirm_id"]})
        retry = app.confirm_action(a["confirm_id"], approve=True, code=a["code"])
        self.assertEqual(retry["reason"], "not_found_or_expired")
        self.assertEqual(self.executor.write_count, 1)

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
