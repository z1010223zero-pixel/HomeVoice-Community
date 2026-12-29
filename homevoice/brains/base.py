"""Common contract and standard tool definitions for all VoiceBrain plugins."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol


class BrainMode(str, Enum):
    MOCK = "mock"
    CASCADE_LLM = "cascade_llm"
    REALTIME_DUPLEX = "realtime_duplex"


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class BrainTurnResult:
    reply: str
    provider: str
    model: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    raw_usage: dict[str, Any] | None = None


HOMEVOICE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "home_list_devices",
            "description": "Read-only: list all approved home devices, rooms, aliases, and current states.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "home_get_state",
            "description": "Read-only: get the current state and attributes of one approved entity_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": "Entity ID such as light.living_room_main or climate.master_ac",
                    }
                },
                "required": ["entity_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "home_control_device",
            "description": (
                "Request a smart-home action through the Zero-Trust gateway. "
                "Protected devices (locks, critical plugs) are hard-blocked; high-risk devices require user confirmation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_id": {"type": "string"},
                    "service": {
                        "type": "string",
                        "enum": ["turn_on", "turn_off", "set_temperature", "send_command"],
                    },
                    "temperature": {
                        "type": "integer",
                        "minimum": 16,
                        "maximum": 30,
                        "description": "Target integer temperature in Celsius for climate entities.",
                    },
                    "brightness_pct": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 100,
                        "description": "Target brightness percentage for lights.",
                    },
                    "kelvin": {
                        "type": "integer",
                        "minimum": 2700,
                        "maximum": 6500,
                        "description": "Target color temperature in Kelvin for lights.",
                    },
                    "command": {
                        "type": "string",
                        "description": "IR remote command name for remote entities.",
                    },
                },
                "required": ["entity_id", "service"],
                "additionalProperties": False,
            },
        },
    },
]


class VoiceBrain(Protocol):
    name: str
    mode: BrainMode

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_runner: Callable[[ToolCall], dict[str, Any]],
    ) -> BrainTurnResult: ...
