import json
import unittest

from homevoice.brains import HOMEVOICE_TOOLS, ToolCall, create_brain, list_supported_brains
from homevoice.brains.doubao_realtime import (
    EVENT_START_SESSION,
    DoubaoRealtimeBrain,
    DoubaoRealtimeConfig,
    decode_realtime_frame,
    encode_realtime_frame,
)
from homevoice.brains.gemini_live import (
    GeminiLiveBrain,
    GeminiLiveConfig,
    build_setup_message,
    extract_tool_calls,
)
from homevoice.brains.openai_compat import OpenAICompatibleBrain


class BrainTests(unittest.TestCase):
    def test_catalog_contains_core_providers(self):
        names = {item["provider"] for item in list_supported_brains()}
        for expected in ("mock", "doubao", "deepseek", "qwen", "openai", "ollama", "doubao-realtime", "gemini-live"):
            self.assertIn(expected, names)

    def test_mock_brain_emits_expected_tool_calls(self):
        brain = create_brain("mock")
        seen = []

        def fake_runner(tc: ToolCall):
            seen.append(tc)
            if tc.name == "home_list_devices":
                return {"ok": True, "devices": [{"aliases": ["客厅灯"], "room": "客厅", "state": "off"}]}
            if tc.arguments.get("entity_id") == "lock.front_door":
                return {"ok": False, "tier": "TIER_X_FORBIDDEN", "reason": "hard-blocked"}
            if tc.arguments.get("entity_id") == "switch.aquarium_heater":
                return {"ok": False, "pending_confirm": True, "confirm_id": "cid123", "code": "654321"}
            return {"ok": True, "readback": "on"}

        r1 = brain.chat([{"role": "user", "content": "家里现在状态怎么样"}], HOMEVOICE_TOOLS, fake_runner)
        self.assertIn("客厅灯", r1.reply)
        r2 = brain.chat([{"role": "user", "content": "打开大门门锁"}], HOMEVOICE_TOOLS, fake_runner)
        self.assertIn("拦截", r2.reply)
        r3 = brain.chat([{"role": "user", "content": "打开鱼缸加热棒"}], HOMEVOICE_TOOLS, fake_runner)
        self.assertIn("cid123", r3.reply)
        r4 = brain.chat([{"role": "user", "content": "客厅灯亮度调到50%"}], HOMEVOICE_TOOLS, fake_runner)
        self.assertIn("50%", r4.reply)
        self.assertEqual(len(seen), 4)

    def test_mock_brain_zero_cross_room_fallback(self):
        brain = create_brain("mock")
        seen = []

        def fake_runner(tc: ToolCall):
            seen.append(tc)
            return {"ok": True, "readback": "on"}

        for prompt in (
            "次卧空调调到二十六度",
            "卧室灯亮度调到50%",
            "空调调到24度",
        ):
            with self.subTest(prompt=prompt):
                res = brain.chat([{"role": "user", "content": prompt}], HOMEVOICE_TOOLS, fake_runner)
                self.assertEqual(res.tool_calls, [])
        self.assertEqual(seen, [])

    def test_openai_compatible_doubao_tool_loop(self):
        calls = []

        def stub_transport(url, payload, headers, timeout):
            calls.append((url, payload, headers))
            if len(calls) == 1:
                return {
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{
                                "id": "tc-1",
                                "type": "function",
                                "function": {
                                    "name": "home_control_device",
                                    "arguments": json.dumps({
                                        "entity_id": "light.living_room_main",
                                        "service": "turn_on",
                                        "brightness_pct": 80,
                                    }),
                                },
                            }],
                        }
                    }],
                    "usage": {"total_tokens": 42},
                }
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "好的，客厅主灯已调到80%。",
                    }
                }]
            }

        brain = OpenAICompatibleBrain("doubao", api_key="test-placeholder", transport=stub_transport)
        ran = []
        result = brain.chat(
            [{"role": "user", "content": "把客厅灯调亮一点"}],
            HOMEVOICE_TOOLS,
            lambda tc: (ran.append(tc) or {"ok": True, "readback": "on"}),
        )
        self.assertEqual(result.provider, "doubao")
        self.assertEqual(result.reply, "好的，客厅主灯已调到80%。")
        self.assertEqual(len(ran), 1)
        self.assertEqual(ran[0].arguments["brightness_pct"], 80)
        self.assertTrue(calls[0][0].startswith("https://ark.cn-beijing.volces.com/api/v3/"))
        self.assertEqual(calls[0][2]["Authorization"], "Bearer test-placeholder")
        self.assertEqual(calls[1][1]["messages"][-1]["role"], "tool")

    def test_openai_compatible_missing_key_error(self):
        brain = OpenAICompatibleBrain("deepseek", api_key="")
        with self.assertRaises(RuntimeError) as ctx:
            brain.chat([{"role": "user", "content": "你好"}], HOMEVOICE_TOOLS, lambda _: {})
        self.assertIn("DEEPSEEK_API_KEY", str(ctx.exception))

    def test_doubao_realtime_binary_codec_roundtrip(self):
        raw_payload = json.dumps({"dialog": {"bot_name": "贾维斯"}}, ensure_ascii=False).encode("utf-8")
        frame = encode_realtime_frame(EVENT_START_SESSION, raw_payload, session_id="sess-01", compress=True)
        decoded = decode_realtime_frame(frame)
        self.assertEqual(decoded["event_id"], EVENT_START_SESSION)
        self.assertEqual(decoded["session_id"], "sess-01")
        self.assertEqual(decoded["payload"], {"dialog": {"bot_name": "贾维斯"}})

        pcm = b"\x00\x01" * 160
        audio_frame = encode_realtime_frame(200, pcm, session_id="sess-01", is_audio=True)
        audio_decoded = decode_realtime_frame(audio_frame)
        self.assertEqual(audio_decoded["payload"], pcm)

        rt = DoubaoRealtimeBrain(DoubaoRealtimeConfig(app_id="app1", access_token="tok1"))
        headers = rt.build_auth_headers("conn-1")
        self.assertEqual(headers["X-Api-App-ID"], "app1")
        self.assertEqual(headers["X-Api-Connect-Id"], "conn-1")
        start = rt.build_start_session_payload(HOMEVOICE_TOOLS)
        self.assertEqual(len(start["dialog"]["tools"]), 3)

    def test_gemini_live_tool_isolation(self):
        isolated = build_setup_message(GeminiLiveConfig(allow_home_tools=False), HOMEVOICE_TOOLS)
        self.assertNotIn("tools", isolated["setup"])

        enabled = build_setup_message(GeminiLiveConfig(allow_home_tools=True), HOMEVOICE_TOOLS)
        self.assertEqual(len(enabled["setup"]["tools"][0]["functionDeclarations"]), 3)

        calls = extract_tool_calls({
            "toolCall": {
                "functionCalls": [{"id": "g1", "name": "home_list_devices", "args": {}}]
            }
        })
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "home_list_devices")
        self.assertIn("BidiGenerateContent", GeminiLiveBrain().websocket_url())


if __name__ == "__main__":
    unittest.main()
