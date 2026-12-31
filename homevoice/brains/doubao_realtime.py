"""Volcengine Doubao Realtime Voice (full-duplex WebSocket binary protocol) codec & adapter."""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import struct
import zlib
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable

from .base import BrainMode, BrainTurnResult, ToolCall

PROTOCOL_VERSION = 0x1
HEADER_SIZE_WORDS = 0x1  # 4 bytes

MSG_FULL_CLIENT_REQUEST = 0x1
MSG_AUDIO_ONLY_REQUEST = 0x2
MSG_FULL_SERVER_RESPONSE = 0x9
MSG_AUDIO_ONLY_RESPONSE = 0xB
MSG_ERROR_RESPONSE = 0xF

FLAG_WITH_EVENT = 0x4
SERIAL_NONE = 0x0
SERIAL_JSON = 0x1
COMPRESS_NONE = 0x0
COMPRESS_GZIP = 0x1

# Commonly used Doubao Realtime session event IDs.
EVENT_START_CONNECTION = 1
EVENT_FINISH_CONNECTION = 2
EVENT_START_SESSION = 100
EVENT_FINISH_SESSION = 102
EVENT_TASK_REQUEST = 200
EVENT_TOOL_RESULT = 201
EVENT_CHAT_TTS_CANCEL = 359


def encode_tool_result_frame(
    call_id: str,
    result: dict[str, Any],
    *,
    session_id: str,
) -> bytes:
    """Encode a structured tool result frame back to the Doubao Realtime session."""
    body = json.dumps({"call_id": call_id, "result": result}, ensure_ascii=False).encode("utf-8")
    return encode_realtime_frame(EVENT_TOOL_RESULT, body, session_id=session_id)


def _extract_realtime_tool_calls(decoded: dict[str, Any]) -> list[ToolCall]:
    payload = decoded.get("payload")
    if not isinstance(payload, dict):
        return []
    raw_calls = payload.get("tool_calls") or []
    calls: list[ToolCall] = []
    for raw in raw_calls:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "")
        if not name:
            continue
        args = raw.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if not isinstance(args, dict):
            args = {}
        calls.append(ToolCall(call_id=str(raw.get("call_id") or raw.get("id") or ""), name=name, arguments=dict(args)))
    return calls


@dataclass(frozen=True)
class DoubaoRealtimeConfig:
    app_id: str = ""
    access_token: str = ""
    resource_id: str = "volc.speech.dialog"
    url: str = "wss://openspeech.bytedance.com/api/v3/realtime/dialogue"
    speaker: str = "zh_female_vv_jupiter_bigtts"

    @classmethod
    def from_env(cls) -> DoubaoRealtimeConfig:
        return cls(
            app_id=os.getenv("VOLC_APP_ID", ""),
            access_token=os.getenv("VOLC_ACCESS_TOKEN", ""),
            resource_id=os.getenv("VOLC_RESOURCE_ID", "volc.speech.dialog"),
            url=os.getenv("VOLC_REALTIME_URL", "wss://openspeech.bytedance.com/api/v3/realtime/dialogue"),
            speaker=os.getenv("VOLC_SPEAKER", "zh_female_vv_jupiter_bigtts"),
        )


def encode_realtime_frame(
    event_id: int,
    payload: bytes,
    *,
    session_id: str | None = None,
    is_audio: bool = False,
    compress: bool = False,
) -> bytes:
    """Encode a Volcengine v3 Realtime binary WebSocket frame."""
    msg_type = MSG_AUDIO_ONLY_REQUEST if is_audio else MSG_FULL_CLIENT_REQUEST
    serialization = SERIAL_NONE if is_audio else SERIAL_JSON
    compression = COMPRESS_GZIP if compress else COMPRESS_NONE
    body = gzip.compress(payload) if compress else payload

    header = bytes([
        (PROTOCOL_VERSION << 4) | HEADER_SIZE_WORDS,
        (msg_type << 4) | FLAG_WITH_EVENT,
        (serialization << 4) | compression,
        0x00,
    ])
    parts = [header, struct.pack(">I", event_id)]
    if session_id is not None:
        sid_bytes = session_id.encode("utf-8")
        parts.append(struct.pack(">I", len(sid_bytes)))
        parts.append(sid_bytes)
    parts.append(struct.pack(">I", len(body)))
    parts.append(body)
    return b"".join(parts)


