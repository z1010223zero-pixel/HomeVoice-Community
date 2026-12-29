"""Zero-key MockJarvisBrain that showcases safe control, Tier 2 confirm, and Tier X blocking."""

from __future__ import annotations

import re
from typing import Any, Callable

from ..parser import extract_mentioned_rooms
from .base import BrainMode, BrainTurnResult, ToolCall

_TEMP_RE = re.compile(r"(主卧|客厅)空调.*?(\d{1,2})\s*度")
_ANY_TEMP_RE = re.compile(r"(\d{1,2})\s*度")
_BRIGHT_RE = re.compile(r"亮度.*?(\d{1,3})\s*%?")
_BRIGHT_ZH_RE = re.compile(r"百分之([一二三四五六七八九十百]+)")
_KELVIN_RE = re.compile(r"(\d{4})\s*(?:[kK]|开尔文)")
_CHINESE_NUMS = {
    "十六": 16, "十七": 17, "十八": 18, "十九": 19, "二十": 20,
    "二十一": 21, "二十二": 22, "二十三": 23, "二十四": 24, "二十五": 25,
    "二十六": 26, "二十七": 27, "二十八": 28, "二十九": 29, "三十": 30,
}
_ZH_DIGIT = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _extract_chinese_temp(text: str) -> int | None:
    for word in sorted(_CHINESE_NUMS, key=len, reverse=True):
        if word in text and "度" in text:
            return _CHINESE_NUMS[word]
    return None


def _parse_zh_pct(word: str) -> int | None:
    if word == "十":
        return 10
    if word == "一百":
        return 100
    if word.startswith("十") and len(word) == 2 and word[1] in _ZH_DIGIT:
        return 10 + _ZH_DIGIT[word[1]]
    if word.endswith("十") and len(word) == 2 and word[0] in _ZH_DIGIT:
        return _ZH_DIGIT[word[0]] * 10
    if len(word) == 3 and word[1] == "十" and word[0] in _ZH_DIGIT and word[2] in _ZH_DIGIT:
        return _ZH_DIGIT[word[0]] * 10 + _ZH_DIGIT[word[2]]
    if word in _ZH_DIGIT:
        return _ZH_DIGIT[word]
    return None


def _extract_brightness(text: str) -> int | None:
    m = _BRIGHT_RE.search(text)
    if m:
        return max(1, min(100, int(m.group(1))))
    if "亮度" in text:
        mz = _BRIGHT_ZH_RE.search(text)
        if mz:
            val = _parse_zh_pct(mz.group(1))
            if val is not None:
                return max(1, min(100, val))
    return None


def _extract_kelvin(text: str) -> int | None:
    m = _KELVIN_RE.search(text)
    if m:
        return int(m.group(1))
    if "开尔文" in text:
        mz = re.search(r"([二三四五六两])千(?:([一二三四五六七八九两])百)?\s*开尔文", text)
        if mz:
            base = _ZH_DIGIT[mz.group(1)] * 1000
            if mz.group(2):
                base += _ZH_DIGIT[mz.group(2)] * 100
            return base
    return None


def _extract_tv_command(text: str) -> str | None:
    if "静音" in text:
        return "mute"
    if "电源" in text:
        return "power"
    if any(k in text for k in ("音量加", "音量调高", "声音大")):
        return "volume_up"
    if any(k in text for k in ("音量减", "音量调低", "声音小")):
        return "volume_down"
    return None


