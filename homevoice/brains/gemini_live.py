"""Gemini Live BidiGenerateContent adapter skeleton with optional home-tool isolation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

from .base import BrainMode, BrainTurnResult, ToolCall


@dataclass(frozen=True)
class GeminiLiveConfig:
    api_key: str = ""
    model: str = "gemini-2.0-flash-live-001"
    allow_home_tools: bool = False

    @classmethod
    def from_env(cls) -> GeminiLiveConfig:
        raw_allow = os.getenv("GEMINI_ALLOW_HOME_TOOLS", "false").strip().lower()
        return cls(
            api_key=os.getenv("GEMINI_API_KEY", ""),
            model=os.getenv("GEMINI_LIVE_MODEL", "gemini-2.0-flash-live-001"),
            allow_home_tools=raw_allow in {"1", "true", "yes"},
        )


def build_setup_message(config: GeminiLiveConfig, tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Build Gemini Live setup payload. Home tools are omitted unless explicitly enabled."""
    setup: dict[str, Any] = {
        "model": f"models/{config.model}" if not config.model.startswith("models/") else config.model,
        "generationConfig": {
            "responseModalities": ["AUDIO"],
        },
        "systemInstruction": {
            "parts": [{"text": "You are a concise voice assistant. Reply naturally in Chinese."}],
        },
    }
    if config.allow_home_tools and tools:
        declarations = []
        for item in tools:
            fn = item.get("function") or {}
            declarations.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
            })
        setup["tools"] = [{"functionDeclarations": declarations}]
    return {"setup": setup}


def extract_tool_calls(server_msg: dict[str, Any]) -> list[ToolCall]:
    """Convert Gemini Live toolCall.functionCalls messages into unified ToolCall records."""
    tool_call_obj = server_msg.get("toolCall")
    if not isinstance(tool_call_obj, dict):
        return []
    calls: list[ToolCall] = []
    for raw in tool_call_obj.get("functionCalls") or []:
        if not isinstance(raw, dict):
            continue
        calls.append(
            ToolCall(
                call_id=str(raw.get("id") or ""),
                name=str(raw.get("name") or ""),
                arguments=dict(raw.get("args") or {}),
            )
        )
    return calls


class GeminiLiveBrain:
    """Gemini Live adapter skeleton (strict chat-only by default unless allow_home_tools=True)."""

    name = "gemini-live"
    mode = BrainMode.REALTIME_DUPLEX

    def __init__(self, config: GeminiLiveConfig | None = None) -> None:
        self.config = config or GeminiLiveConfig.from_env()
        self.model = self.config.model

    def websocket_url(self) -> str:
        return (
            "wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent"
        )

    def build_setup(self, tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return build_setup_message(self.config, tools)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_runner: Callable[[ToolCall], dict[str, Any]],
    ) -> BrainTurnResult:
        raise RuntimeError(
            "gemini-live 为全双工实时音视频 WebSocket 模式；文本/级联演示请使用 mock、doubao、deepseek 或 qwen。"
        )
