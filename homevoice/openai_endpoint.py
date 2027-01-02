"""Pure-stdlib OpenAI-compatible Chat Completions endpoint helpers."""

from __future__ import annotations

import json
import time
from typing import Any


def extract_user_text(messages: Any) -> str:
    """Extract the latest user message text from an OpenAI-style messages array."""
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages must be a non-empty list")
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            text = content.strip()
            if text:
                return text
            continue
        if isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    parts.append(block["text"])
            joined = " ".join(parts).strip()
            if joined:
                return joined
    raise ValueError("messages must contain at least one non-empty user message")


def build_models_response(providers: list[str]) -> dict[str, Any]:
    """Return an OpenAI-compatible GET /v1/models payload."""
    created = 0
    model_ids = ["homevoice-jarvis"]
    for provider in providers:
        if isinstance(provider, str):
            cleaned = provider.strip()
            if cleaned:
                model_ids.append(cleaned)
    seen: set[str] = set()
    data: list[dict[str, Any]] = []
    for mid in model_ids:
        if mid in seen:
            continue
        seen.add(mid)
        data.append({
            "id": mid,
            "object": "model",
            "created": created,
            "owned_by": "homevoice",
        })
    return {"object": "list", "data": data}


def build_chat_completion_response(
    *,
    model: str,
    reply: str,
    completion_id: str,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a standard OpenAI chat.completion JSON payload."""
    payload: dict[str, Any] = {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": reply},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
    }
    if meta:
        payload["homevoice"] = dict(meta)
    return payload


def iter_sse_chunks(
    *,
    model: str,
    reply: str,
    completion_id: str,
) -> list[bytes]:
    """Build standard OpenAI SSE chunks for stream=true responses."""
    created = int(time.time())
    first_chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant", "content": reply},
                "finish_reason": None,
            }
        ],
    }
    final_chunk = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }
        ],
    }
    return [
        f"data: {json.dumps(first_chunk, ensure_ascii=False, separators=(',', ':'))}\n\n".encode("utf-8"),
        f"data: {json.dumps(final_chunk, ensure_ascii=False, separators=(',', ':'))}\n\n".encode("utf-8"),
        b"data: [DONE]\n\n",
    ]