MAX_DECOMPRESSED_BYTES = 4 * 1024 * 1024


def _decompress_gzip_limited(raw_body: bytes, *, max_bytes: int = MAX_DECOMPRESSED_BYTES) -> bytes:
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = decomp.decompress(raw_body, max_bytes + 1)
    if len(out) > max_bytes or decomp.unconsumed_tail:
        raise ValueError("compressed payload too large")
    tail = decomp.flush()
    if len(out) + len(tail) > max_bytes:
        raise ValueError("compressed payload too large")
    if not decomp.eof or decomp.unused_data:
        raise ValueError("invalid or truncated compressed payload")
    return out + tail


def decode_realtime_frame(data: bytes) -> dict[str, Any]:
    """Decode a Volcengine v3 Realtime binary WebSocket frame."""
    if len(data) < 4:
        raise ValueError("frame too short")
    version = (data[0] >> 4) & 0x0F
    header_words = data[0] & 0x0F
    msg_type = (data[1] >> 4) & 0x0F
    flags = data[1] & 0x0F
    serialization = (data[2] >> 4) & 0x0F
    compression = data[2] & 0x0F

    offset = header_words * 4
    if offset > len(data):
        raise ValueError("invalid header size")

    error_code: int | None = None
    event_id: int | None = None
    session_id: str | None = None

    if msg_type == MSG_ERROR_RESPONSE:
        if offset + 4 > len(data):
            raise ValueError("truncated error code")
        error_code = struct.unpack_from(">I", data, offset)[0]
        offset += 4
    elif flags & FLAG_WITH_EVENT:
        if offset + 4 > len(data):
            raise ValueError("truncated event id")
        event_id = struct.unpack_from(">I", data, offset)[0]
        offset += 4
        if event_id not in (EVENT_START_CONNECTION, EVENT_FINISH_CONNECTION) and offset + 4 <= len(data):
            # Peek session_id length; only consume when followed by payload length.
            sid_len = struct.unpack_from(">I", data, offset)[0]
            if offset + 4 + sid_len + 4 <= len(data):
                sid_raw = data[offset + 4 : offset + 4 + sid_len]
                try:
                    decoded_sid = sid_raw.decode("utf-8")
                    if decoded_sid.isprintable():
                        session_id = decoded_sid
                        offset += 4 + sid_len
                except UnicodeDecodeError:
                    pass

    if offset + 4 > len(data):
        raise ValueError("truncated payload size")
    payload_size = struct.unpack_from(">I", data, offset)[0]
    offset += 4
    if offset + payload_size > len(data):
        raise ValueError("truncated payload body")
    raw_body = data[offset : offset + payload_size]
    body = _decompress_gzip_limited(raw_body) if compression == COMPRESS_GZIP else raw_body

    payload: Any = body
    if serialization == SERIAL_JSON and body:
        payload = json.loads(body.decode("utf-8"))

    return {
        "version": version,
        "msg_type": msg_type,
        "flags": flags,
        "serialization": serialization,
        "compression": compression,
        "event_id": event_id,
        "error_code": error_code,
        "session_id": session_id,
        "payload": payload,
    }


