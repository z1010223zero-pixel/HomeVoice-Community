"""Gemini Live BidiGenerateContent full-duplex adapter with strict home-tool isolation."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable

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


def build_audio_input_message(pcm_bytes: bytes, *, mime_type: str = "audio/pcm;rate=16000") -> dict[str, Any]:
    """Build a Gemini Live realtimeInput audio chunk payload."""
    return {
        "realtimeInput": {
            "mediaChunks": [
                {
                    "mimeType": mime_type,
                    "data": base64.b64encode(pcm_bytes).decode("ascii"),
                }
            ]
        }
    }


def build_tool_response_message(call_id: str, name: str, response: dict[str, Any]) -> dict[str, Any]:
    """Build a Gemini Live toolResponse payload."""
    return {
        "toolResponse": {
            "functionResponses": [
                {
                    "id": call_id,
                    "name": name,
                    "response": response,
                }
            ]
        }
    }


def build_interrupt_message() -> dict[str, Any]:
    """Build a client interruption turn message for Gemini Live."""
    return {
        "clientContent": {
            "turns": [],
            "turnComplete": True,
        }
    }


def extract_tool_calls(server_msg: dict[str, Any]) -> list[ToolCall]:
    """Convert Gemini Live toolCall.functionCalls messages into unified ToolCall records."""
    tool_call_obj = server_msg.get("toolCall")
    if not isinstance(tool_call_obj, dict):
        return []
    calls: list[ToolCall] = []
    for raw in tool_call_obj.get("functionCalls") or []:
        if not isinstance(raw, dict):
            continue
        raw_args = raw.get("args")
        safe_args = dict(raw_args) if isinstance(raw_args, dict) else {}
        calls.append(
            ToolCall(
                call_id=str(raw.get("id") or ""),
                name=str(raw.get("name") or ""),
                arguments=safe_args,
            )
        )
    return calls


class GeminiLiveBrain:
    """Gemini Live full-duplex WebSocket adapter (tool-isolated unless allow_home_tools=True)."""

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

    async def stream_session(
        self,
        audio_chunks: AsyncIterator[bytes],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_runner: Callable[[ToolCall], dict[str, Any]] | None = None,
        barge_in_event: asyncio.Event | None = None,
        connector: Callable[..., Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Full-duplex concurrent stream to Gemini Live with barge-in and strict tool isolation."""
        if connector is None:
            if not self.config.api_key:
                raise RuntimeError("缺少 GEMINI_API_KEY，请在 .env 中配置 Gemini Live 凭证。")
            try:
                import websockets  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError("实时双工模式需要安装可选依赖: pip install websockets") from exc
            url = f"{self.websocket_url()}?key={self.config.api_key}"

            @asynccontextmanager
            async def _open_ws() -> AsyncIterator[Any]:
                async with websockets.connect(url) as ws_conn:
                    yield ws_conn

            ctx = _open_ws()
        else:
            ctx = connector(self.websocket_url(), {})

        out_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        done_sending = asyncio.Event()

        async with ctx as ws:
            await ws.send(json.dumps(self.build_setup(tools), ensure_ascii=False))

            async def _barge_in_watcher() -> None:
                if barge_in_event is None:
                    return
                try:
                    while not done_sending.is_set():
                        try:
                            await asyncio.wait_for(barge_in_event.wait(), timeout=0.05)
                        except asyncio.TimeoutError:
                            continue
                        barge_in_event.clear()
                        await ws.send(json.dumps(build_interrupt_message(), ensure_ascii=False))
                        await out_queue.put(("event", {"type": "barge_in_sent"}))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await out_queue.put(("error", exc))

            async def _sender() -> None:
                try:
                    async for chunk in audio_chunks:
                        await ws.send(json.dumps(build_audio_input_message(chunk), ensure_ascii=False))
                    await ws.send(json.dumps(build_interrupt_message(), ensure_ascii=False))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await out_queue.put(("error", exc))
                finally:
                    done_sending.set()

            async def _receiver() -> None:
                try:
                    while True:
                        raw = await ws.recv()
                        if raw is None:
                            break
                        msg = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
                        if not isinstance(msg, dict):
                            continue
                        await out_queue.put(("event", msg))
                        calls = extract_tool_calls(msg)
                        for call in calls:
                            if not self.config.allow_home_tools:
                                await out_queue.put(("event", {"type": "tool_blocked", "call_id": call.call_id, "name": call.name}))
                                continue
                            if tool_runner is not None:
                                res = await asyncio.to_thread(tool_runner, call)
                                await ws.send(
                                    json.dumps(build_tool_response_message(call.call_id, call.name, res), ensure_ascii=False)
                                )
                except asyncio.CancelledError:
                    raise
                except (StopAsyncIteration, EOFError):
                    pass
                except Exception as exc:
                    await out_queue.put(("error", exc))
                finally:
                    await out_queue.put(("eof", None))

            sender_task = asyncio.create_task(_sender())
            receiver_task = asyncio.create_task(_receiver())
            barge_task = asyncio.create_task(_barge_in_watcher())
            try:
                while True:
                    kind, item = await out_queue.get()
                    if kind == "eof":
                        break
                    if kind == "error":
                        raise item
                    yield item
            finally:
                done_sending.set()
                for task in (barge_task, sender_task, receiver_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(barge_task, sender_task, receiver_task, return_exceptions=True)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_runner: Callable[[ToolCall], dict[str, Any]],
    ) -> BrainTurnResult:
        raise RuntimeError(
            "gemini-live 为全双工实时音视频 WebSocket 模式；文本/级联演示请使用 mock、doubao、deepseek 或 qwen。"
        )
