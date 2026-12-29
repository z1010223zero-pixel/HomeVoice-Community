"""Factory and catalog for HomeVoice VoiceBrain plugins."""

from __future__ import annotations

from typing import Any

from .base import VoiceBrain
from .doubao_realtime import DoubaoRealtimeBrain
from .gemini_live import GeminiLiveBrain
from .mock_brain import MockJarvisBrain
from .openai_compat import PROVIDER_PRESETS, OpenAICompatibleBrain


def list_supported_brains() -> list[dict[str, str]]:
    items = [
        {"provider": "mock", "mode": "mock", "description": "Zero-key offline demo brain (safe showcase)"},
    ]
    for preset in PROVIDER_PRESETS.values():
        items.append({
            "provider": preset.name,
            "mode": "cascade_llm",
            "description": f"OpenAI-compatible ({preset.default_model})",
        })
    items.append({
        "provider": "doubao-realtime",
        "mode": "realtime_duplex",
        "description": "Volcengine Doubao full-duplex WebSocket voice protocol skeleton",
    })
    items.append({
        "provider": "gemini-live",
        "mode": "realtime_duplex",
        "description": "Gemini Live BidiGenerateContent skeleton (tool-isolated by default)",
    })
    return items


def create_brain(provider: str, **kwargs: Any) -> VoiceBrain:
    key = provider.strip().lower()
    if key == "mock":
        return MockJarvisBrain(**kwargs)
    if key in PROVIDER_PRESETS:
        return OpenAICompatibleBrain(key, **kwargs)
    if key == "doubao-realtime":
        return DoubaoRealtimeBrain(**kwargs)
    if key == "gemini-live":
        return GeminiLiveBrain(**kwargs)
    raise ValueError(f"unknown brain provider: {provider}")
