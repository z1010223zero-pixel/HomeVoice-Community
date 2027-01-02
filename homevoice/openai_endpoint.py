"""Pure-stdlib OpenAI-compatible Chat Completions endpoint helpers."""

from __future__ import annotations

import json
import time
from typing import Any


def _valid_tool_call(call: Any) -> bool:
    if not isinstance(call, dict) or call.get("type") != "function":
        return False
    fn = call.get("function")
    if not isinstance(fn, dict) or not isinstance(fn.get("arguments"), str):
        return False
    if not all(isinstance(s, str) and s.strip() for s in (call.get("id"), fn.get("name"))):
        return False
    try:
        return isinstance(json.loads(fn["arguments"]), dict)
    except (ValueError, RecursionError):
        return False


def extract_user_text(messages: Any) -> str:
    """Extract the latest user message text from an OpenAI-style messages array."""
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages must be a non-empty list")
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("system", "developer", "user", "assistant", "tool"):
            raise ValueError("invalid message role")
        if "function_call" in msg:
            raise ValueError("legacy function calls are unsupported")
        calls = msg.get("tool_calls")
        if calls is not None and (
            msg["role"] != "assistant" or not isinstance(calls, list) or not calls
            or not all(_valid_tool_call(call) for call in calls)
        ):
            raise ValueError("invalid tool calls")
        if msg["role"] == "tool":
            call_id = msg.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise ValueError("invalid tool response")
        if calls is None and not isinstance(msg.get("content"), (str, list)):
            raise ValueError("invalid message content")
    # Never fall back to an earlier device command on a malformed follow-up.
    if messages[-1]["role"] != "user":
        raise ValueError("last message must be from the user")
    content = messages[-1].get("content")
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict) or not isinstance(block.get("type"), str):
                raise ValueError("invalid content block")
            if block["type"] == "text":
                if not isinstance(block.get("text"), str):
                    raise ValueError("invalid text block")
                parts.append(block["text"])
        content = " ".join(parts)
    if not isinstance(content, str) or not content.strip():
        raise ValueError("non-empty user text required")
    return content.strip()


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
