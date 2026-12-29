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
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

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
        name = str(params.get("name", ""))
        arguments = params.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        result = orchestrator.run_tool_call(
            ToolCall(call_id=str(msg_id or "mcp"), name=name, arguments=arguments),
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

    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="HomeVoice Zero-Trust MCP stdio server")
    parser.add_argument("--config", type=Path, default=Path(os.getenv("HOMEVOICE_CONFIG", "examples/jarvis.example.json")))
    parser.add_argument("--executor", default=None, help="mock or homeassistant")
    args = parser.parse_args()

    orchestrator, _ = build_orchestrator_from_env(args.config, brain_override="mock", executor_override=args.executor)
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            if not isinstance(msg, dict):
                response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
            else:
                response = handle_rpc_message(msg, orchestrator)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
