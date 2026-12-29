"""HTTP boundary tests: no network access, no physical devices."""
import unittest
from unittest.mock import Mock

from homevoice.executors import HomeAssistantExecutor


class ReadbackTests(unittest.TestCase):
    def run_action(self, result, service="turn_on", entity="light.sample", **params):
        executor = HomeAssistantExecutor("https://example.invalid", "stub", {})
        executor._request = Mock(side_effect=[[], result])
        response = executor.execute(entity, service, params)
        calls = executor._request.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["POST", "GET"])
        self.assertEqual(calls[1].args[1], "/api/states/" + entity)
        self.post = calls[0].args[2]
        return response

    def check_result(self, result, verification, dispatched=True):
        self.assertIs(result["dispatched"], dispatched)
        self.assertEqual(result["verification"], verification)
        self.assertIs(result["ok"], dispatched and verification == "verified")

    def test_readback_error(self):
        for failure in [TimeoutError(), RuntimeError("private detail"), ValueError(), OSError()]:
            with self.subTest(failure=type(failure)):
                result = self.run_action(failure)
                self.check_result(result, "readback_failed")
                self.assertNotIn("private detail", str(result))

    def test_malformed_readback(self):
        for value in [None, [], {}, {"state": "unknown"}, {"state": "unavailable"},
                      {"entity_id": "light.other", "state": "on"}]:
            with self.subTest(value=value):
                self.check_result(self.run_action(value), "readback_failed")

    def test_switch(self):
        for service, expected, wrong in [("turn_on", "on", "off"), ("turn_off", "off", "on")]:
            self.check_result(self.run_action({"state": wrong}, service), "mismatch")
            result = self.run_action({"state": expected}, service)
            self.check_result(result, "verified")
            self.assertEqual(result["readback"], expected)

    def test_hvac(self):
        for mode in ("heat", "cool", "dry", "auto", "heat_cool", "fan_only"):
            self.check_result(self.run_action({"state": mode}, entity="climate.sample"), "verified")
        self.check_result(self.run_action({"state": "cool"}), "mismatch")

    def test_setpoint_not_current_temperature(self):
        for attrs, outcome in [
            ({"current_temperature": 24}, "readback_failed"),
            ({"temperature": 23, "current_temperature": 24}, "mismatch"),
            ({"temperature": 24.0}, "verified"),
        ]:
            self.check_result(self.run_action({"state": "cool", "attributes": attrs},
                              "set_temperature", "climate.sample", temperature=24), outcome)

    def test_brightness(self):
        for attrs, outcome in [
            ({"brightness": 127}, "verified"), ({"brightness": 128}, "verified"),
            ({"brightness_pct": 50}, "verified"), ({"brightness": 50}, "mismatch"),
            ({"brightness": True}, "readback_failed"), ({}, "readback_failed"),
        ]:
            self.check_result(self.run_action({"state": "on", "attributes": attrs},
                                              brightness_pct=50), outcome)

    def test_kelvin_and_combined_targets(self):
        for state, brightness, kelvin, outcome in [
            ("on", 255, 4000, "verified"), ("on", 255, 3000, "mismatch"),
            ("on", 100, 4000, "mismatch"), ("off", 255, 4000, "mismatch"),
            ("on", 255, None, "readback_failed"),
        ]:
            attrs = {"brightness": brightness, "color_temp_kelvin": kelvin}
            self.check_result(self.run_action({"state": state, "attributes": attrs},
                                              brightness_pct=100, kelvin=4000), outcome)
            self.assertEqual(self.post["color_temp_kelvin"], 4000)
            self.assertNotIn("kelvin", self.post)

    def test_full_gateway_payload(self):
        executor = HomeAssistantExecutor("https://example.invalid", "stub", {})
        light = "light.sample"
        params = {"entity_id": light, "service": "turn_on", "brightness_pct": 100}
        snapshot = {"entity_id": light, "state": "on", "attributes": {"brightness": 254}}
        executor._request = Mock(side_effect=[[], snapshot])
        self.check_result(executor.execute(light, "turn_on", params), "mismatch")
        self.assertEqual(executor._request.call_args_list[0].args[2],
                         {"entity_id": light, "brightness_pct": 100})

    def test_direct_kelvin_readback(self):
        state = {"state": "on", "attributes": {"kelvin": 3500}}
        self.check_result(self.run_action(state, kelvin=3500), "verified")

    def test_ir_no_state_proof(self):
        executor = HomeAssistantExecutor("https://example.invalid", "stub", {})
        executor._request = Mock(return_value=[])
        result = executor.execute("remote.sample", "send_command", {"command": "power"})
        self.check_result(result, "unverifiable")
        executor._request.assert_called_once_with("POST", "/api/services/remote/send_command",
                                                  {"entity_id": "remote.sample", "command": "power"})

    def test_no_retry_after_post_timeout(self):
        executor = HomeAssistantExecutor("https://example.invalid", "stub", {})
        executor._request = Mock(side_effect=TimeoutError())
        self.check_result(executor.execute("light.sample", "turn_on", {}), "unverifiable", False)
        executor._request.assert_called_once()

    def test_missing_target_or_wrong_service(self):
        executor = HomeAssistantExecutor("https://example.invalid", "stub", {})
        executor._request = Mock()
        for service, params in [("set_temperature", {}), ("turn_off", {"kelvin": 3200}),
                                ("send_command", {}), ("turn_on", {"brightness_pct": True})]:
            self.check_result(executor.execute("light.sample", service, params), "unverifiable", False)
        executor._request.assert_not_called()
