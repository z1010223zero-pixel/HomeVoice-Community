"""Zero-dependency MCP (Model Context Protocol) JSON-RPC 2.0 stdio bridge."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .brains.base import HOMEVOICE_TOOLS, ToolCall
from .gateway_server import build_orchestrator_from_env
from .jarvis import JarvisOrchestrator

MCP_PROTOCOL_VERSION = "2024-11-05"
MAX_RPC_BYTES = 65536
MAX_RPC_DEPTH = 64


def _valid_payload(msg: dict[str, Any]) -> bool:
    stack = [(msg, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, (dict, list)):
            if depth > MAX_RPC_DEPTH:
                return False
            children = item.values() if isinstance(item, dict) else item
            stack.extend((child, depth + 1) for child in children)
    try:
        encoded = json.dumps(msg, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return len(encoded.encode("utf-8")) <= MAX_RPC_BYTES
    except (TypeError, ValueError, RecursionError):
        return False


def mcp_tools_schema() -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for entry in HOMEVOICE_TOOLS:
        fn = entry["function"]
        tools.append({
            "name": fn["name"],
            "description": fn["description"],
            "inputSchema": fn["parameters"],
        })
    return tools


def handle_rpc_message(
    msg: dict[str, Any],
    orchestrator: JarvisOrchestrator,
    *,
    actor: str = "mcp-client",
) -> dict[str, Any] | None:
    """Handle one MCP JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    msg_id = msg.get("id")
    if msg_id is None:
        return None
    if isinstance(msg_id, bool) or not isinstance(msg_id, (str, int)) or not _valid_payload(msg):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }

    method = msg.get("method")
    if msg.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method.strip():
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32600, "message": "Invalid Request"}}

    raw_params = msg.get("params")

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "homevoice-jarvis-gateway",
                    "version": "0.2.0",
                },
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": mcp_tools_schema()},
        }

    if method == "tools/call":
        name = raw_params.get("name") if isinstance(raw_params, dict) else None
        raw_args = raw_params.get("arguments") if isinstance(raw_params, dict) else None
        if (
            not isinstance(raw_params, dict)
            or not isinstance(name, str)
            or not name.strip()
            or (raw_args is not None and not isinstance(raw_args, dict))
        ):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid params"},
            }
        arguments = raw_args if raw_args is not None else {}
        result = orchestrator.run_tool_call(
            ToolCall(call_id=str(msg_id), name=name, arguments=arguments),
            actor=actor,
        )
        is_error = not bool(result.get("ok")) and not bool(result.get("pending_confirm"))
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "content": [
                    {"type": "text", "text": json.dumps(result, ensure_ascii=False)}
                ],
                "isError": is_error,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": "Method not found"},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="HomeVoice Zero-Trust MCP stdio server")
    parser.add_argument("--config", type=Path, default=Path(os.getenv("HOMEVOICE_CONFIG", "examples/jarvis.example.json")))
    parser.add_argument("--executor", default=None, help="mock or homeassistant")
    args = parser.parse_args()

    orchestrator, _ = build_orchestrator_from_env(args.config, brain_override="mock", executor_override=args.executor)
    # Bound reads before decoding and drain an oversized frame through its newline.
    stream = getattr(sys.stdin, "buffer", sys.stdin)
    while line := stream.readline(MAX_RPC_BYTES + 2):
        newline = b"\n" if isinstance(line, bytes) else "\n"
        oversized = len(line.rstrip(newline)) > MAX_RPC_BYTES
        if oversized:
            while line and not line.endswith(newline):
                line = stream.readline(MAX_RPC_BYTES + 2)
        raw = line.strip()
        if not raw and not oversized:
            continue
        try:
            if oversized:
                raise ValueError("oversized frame")
            msg = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (ValueError, RecursionError):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            response = handle_rpc_message(msg, orchestrator)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