class DoubaoRealtimeBrain:
    """Full-duplex Doubao Realtime Voice adapter skeleton (optional `websockets` dep)."""

    name = "doubao-realtime"
    mode = BrainMode.REALTIME_DUPLEX

    def __init__(self, config: DoubaoRealtimeConfig | None = None) -> None:
        self.config = config or DoubaoRealtimeConfig.from_env()
        self.model = self.config.resource_id

    def build_auth_headers(self, connect_id: str) -> dict[str, str]:
        return {
            "X-Api-App-ID": self.config.app_id,
            "X-Api-Access-Key": self.config.access_token,
            "X-Api-Resource-Id": self.config.resource_id,
            "X-Api-Connect-Id": connect_id,
        }

    def build_start_session_payload(self, tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "asr": {"extra": {"end_smooth_window_ms": 500}},
            "tts": {
                "speaker": self.config.speaker,
                "audio_config": {"channel": 1, "format": "pcm", "sample_rate": 24000},
            },
            "dialog": {
                "bot_name": "贾维斯",
                "system_role": "你是 HomeVoice 家庭语音助手，回答简短自然，涉及家电操作必须走安全工具调用。",
            },
        }
        if tools:
            payload["dialog"]["tools"] = tools
        return payload

    async def stream_session(
        self,
        audio_chunks: AsyncIterator[bytes],
        *,
        session_id: str,
        connect_id: str,
        tools: list[dict[str, Any]] | None = None,
        barge_in_event: asyncio.Event | None = None,
        tool_runner: Callable[[ToolCall], dict[str, Any]] | None = None,
        connector: Callable[..., Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Full-duplex concurrent stream to Doubao Realtime with barge-in and tool callbacks."""
        if connector is None:
            if not self.config.app_id or not self.config.access_token:
                raise RuntimeError(
                    "缺少 VOLC_APP_ID / VOLC_ACCESS_TOKEN，请在 .env 中配置火山引擎实时语音凭证。"
                )
            try:
                import websockets  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "实时双工模式需要安装可选依赖: pip install websockets"
                ) from exc
            headers = self.build_auth_headers(connect_id)

            @asynccontextmanager
            async def _open_ws() -> AsyncIterator[Any]:
                async with websockets.connect(self.config.url, additional_headers=headers) as ws_conn:
                    yield ws_conn

            ctx = _open_ws()
        else:
            ctx = connector(self.config.url, self.build_auth_headers(connect_id))

        out_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        done_sending = asyncio.Event()

        async with ctx as ws:
            await ws.send(encode_realtime_frame(EVENT_START_CONNECTION, b"{}"))
            start_body = json.dumps(self.build_start_session_payload(tools), ensure_ascii=False).encode("utf-8")
            await ws.send(encode_realtime_frame(EVENT_START_SESSION, start_body, session_id=session_id))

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
                        await ws.send(
                            encode_realtime_frame(
                                EVENT_CHAT_TTS_CANCEL,
                                json.dumps({"reason": "barge_in"}).encode("utf-8"),
                                session_id=session_id,
                            )
                        )
                        await out_queue.put(("event", {"type": "barge_in_sent", "session_id": session_id}))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await out_queue.put(("error", exc))

            async def _sender() -> None:
                try:
                    async for chunk in audio_chunks:
                        await ws.send(
                            encode_realtime_frame(EVENT_TASK_REQUEST, chunk, session_id=session_id, is_audio=True)
                        )
                    await ws.send(encode_realtime_frame(EVENT_FINISH_SESSION, b"{}", session_id=session_id))
                    await ws.send(encode_realtime_frame(EVENT_FINISH_CONNECTION, b"{}"))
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
                        if isinstance(raw, bytes):
                            decoded = decode_realtime_frame(raw)
                            await out_queue.put(("event", decoded))
                            if tool_runner is not None:
                                for call in _extract_realtime_tool_calls(decoded):
                                    res = await asyncio.to_thread(tool_runner, call)
                                    await ws.send(encode_tool_result_frame(call.call_id, res, session_id=session_id))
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
            "doubao-realtime 为全双工音频 WebSocket 模式，需调用 stream_session()；"
            "文本/级联对话请改用 HOMEVOICE_BRAIN=doubao（火山方舟 OpenAI 兼容接口）。"
        )
