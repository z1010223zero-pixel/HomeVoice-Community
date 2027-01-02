"""Offline executor boundaries and simulator configuration invariants."""
import io
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from homevoice.config import Config, load
from homevoice.executors import HomeAssistantExecutor, MockHomeExecutor
from homevoice.security import DeviceSpec


class ExecutorEdges(unittest.TestCase):
    def setUp(self):
        devices = {name: DeviceSpec(name, (), "", ()) for name in (
            "light.a", "climate.a", "switch.a", "media_player.a", "lock.a", "light.bad/path",
        )}
        self.mock = MockHomeExecutor(devices)
        self.marker = "offline-fixture-only"
        self.ha = HomeAssistantExecutor("https://example.invalid", self.marker, devices)
        opener = patch("urllib.request.build_opener")
        self.open = opener.start().return_value.open
        self.addCleanup(opener.stop)

    def reject(self, entity, service, params):
        for executor in (self.mock, self.ha):
            with self.subTest(executor=type(executor).__name__, entity=entity,
                              service=service, params=params):
                result = executor.execute(entity, service, params)
                self.assertFalse(result["dispatched"])
                self.assertFalse(result["ok"])
        self.assertEqual(self.mock.write_count, 0)
        self.open.assert_not_called()

    def test_invalid_ids_are_never_read_or_written(self):
        for entity in (None, [], {}, "", "light.", ".a", "light.a.b", "light.a\n",
                       "light.bad/path", "Light.a", "light.a?b"):
            self.reject(entity, "turn_on", {})
            for executor in (self.mock, self.ha):
                self.assertIsNone(executor.get_state(entity))
        self.open.assert_not_called()

    def test_wrong_domain_and_malformed_arguments(self):
        for args in (
            ("switch.a", "turn_on", {"brightness_pct": 50}),
            ("light.a", "set_temperature", {"temperature": 20}),
            ("climate.a", "send_command", {"command": "power"}),
            ("lock.a", "turn_off", {}),
            ("light.a", [], {}),
            ("light.a", "turn_on", None),
            ("light.a", "turn_on", {"service": "turn_off"}),
            ("light.a", "turn_on", {"entity_id": "switch.a"}),
        ):
            self.reject(*args)

    def test_numeric_limits_and_unsupported_volume(self):
        for entity, service, field, low, high in (
            ("light.a", "turn_on", "brightness_pct", 1, 100),
            ("light.a", "turn_on", "kelvin", 2700, 6500),
            ("climate.a", "set_temperature", "temperature", 10, 35),
            ("media_player.a", "volume_set", "volume_level", 0, 1),
            ("media_player.a", "turn_on", "volume_level", 0, 1),
        ):
            for value in (True, False, float("nan"), float("inf"), -float("inf"),
                          low - 1, high + 1, str(low), 0.5):
                self.reject(entity, service, {field: value})

    def test_inclusive_limits_with_matching_metadata(self):
        for entity, service, field, limits in (
            ("light.a", "turn_on", "brightness_pct", (1, 100)),
            ("light.a", "turn_on", "kelvin", (2700, 6500)),
            ("climate.a", "set_temperature", "temperature", (10, 35)),
        ):
            for value in limits:
                params = {"entity_id": entity, "service": service, field: value}
                self.assertTrue(self.mock.execute(entity, service, params)["ok"])

    def test_concurrent_idempotent_toggles(self):
        workers = 8
        barrier = threading.Barrier(workers, timeout=5)

        def toggle(service):
            barrier.wait()
            return self.mock.execute("switch.a", service, {})

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for service, expected in (("turn_on", "on"), ("turn_off", "off")):
                results = list(pool.map(toggle, [service] * workers))
                self.assertTrue(all(r["ok"] and r["state"] == expected for r in results))
                self.assertEqual(self.mock.get_state("switch.a")["state"], expected)
        self.assertEqual(self.mock.write_count, 2 * workers)

    def test_transport_faults_are_sanitized_without_retries(self):
        reflected = "Bearer " + self.marker
        for sent in (False, True):
            for fault in (
                TimeoutError(reflected),
                HTTPError(self.ha.base_url, 403, reflected, {}, io.BytesIO(reflected.encode())),
                HTTPError(self.ha.base_url, 502, reflected, {}, io.BytesIO(reflected.encode())),
                io.BytesIO(('{"state":"' + reflected).encode()),
                io.BytesIO(b"[NaN]"),
                io.BytesIO(b'{"state":"on","extra":Infinity}'),
            ):
                with self.subTest(sent=sent, fault=type(fault).__name__):
                    self.open.reset_mock()
                    self.open.side_effect = ([io.BytesIO(b"[]")] if sent else []) + [fault]
                    with self.assertNoLogs(level="DEBUG"):
                        result = self.ha.execute("light.a", "turn_on", {})
                    self.assertFalse(self.marker in str(result) or "bearer" in str(result).lower())
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["dispatched"], sent)
                    self.assertEqual(result["verification"], "readback_failed" if sent else "unverifiable")
                    self.assertEqual(self.open.call_count, 2 if sent else 1)


class SimulatorConfigEdges(unittest.TestCase):
    def test_environment_cannot_override_safe_defaults(self):
        for value in ("", "  ", "-1", "NaN", "invalid", "true"):
            with self.subTest(value=value), patch.dict(os.environ, {
                "HOMEVOICE_EXECUTOR": value, "HOMEVOICE_PORT": value,
                "HOMEVOICE_CONFIG": value, "HOMEVOICE_MOCK_CHAT": value,
            }), patch.object(Path, "read_text", return_value="{}"):
                self.assertEqual(load(Path("demo.json")), Config({}, frozenset(), False))

    def test_invalid_json_configuration_fails_closed(self):
        for raw in ('{"mock_chat":-1}', '{"mock_chat":" "}', '{"allow":["demo.missing"]}',
                    '{"allow":[],"allow":[]}', '{"devices":{"demo.a":[" "]}}',
                    "[" * 2000 + "]" * 2000):
            with patch.object(Path, "read_text", return_value=raw), self.assertRaises(ValueError):
                load(Path("demo.json"))
