"""Docs link integrity and multi-room concurrent offline E2E regression matrix."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import threading
import unittest

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gadget_hub import GadgetHub, connect_websocket
from homevoice.gateway_server import create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import load_jarvis_config
from tests.test_gadget_hub import _http_json, _sample_hello, _wait_for_device

ROOT = Path(__file__).resolve().parents[1]
_FENCED_RE = re.compile(r"```[\s\S]*?```")
_LINK_RE = re.compile(r"\]\(([^)]+)\)")
_SKIP_PARTS = {".git", ".gradle", "build", "__pycache__", ".venv"}


class DocsIntegrityMatrixTests(unittest.TestCase):
    def test_all_local_markdown_links_resolve(self):
        checked_docs = 0
        checked_links = 0
        broken = []
        for path in sorted(ROOT.rglob("*.md")):
            if any(part in _SKIP_PARTS for part in path.parts):
                continue
            checked_docs += 1
            text = _FENCED_RE.sub("", path.read_text(encoding="utf-8", errors="replace"))
            for match in _LINK_RE.finditer(text):
                raw = match.group(1).strip()
                if not raw or raw.startswith("#") or "://" in raw or raw.startswith("mailto:"):
                    continue
                target = raw.split("#", 1)[0].split("?", 1)[0]
                if not target:
                    continue
                checked_links += 1
                if not (path.parent / target).resolve().exists():
                    broken.append(f"{path.relative_to(ROOT)} -> {raw}")
        self.assertGreaterEqual(checked_docs, 15)
        self.assertGreaterEqual(checked_links, 1)
        self.assertEqual(broken, [])


class MultiRoomOfflineE2EMatrixTests(unittest.TestCase):
    def setUp(self):
        self.token = "synthetic-e2e-bearer-token-t103"
        config = load_jarvis_config(ROOT / "examples" / "jarvis.example.json")
        self.executor = MockHomeExecutor(config.devices)
        self.app = JarvisOrchestrator(config, self.executor, create_brain("mock"))
        self.hub = GadgetHub(self.app, urgent_push_agents={"pager"})
        server = create_server(self.app, port=0, api_token=self.token, gadget_hub=self.hub)
        self.addCleanup(server.server_close)
        self.host, self.port = server.server_address
        self.base = f"http://{self.host}:{self.port}"
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)

    def _post(self, path, payload, token=None, expected=200):
        headers = {"Authorization": f"Bearer {self.token if token is None else token}"}
        status, result = _http_json("POST", self.base + path, payload, headers=headers)
        self.assertEqual(status, expected, f"{path}: {result}")
        self.assertNotIn(self.token, json.dumps(result, ensure_ascii=False))
        return result

    def test_concurrent_multiroom_dedup_and_no_cross_room_drift(self):
        requests = [
            ("s-living", "dup-living", "客厅空调调到25度"),
            ("s-living", "dup-living", "客厅空调调到25度"),
            ("s-master", "dup-master", "主卧空调调到23度"),
            ("s-master", "dup-master", "主卧空调调到23度"),
        ]
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [
                pool.submit(
                    self._post,
                    "/v1/chat",
                    {"session_id": sid, "turn_id": tid, "text": text},
                )
                for sid, tid, text in requests
            ]
            results = [f.result() for f in futures]
        self.assertEqual(len(results), 4)
        self.assertEqual(self.executor.write_count, 2)
        self.assertEqual(self.executor.get_state("climate.living_ac")["attributes"]["temperature"], 25)
        self.assertEqual(self.executor.get_state("climate.master_ac")["attributes"]["temperature"], 23)
        replayed = sum(1 for r in results if r.get("replayed"))
        self.assertEqual(replayed, 2)

    def test_confirm_wrong_code_rejected_and_auth_failures_never_echo_token(self):
        bad_token = "wrong-synthetic-secret-t103"
        status, body = _http_json(
            "POST",
            self.base + "/v1/chat",
            {"session_id": "auth", "turn_id": "unauth", "text": "打开客厅灯"},
            headers={"Authorization": f"Bearer {bad_token}"},
        )
        self.assertEqual(status, 401)
        serialized = json.dumps(body, ensure_ascii=False)
        self.assertNotIn(bad_token, serialized)
        self.assertNotIn(self.token, serialized)

        start = self._post(
            "/v1/chat",
            {"session_id": "confirm-s", "turn_id": "confirm-1", "text": "打开鱼缸加热棒"},
        )["action_result"]
        self.assertTrue(start["pending_confirm"])
        self.assertEqual(self.executor.write_count, 0)

        wrong = self._post(
            "/v1/confirm/" + start["confirm_id"],
            {"approve": True, "code": "000000"},
            expected=400,
        )
        self.assertIn("reason", wrong)
        self.assertEqual(self.executor.write_count, 0)
        self.assertEqual(self.executor.get_state("switch.aquarium_heater")["state"], "off")

    def test_dnd_urgent_override_and_forbidden_push_over_websocket(self):
        ws = connect_websocket(self.host, self.port, headers={"Authorization": f"Bearer {self.token}"})
        self.addCleanup(ws.close)

        def receive():
            return json.loads(ws.recv_frame()[1])

        ws.send_text(json.dumps(_sample_hello("desk")))
        self.assertEqual(receive()["type"], "welcome")
        _wait_for_device(self.base, {"Authorization": f"Bearer {self.token}"}, "desk")
        self.assertTrue(self._post("/v1/devices/desk/dnd", {"dnd_active": True})["dnd_active"])

        denied = self._post(
            "/v1/push",
            {
                "room": "study",
                "source_agent": "routine",
                "priority": "urgent",
                "respect_dnd": False,
                "speak_text": "非白名单播报",
            },
            expected=403,
        )
        self.assertEqual(denied["error"], "urgent_push_forbidden")

        allowed = self._post(
            "/v1/push",
            {
                "room": "study",
                "source_agent": "pager",
                "priority": "urgent",
                "respect_dnd": False,
                "speak_text": "门窗传感器触发",
            },
        )
        self.assertTrue(allowed["spoken"])
        frame = receive()
        self.assertEqual(frame["type"], "proactive_push")
        self.assertEqual(frame["push_id"], allowed["push_id"])
