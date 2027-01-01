"""Offline discovery and executor matrix, using only standard library fixtures."""
import io
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, call, patch
from urllib.request import HTTPSHandler
from urllib.response import addinfourl

from homevoice.executors import HomeAssistantExecutor, MockHomeExecutor
from homevoice.security import DeviceSpec
from tools import ha_discover as ha

ORIGIN = "https://example.invalid"
MARKER = "fixture_only_marker"
ROOM = "书房 🌙"
NAME = "灯光 · Café e\u0301"


def row(entity, name=NAME):
    return {"entity_id": entity, "attributes": {"friendly_name": name}}


class DiscoveryMatrix(unittest.TestCase):
    def discover(self, body, *, origin=ORIGIN, status=200):
        headers = Message()
        headers["Location"] = "https://other.invalid/" + MARKER
        response = addinfourl(io.BytesIO(body), headers, ORIGIN, status)
        response.msg = "Bearer " + MARKER
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "draft.json"
            with (
                patch.dict(os.environ, HA_URL=origin, HA_TOKEN=MARKER),
                patch.object(sys, "argv", ["discover", "--output", str(path)]),
                patch.object(HTTPSHandler, "https_open", return_value=response) as send,
                patch("urllib.request.HTTPHandler.http_open") as insecure,
                redirect_stdout(out), redirect_stderr(err),
            ):
                code = ha.main()
            insecure.assert_not_called()
            self.assertEqual(send.call_count, int(origin == ORIGIN))
            draft = path.read_text(encoding="utf-8") if path.exists() else None
            for text in (out.getvalue(), err.getvalue(), draft or ""):
                self.assertNotIn(MARKER, text)
                self.assertNotIn("bearer ", text.lower())
            self.assertEqual(code, 1 if draft is None else 0)
            return json.loads(draft) if draft is not None else None

    def test_malformed_and_unsafe_entries_do_not_poison_valid_rows(self):
        rows = [None, False, [], {}, {"entity_id": "light.a"}, row([]),
                {"entity_id": "light.b", "attributes": 1}, row("switch.c", None),
                row("light.d", "  "), row("light.e", "bad\u202e"), row("light.f", "x" * 81)]
        rows += [row(value) for value in (
            "light.", "light../x", "light.a%2Fb", "light.a?x", "light.a#b", "light.a\n",
            "light.灯", "Light.a", "lock.a", "light.a.b", "switch.a b",
        )]
        rows.append(row("remote.ok"))
        self.assertEqual(list(self.discover(json.dumps(rows).encode())["devices"]), ["remote.ok"])

    def test_large_duplicate_unicode_names_keep_distinct_sorted_ids(self):
        ids = [f"light.item_{i:05}" for i in range(20000)]
        body = json.dumps([row(key, " " + NAME + " ") for key in reversed(ids)],
                          ensure_ascii=False).encode()
        draft = self.discover(body)
        self.assertEqual(list(draft["devices"]), ids)
        self.assertTrue(all(item == {"aliases": [NAME], "room": "", "capabilities": []}
                            for item in draft["devices"].values()))
        self.assertFalse(any(draft["policy"].values()))

    def test_reflected_credentials_and_unrelated_authorization_headers(self):
        rows = [row("light.safe"), row("switch." + MARKER), row("light.a", MARKER),
                row("light.b", "Bearer " + MARKER), row("light.c", "Authorization: bEaReR other")]
        self.assertEqual(list(self.discover(json.dumps(rows).encode())["devices"]), ["light.safe"])

    def test_refuse_non_https_before_transport(self):
        for origin in ("http://example.invalid", "ftp://example.invalid", "//example.invalid"):
            with self.subTest(origin=origin):
                self.assertIsNone(self.discover(b"[]", origin=origin))

    def test_redirects_never_forward_authorization(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                self.assertIsNone(self.discover(json.dumps([row("light.ok")]).encode(), status=status))

    def test_bounded_read_rejects_valid_prefix_of_oversized_body(self):
        valid = json.dumps([row("light.ok")]).encode()
        with patch.object(ha, "MAX_STATE_BYTES", len(valid)):
            self.assertIsNotNone(self.discover(valid))
            self.assertIsNone(self.discover(valid + b" " * 4096))
            self.assertIsNone(self.discover(valid[:-1]))
            with patch.object(ha, "build_opener") as opener:
                stream = opener.return_value.open.return_value.__enter__.return_value
                stream.read.return_value = valid + b" "
                with self.assertRaises(ValueError):
                    ha.states(ORIGIN, MARKER)
                stream.read.assert_called_once_with(len(valid) + 1)


class ExecutorMatrix(unittest.TestCase):
    domains = ("climate", "light", "switch", "cover", "media_player", "fan")

    def setUp(self):
        entities = [domain + ".sample" for domain in self.domains]
        devices = {key: DeviceSpec(key, (NAME,), ROOM, ()) for key in entities}
        self.mock = MockHomeExecutor(devices)
        self.ha = HomeAssistantExecutor(ORIGIN, MARKER, devices)
        self.ha._request = Mock()

    def check_action(self, domain, service, params, state, attrs):
        entity = domain + ".sample"
        body = {"entity_id": entity, **params}
        if "kelvin" in body:
            body["color_temp_kelvin"] = body.pop("kelvin")
        snapshot = {"entity_id": entity, "state": state,
                    "attributes": {"room": ROOM, "friendly_name": NAME, **attrs}}
        self.ha._request.reset_mock()
        self.ha._request.side_effect = [[], snapshot]
        for executor in (self.mock, self.ha):
            result = executor.execute(entity, service, params)
            self.assertEqual((result["dispatched"], result["verification"], result["ok"],
                              result["readback"]), (True, "verified", True, state))
        self.assertEqual(self.ha._request.call_args_list, [
            call("POST", f"/api/services/{domain}/{service}", body),
            call("GET", "/api/states/" + entity, timeout=0.5),
        ])
        for key, value in params.items():
            self.assertEqual(self.mock.get_state(entity)["attributes"][key], value)

    def test_climate_default_and_configurable_limits(self):
        for temperature in (10, 16, 30, 35):
            with self.subTest(temperature=temperature):
                self.check_action("climate", "set_temperature", {"temperature": temperature},
                                  "cool", {"temperature": float(temperature)})

    def test_light_endpoints_and_quantization(self):
        for pct, raw, kelvin in ((1, 2, 2700), (1, 3, 2700), (100, 255, 6500)):
            self.check_action("light", "turn_on", {"brightness_pct": pct, "kelvin": kelvin},
                              "on", {"brightness": raw, "color_temp_kelvin": kelvin})

    def test_binary_power(self):
        for domain in ("switch", "media_player", "fan"):
            self.check_action(domain, "turn_on", {}, "on", {})
            self.check_action(domain, "turn_off", {}, "off", {})

    def test_unicode_metadata_and_domain_attributes(self):
        states = {
            "cover.sample": ("open", {"current_position": 100}),
            "media_player.sample": ("playing", {"media_title": "夜曲 🎵"}),
            "fan.sample": ("on", {"percentage": 50}),
        }

        def read(method, path):
            entity = path.split("/")[-1]
            state, attrs = states.get(entity, ("off", {}))
            return {"entity_id": entity, "state": state,
                    "attributes": {"room": ROOM, "friendly_name": NAME, **attrs}}

        self.ha._request.side_effect = read
        for executor in (self.mock, self.ha):
            for item in executor.list_devices():
                self.assertEqual((item["room"], item["aliases"]), (ROOM, [NAME]))
                self.assertEqual(item["attributes"]["room"], ROOM)
                if executor is self.ha:
                    self.assertEqual(item["attributes"]["friendly_name"], NAME)
                    state, attrs = states.get(item["entity_id"], ("off", {}))
                    self.assertEqual(item["state"], state)
                    self.assertTrue(attrs.items() <= item["attributes"].items())

    def reject(self, domain, service, params):
        entity = domain + ".sample"
        before = self.mock.get_state(entity)
        writes = self.mock.write_count
        for executor in (self.mock, self.ha):
            with self.subTest(executor=type(executor).__name__):
                result = executor.execute(entity, service, params)
                self.assertEqual((result["dispatched"], result["ok"], result["verification"]),
                                 (False, False, "unverifiable"))
        self.assertEqual(self.mock.write_count, writes)
        self.assertEqual(self.mock.get_state(entity), before)
        self.ha._request.assert_not_called()

    def test_invalid_numbers_never_dispatch(self):
        for domain, service, field, invalid in (
            ("light", "turn_on", "brightness_pct", (-1, 0, 101, 50.5)),
            ("light", "turn_on", "kelvin", (0, 2699, 6501, 4000.5)),
            ("climate", "set_temperature", "temperature", (9, 36, 23.5)),
        ):
            for value in (*invalid, True, None, "20", float("inf"), float("nan")):
                with self.subTest(field=field, value=value):
                    self.reject(domain, service, {field: value})

    def test_wrong_domain_and_unsupported_services(self):
        for domain in self.domains:
            for service, params, allowed in (
                ("turn_on", {"brightness_pct": 50}, "light"),
                ("turn_on", {"kelvin": 3000}, "light"),
                ("set_temperature", {"temperature": 20}, "climate"),
                ("send_command", {"command": "power"}, "remote"),
            ):
                if domain != allowed:
                    with self.subTest(domain=domain, params=params):
                        self.reject(domain, service, params)
        self.reject("cover", "set_cover_position", {"position": 50})
        self.reject("media_player", "turn_on", {"volume_level": 0.5})
        self.reject("fan", "turn_on", {"percentage": 100})

    def test_concurrent_readbacks_are_bound_to_each_request(self):
        barrier = Barrier(3)
        snapshots = {
            "light.sample": {"state": "on", "attributes": {"brightness": 255}},
            "fan.sample": {"state": "off"},
            "switch.sample": {"state": "on", "entity_id": "fan.sample"},
        }

        def request(method, path, body=None, **kwargs):
            if method == "POST":
                return []
            barrier.wait(timeout=5)
            return snapshots[path.split("/")[-1]]

        self.ha._request.side_effect = request
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(self.ha.execute, entity, "turn_on", params)
                       for entity, params in (("light.sample", {"brightness_pct": 100}),
                                              ("fan.sample", {}), ("switch.sample", {}))]
            results = [future.result() for future in futures]
        self.assertEqual([(r["entity_id"], r["verification"], r["readback"]) for r in results],
                         [("light.sample", "verified", "on"), ("fan.sample", "mismatch", "off"),
                          ("switch.sample", "readback_failed", None)])