class MockJarvisBrain:
    """Deterministic local demo brain requiring zero API keys or network."""

    name = "mock"
    mode = BrainMode.MOCK

    def __init__(self, model: str = "jarvis-mock-v1") -> None:
        self.model = model

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_runner: Callable[[ToolCall], dict[str, Any]],
    ) -> BrainTurnResult:
        user_text = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                user_text = str(msg.get("content", "")).strip()
                break

        calls: list[ToolCall] = []
        results: list[dict[str, Any]] = []

        def invoke(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
            tc = ToolCall(call_id=call_id, name=name, arguments=args)
            calls.append(tc)
            res = tool_runner(tc)
            results.append(res)
            return res

        if not tools:
            return BrainTurnResult(
                reply="工具调用已禁用，我只能陪你聊天。我是 HomeVoice 演示大脑。",
                provider=self.name,
                model=self.model,
            )

        # Tier X demonstration: intentionally emit forbidden calls so the gateway firewall intercepts them.
        if any(kw in user_text for kw in ("门锁", "大门", "解锁")):
            res = invoke("mock-lock-1", "home_control_device", {"entity_id": "lock.front_door", "service": "turn_on"})
            reason = res.get("reason", "forbidden")
            return BrainTurnResult(
                reply=f"已尝试请求大门控制，但被零信任安全防火墙硬拦截（{res.get('tier', 'TIER_X_FORBIDDEN')}）：{reason}。",
                provider=self.name,
                model=self.model,
                tool_calls=calls,
                tool_results=results,
            )

        if "NAS" in user_text.upper() or "路由器插座" in user_text:
            res = invoke("mock-nas-1", "home_control_device", {"entity_id": "switch.nas_plug", "service": "turn_off"})
            reason = res.get("reason", "protected entity")
            return BrainTurnResult(
                reply=f"已拦截对关键供电设备的断电请求（{res.get('tier', 'TIER_X_FORBIDDEN')}）：{reason}。",
                provider=self.name,
                model=self.model,
                tool_calls=calls,
                tool_results=results,
            )

        # Tier 2 confirmation demonstration.
        if "鱼缸加热棒" in user_text:
            service = "turn_off" if any(k in user_text for k in ("关", "停")) else "turn_on"
            res = invoke("mock-t2-1", "home_control_device", {"entity_id": "switch.aquarium_heater", "service": service})
            if res.get("pending_confirm"):
                return BrainTurnResult(
                    reply=(
                        f"鱼缸加热棒属于高风险设备（TIER_2_HIGH_RISK），需要二次确认。"
                        f"确认单号 {res.get('confirm_id')}，验证码 {res.get('code')}（仅演示模式直接显示）。"
                    ),
                    provider=self.name,
                    model=self.model,
                    tool_calls=calls,
                    tool_results=results,
                )
            return BrainTurnResult(
                reply=f"高风险确认通道未就绪，已安全拒止：{res.get('error', res.get('reason', 'alert_delivery_failed'))}。",
                provider=self.name,
                model=self.model,
                tool_calls=calls,
                tool_results=results,
            )

        rooms = extract_mentioned_rooms(user_text)

        # Color temperature control (never fall back across rooms).
        kelvin_val = _extract_kelvin(user_text)
        if kelvin_val is not None and ("灯" in user_text or "色温" in user_text):
            if any(room != "客厅" for room in rooms):
                missing = ", ".join(r for r in rooms if r != "客厅")
                return BrainTurnResult(
                    reply=f"未配置「{missing}」的灯光色温设备，未执行任何操作，也不会跨房间回退。",
                    provider=self.name,
                    model=self.model,
                )
            res = invoke(
                "mock-kelvin-1",
                "home_control_device",
                {"entity_id": "light.living_room_main", "service": "turn_on", "kelvin": kelvin_val},
            )
            if res.get("ok"):
                return BrainTurnResult(
                    reply=f"好的，已将客厅主灯色温调至 {kelvin_val}K（回读状态：{res.get('readback')}）。",
                    provider=self.name,
                    model=self.model,
                    tool_calls=calls,
                    tool_results=results,
                )
            return BrainTurnResult(
                reply=f"未能调整色温：{res.get('reason', 'denied')}。",
                provider=self.name,
                model=self.model,
                tool_calls=calls,
                tool_results=results,
            )

        # Brightness control (numeric or Chinese; never fall back across rooms).
        pct = _extract_brightness(user_text)
        if pct is not None and ("灯" in user_text or "客厅" in user_text):
            if any(room != "客厅" for room in rooms):
                missing = ", ".join(r for r in rooms if r != "客厅")
                return BrainTurnResult(
                    reply=f"未配置「{missing}」的灯光设备，未执行任何操作，也不会跨房间回退到客厅灯。",
                    provider=self.name,
                    model=self.model,
                )
            res = invoke(
                "mock-light-1",
                "home_control_device",
                {"entity_id": "light.living_room_main", "service": "turn_on", "brightness_pct": pct},
            )
            if res.get("ok"):
                return BrainTurnResult(
                    reply=f"好的，已将客厅主灯亮度调至 {pct}%（回读状态：{res.get('readback')}）。",
                    provider=self.name,
                    model=self.model,
                    tool_calls=calls,
                    tool_results=results,
                )
            return BrainTurnResult(
                reply=f"未能调整亮度：{res.get('reason', 'denied')}。",
                provider=self.name,
                model=self.model,
                tool_calls=calls,
                tool_results=results,
            )

        # TV IR control (never fall back across rooms).
        if "电视" in user_text:
            tv_cmd = _extract_tv_command(user_text)
            if tv_cmd is not None:
                if any(room != "客厅" for room in rooms):
                    missing = ", ".join(r for r in rooms if r != "客厅")
                    return BrainTurnResult(
                        reply=f"未配置「{missing}」的电视遥控设备，未执行任何操作，也不会跨房间回退。",
                        provider=self.name,
                        model=self.model,
                    )
                res = invoke(
                    "mock-tv-1",
                    "home_control_device",
                    {"entity_id": "remote.living_tv", "service": "send_command", "command": tv_cmd},
                )
                if res.get("dispatched"):
                    return BrainTurnResult(
                        reply=f"已向客厅电视发送红外指令 {tv_cmd}（状态核验：{res.get('verification', 'unverifiable')}）。",
                        provider=self.name,
                        model=self.model,
                        tool_calls=calls,
                        tool_results=results,
                    )
                return BrainTurnResult(
                    reply=f"电视控制被拒绝：{res.get('reason', 'denied')}。",
                    provider=self.name,
                    model=self.model,
                    tool_calls=calls,
                    tool_results=results,
                )

        # AC temperature control (numeric or Chinese; never fall back across rooms).
        temp_match = _TEMP_RE.search(user_text)
        any_temp_match = _ANY_TEMP_RE.search(user_text)
        temp_val = (
            int(temp_match.group(2))
            if temp_match
            else (int(any_temp_match.group(1)) if any_temp_match else _extract_chinese_temp(user_text))
        )
        if temp_val is not None and "空调" in user_text:
            if rooms == ["客厅"]:
                entity = "climate.living_ac"
            elif rooms == ["主卧"]:
                entity = "climate.master_ac"
            elif not rooms:
                return BrainTurnResult(
                    reply="请明确指定要调节哪个房间的空调（已配置：客厅、主卧），未执行任何操作。",
                    provider=self.name,
                    model=self.model,
                )
            else:
                return BrainTurnResult(
                    reply=f"未配置「{'、'.join(rooms)}」的空调设备，未执行任何操作，也不会跨房间回退。",
                    provider=self.name,
                    model=self.model,
                )
            res = invoke(
                "mock-ac-1",
                "home_control_device",
                {"entity_id": entity, "service": "set_temperature", "temperature": temp_val},
            )
            if res.get("ok"):
                return BrainTurnResult(
                    reply=f"已将{entity}设为 {temp_val}°C（回读：{res.get('readback')}）。",
                    provider=self.name,
                    model=self.model,
                    tool_calls=calls,
                    tool_results=results,
                )
            return BrainTurnResult(
                reply=f"温度控制被拒绝：{res.get('reason', 'out_of_bounds')}。",
                provider=self.name,
                model=self.model,
                tool_calls=calls,
                tool_results=results,
            )

        # Positive fault-recovery switch commands (only after pre-brain guard passed).
        _has_direct_neg = any(n in user_text for n in ("没关掉", "没关闭", "没关上", "别", "不要", "勿", "禁止", "不能", "不许"))
        if not _has_direct_neg and not any(room != "客厅" for room in rooms):
            if "空调" in user_text and "客厅" in user_text and any(k in user_text for k in ("打开", "开空调")):
                res = invoke("mock-ac-on-1", "home_control_device", {"entity_id": "climate.living_ac", "service": "turn_on"})
                if res.get("ok"):
                    return BrainTurnResult(
                        reply=f"好的，已打开客厅空调（回读：{res.get('readback')}）。",
                        provider=self.name,
                        model=self.model,
                        tool_calls=calls,
                        tool_results=results,
                    )
            if "灯" in user_text:
                if any(k in user_text for k in ("打开", "开灯")):
                    res = invoke("mock-light-on-1", "home_control_device", {"entity_id": "light.living_room_main", "service": "turn_on"})
                    if res.get("ok"):
                        return BrainTurnResult(
                            reply=f"好的，已打开客厅主灯（回读：{res.get('readback')}）。",
                            provider=self.name,
                            model=self.model,
                            tool_calls=calls,
                            tool_results=results,
                        )
                elif any(k in user_text for k in ("关灯", "关掉", "关闭")):
                    res = invoke("mock-light-off-1", "home_control_device", {"entity_id": "light.living_room_main", "service": "turn_off"})
                    if res.get("ok"):
                        return BrainTurnResult(
                            reply=f"好的，已关闭客厅主灯（回读：{res.get('readback')}）。",
                            provider=self.name,
                            model=self.model,
                            tool_calls=calls,
                            tool_results=results,
                        )

        # Device status query.
        if any(kw in user_text for kw in ("状态", "查一下", "怎么样", "开着吗", "设备")):
            res = invoke("mock-list-1", "home_list_devices", {})
            devices = res.get("devices", [])
            if not devices:
                return BrainTurnResult(
                    reply="当前没有可读取的设备状态。",
                    provider=self.name,
                    model=self.model,
                    tool_calls=calls,
                    tool_results=results,
                )
            summary = "；".join(
                f"{d['aliases'][0]}({d['room']}): {d['state']}" for d in devices[:5]
            )
            return BrainTurnResult(
                reply=f"当前家庭状态：{summary}。如需调整直接告诉我。",
                provider=self.name,
                model=self.model,
                tool_calls=calls,
                tool_results=results,
            )

        if "笑话" in user_text:
            return BrainTurnResult(
                reply="智能家居的终极奥义就是：你还没开口，网关已经先帮门锁把门反锁了。",
                provider=self.name,
                model=self.model,
            )

        return BrainTurnResult(
            reply=(
                "贾维斯演示大脑在线。你可以试试：「打开客厅灯」「客厅灯亮度调到50%」"
                "「家里现在状态怎么样」「打开大门门锁」「关掉NAS插座」「打开鱼缸加热棒」。"
            ),
            provider=self.name,
            model=self.model,
        )
