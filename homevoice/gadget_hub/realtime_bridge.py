"""Pure-stdlib full-duplex bridge between synchronous GadgetHub WS sessions and Realtime brains."""

from __future__ import annotations

import asyncio
import base64
import inspect
import re
import secrets
import sys
import threading
from array import array
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable

from ..brains.base import HOMEVOICE_TOOLS, BrainMode, ToolCall
from ..brains.doubao_realtime import (
    EVENT_CHAT_TTS_CANCEL,
    MSG_AUDIO_ONLY_RESPONSE,
    MSG_ERROR_RESPONSE,
)
from ..security import Tier
from .protocol import build_avatar_state, build_error, build_tts_stop

if TYPE_CHECKING:
    from ..jarvis import JarvisOrchestrator
    from .hub import ConnectedGadget

_VALID_AVATAR_STATES = frozenset({"idle", "listening", "thinking", "speaking", "alert"})
_RATE_RE = re.compile(r"rate=(\d+)", re.IGNORECASE)
_DOUBAO_TURN_END_EVENTS = frozenset({351})
_DOUBAO_DEFAULT_TTS_RATE = 24000


def resample_pcm16_mono(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Linearly resample signed 16-bit little-endian mono PCM using only stdlib."""
    if src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm
    usable_len = len(pcm) - (len(pcm) % 2)
    if usable_len < 2:
        return b""
    samples = array("h")
    samples.frombytes(pcm[:usable_len])
    if sys.byteorder != "little":
        samples.byteswap()
    in_count = len(samples)
    if in_count == 1:
        out_count = max(1, round(dst_rate / src_rate))
        out = array("h", [samples[0]] * out_count)
    else:
        out_count = max(1, round(in_count * dst_rate / src_rate))
        ratio = src_rate / dst_rate
        out = array("h")
        last_idx = in_count - 1
        for i in range(out_count):
            pos = i * ratio
            idx = int(pos)
            if idx >= last_idx:
                val = samples[last_idx]
            else:
                frac = pos - idx
                val = int(round(samples[idx] * (1.0 - frac) + samples[idx + 1] * frac))
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            out.append(val)
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def pcm_frame_bytes(gadget: ConnectedGadget) -> int:
    """Return exact even PCM16 frame payload size in bytes for pcm_s16le, or 0 for non-PCM codecs."""
    audio = gadget.hello.audio
    if audio.codec != "pcm_s16le":
        return 0
    raw = audio.sample_rate * audio.channels * 2 * audio.frame_ms // 1000
    return max(2, raw - (raw % 2))


def _parse_pcm_rate(mime_type: str) -> int | None:
    match = _RATE_RE.search(mime_type)
    if not match:
        return None
    try:
        rate = int(match.group(1))
    except ValueError:
        return None
    return rate if rate > 0 else None


def extract_realtime_event(event: dict[str, Any]) -> dict[str, Any]:
    """Normalize Doubao Realtime and Gemini Live event dicts into a common structure."""
    normalized: dict[str, Any] = {
        "audio": None,
        "audio_rate": None,
        "next_state": None,
        "flush_tail": False,
        "interrupted": False,
        "error": None,
        "tool_blocked": None,
    }
    if not isinstance(event, dict):
        return normalized

    # Gemini Live tool isolation event emitted by GeminiLiveBrain.
    if event.get("type") == "tool_blocked":
        normalized["tool_blocked"] = str(event.get("name", ""))
        return normalized

    # Doubao Realtime binary-decoded event shape.
    msg_type = event.get("msg_type")
    if msg_type == MSG_ERROR_RESPONSE:
        code = event.get("error_code")
        safe_code = int(code) if type(code) is int else "unknown"
        normalized["error"] = f"doubao_error:{safe_code}"
        return normalized
    if msg_type == MSG_AUDIO_ONLY_RESPONSE:
        payload = event.get("payload")
        if isinstance(payload, (bytes, bytearray)) and payload:
            normalized["audio"] = bytes(payload)
        return normalized

    payload = event.get("payload")
    event_id = event.get("event_id")
    if event_id == EVENT_CHAT_TTS_CANCEL:
        normalized["interrupted"] = True
        normalized["next_state"] = "listening"
        return normalized

    if isinstance(payload, dict):
        if payload.get("turn_complete") is True or payload.get("tts_finished") is True or event_id in _DOUBAO_TURN_END_EVENTS:
            normalized["flush_tail"] = True
            normalized["next_state"] = "listening"
        state = payload.get("state")
        if isinstance(state, str) and state in _VALID_AVATAR_STATES:
            normalized["next_state"] = state
    elif event_id in _DOUBAO_TURN_END_EVENTS:
        normalized["flush_tail"] = True
        normalized["next_state"] = "listening"

    # Gemini Live serverContent event shape.
    server_content = event.get("serverContent")
    if isinstance(server_content, dict):
        if server_content.get("interrupted") is True:
            normalized["interrupted"] = True
            normalized["next_state"] = "listening"
        model_turn = server_content.get("modelTurn")
        if isinstance(model_turn, dict):
            parts = model_turn.get("parts") or []
            chunks: list[bytes] = []
            rate: int | None = None
            for part in parts:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData")
                if not isinstance(inline, dict):
                    continue
                mime = str(inline.get("mimeType") or "")
                if not mime.lower().startswith("audio/pcm"):
                    continue
                data_b64 = inline.get("data")
                if not isinstance(data_b64, str) or not data_b64:
                    continue
                try:
                    raw_pcm = base64.b64decode(data_b64, validate=True)
                except ValueError:
                    continue
                if raw_pcm:
                    chunks.append(raw_pcm)
                    parsed_rate = _parse_pcm_rate(mime)
                    if parsed_rate is not None and rate is None:
                        rate = parsed_rate
            if chunks:
                normalized["audio"] = b"".join(chunks)
                normalized["audio_rate"] = rate
        if server_content.get("turnComplete") is True:
            normalized["flush_tail"] = True
            normalized["next_state"] = "listening"

    return normalized


@dataclass
class _BridgeSession:
    gadget: ConnectedGadget
    queue: asyncio.Queue[bytes | None]
    barge_in_event: asyncio.Event
    pending_uplink: deque[bytes]
    drain_scheduled: bool = False
    task: asyncio.Task[None] | None = None
    upstream_session_id: str | None = None
    # The following fields are mutated strictly on the bridge asyncio event-loop thread.
    pcm_tail: bytearray = field(default_factory=bytearray)
    speaking: bool = False
    suppressed_after_barge_in: bool = False
    closed: bool = False


class GadgetRealtimeBridge:
    """Bridges synchronous GadgetHub connections to an async REALTIME_DUPLEX voice brain."""

    def __init__(
        self,
        orchestrator: JarvisOrchestrator,
        *,
        connector: Callable[..., Any] | None = None,
        max_queue_frames: int = 128,
        active_gadget_check: Callable[[ConnectedGadget], bool] | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self._connector = connector
        self._max_queue_frames = max(1, int(max_queue_frames))
        self._active_gadget_check = active_gadget_check
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._sessions: dict[str, _BridgeSession] = {}
        self._halted_gadgets: dict[str, ConnectedGadget] = {}
        self._closed = False
        self._accepts_session_ids = self._detect_session_id_support()
        self._default_output_rate = self._detect_default_output_rate()

    def set_active_gadget_check(self, check: Callable[[ConnectedGadget], bool] | None) -> None:
        """Bind a hub ownership predicate so stale gadgets cannot evict newer sessions."""
        with self._lock:
            self._active_gadget_check = check

    def _detect_session_id_support(self) -> bool:
        stream_fn = getattr(self.orchestrator.brain, "stream_session", None)
        if not callable(stream_fn):
            return False
        try:
            params = inspect.signature(stream_fn).parameters
        except (TypeError, ValueError):
            return False
        return "session_id" in params and "connect_id" in params

    def _detect_default_output_rate(self) -> int | None:
        payload_fn = getattr(self.orchestrator.brain, "build_start_session_payload", None)
        if callable(payload_fn):
            try:
                payload = payload_fn()
                rate = payload.get("tts", {}).get("audio_config", {}).get("sample_rate")
                if type(rate) is int and rate > 0:
                    return rate
            except Exception:
                pass
        if self._accepts_session_ids:
            return _DOUBAO_DEFAULT_TTS_RATE
        return None

    def is_supported(self) -> bool:
        return (
            getattr(self.orchestrator.brain, "mode", None) == BrainMode.REALTIME_DUPLEX
            and callable(getattr(self.orchestrator.brain, "stream_session", None))
        )

    def _is_gadget_active(self, gadget: ConnectedGadget) -> bool:
        if gadget.conn.closed:
            return False
        with self._lock:
            check = self._active_gadget_check
        if check is not None:
            return bool(check(gadget))
        return True

    def _ensure_loop(self) -> asyncio.AbstractEventLoop | None:
        with self._lock:
            if self._closed:
                return None
            if self._loop is not None and not self._loop.is_closed():
                return self._loop
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def _runner() -> None:
                asyncio.set_event_loop(loop)
                ready.set()
                loop.run_forever()

            thread = threading.Thread(target=_runner, name="gadget-realtime-bridge", daemon=True)
            thread.start()
            ready.wait(timeout=2.0)
            self._loop = loop
            self._thread = thread
            return loop

    def _enqueue_on_loop(self, session: _BridgeSession, item: bytes | None) -> None:
        if session.closed and item is not None:
            return
        if item is None:
            while session.queue.full():
                try:
                    session.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            session.queue.put_nowait(None)
            return
        if session.queue.full():
            try:
                session.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        session.queue.put_nowait(item)

    def _drain_pending_on_loop(self, session: _BridgeSession) -> None:
        while True:
            with self._lock:
                if not session.pending_uplink:
                    session.drain_scheduled = False
                    return
                chunk = session.pending_uplink.popleft()
            self._enqueue_on_loop(session, chunk)

    def _start_session_on_loop(self, session: _BridgeSession) -> None:
        if session.closed:
            return
        session.task = asyncio.create_task(self._run_session(session))

    def _reset_session_on_loop(self, session: _BridgeSession) -> None:
        session.pcm_tail.clear()
        session.speaking = False
        session.suppressed_after_barge_in = False

    def _barge_in_on_loop(self, session: _BridgeSession) -> None:
        if session.closed:
            return
        session.pcm_tail.clear()
        session.speaking = False
        session.suppressed_after_barge_in = True
        session.barge_in_event.set()

    def _get_or_create_session(self, gadget: ConnectedGadget) -> _BridgeSession | None:
        if not self.is_supported() or not self._is_gadget_active(gadget):
            return None
        loop = self._ensure_loop()
        if loop is None:
            return None
        device_id = gadget.hello.device_id
        stale: _BridgeSession | None = None
        with self._lock:
            if self._closed or gadget.conn.closed:
                return None
            if self._halted_gadgets.get(device_id) is gadget:
                return None
            existing = self._sessions.get(device_id)
            if existing is not None and existing.gadget is gadget and not existing.closed:
                return existing
            if existing is not None:
                if existing.gadget.conn.closed:
                    existing.closed = True
                    stale = existing
                else:
                    # A live different gadget currently owns this device_id; refuse eviction.
                    return None
            normalized_sid = gadget.active_session_id.strip() if isinstance(gadget.active_session_id, str) else ""
            session = _BridgeSession(
                gadget=gadget,
                queue=asyncio.Queue(maxsize=self._max_queue_frames),
                barge_in_event=asyncio.Event(),
                pending_uplink=deque(maxlen=self._max_queue_frames),
                upstream_session_id=normalized_sid or None,
            )
            self._sessions[device_id] = session

        if stale is not None:
            self._cancel_session_safely(loop, stale)
        try:
            loop.call_soon_threadsafe(self._start_session_on_loop, session)
        except RuntimeError:
            with self._lock:
                if self._sessions.get(device_id) is session:
                    del self._sessions[device_id]
            return None
        return session

    def _cancel_session_safely(self, loop: asyncio.AbstractEventLoop, session: _BridgeSession) -> None:
        def _do_cancel() -> None:
            self._enqueue_on_loop(session, None)
            if session.task is not None and not session.task.done():
                session.task.cancel()

        try:
            loop.call_soon_threadsafe(_do_cancel)
        except RuntimeError:
            pass

    def on_wake(self, gadget: ConnectedGadget) -> None:
        if not self._is_gadget_active(gadget):
            return
        new_sid = gadget.active_session_id.strip() if isinstance(gadget.active_session_id, str) else ""
        device_id = gadget.hello.device_id
        stale: _BridgeSession | None = None
        with self._lock:
            if self._halted_gadgets.get(device_id) is gadget:
                del self._halted_gadgets[device_id]
        if self._accepts_session_ids and new_sid:
            with self._lock:
                existing = self._sessions.get(device_id)
                loop = self._loop
                if (
                    existing is not None
                    and existing.gadget is gadget
                    and not existing.closed
                    and existing.upstream_session_id
                    and existing.upstream_session_id != new_sid
                ):
                    existing.closed = True
                    existing.pending_uplink.clear()
                    del self._sessions[device_id]
                    stale = existing
            if stale is not None and loop is not None and not loop.is_closed():
                self._cancel_session_safely(loop, stale)
        session = self._get_or_create_session(gadget)
        if session is None:
            return
        with self._lock:
            loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._reset_session_on_loop, session)
            except RuntimeError:
                pass

    def on_audio(self, gadget: ConnectedGadget, audio_bytes: bytes) -> None:
        if not audio_bytes:
            return
        session = self._get_or_create_session(gadget)
        if session is None:
            return
        schedule_drain = False
        with self._lock:
            if self._closed or session.closed:
                return
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            session.pending_uplink.append(bytes(audio_bytes))
            if not session.drain_scheduled:
                session.drain_scheduled = True
                schedule_drain = True
        if schedule_drain:
            try:
                loop.call_soon_threadsafe(self._drain_pending_on_loop, session)
            except RuntimeError:
                with self._lock:
                    session.drain_scheduled = False

    def on_barge_in(self, gadget: ConnectedGadget) -> None:
        if not self._is_gadget_active(gadget):
            return
        device_id = gadget.hello.device_id
        with self._lock:
            session = self._sessions.get(device_id)
            loop = self._loop
        if session is None or session.gadget is not gadget or session.closed:
            return
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._barge_in_on_loop, session)
            except RuntimeError:
                pass

    def on_disconnect(self, gadget: ConnectedGadget) -> None:
        device_id = gadget.hello.device_id
        with self._lock:
            if self._halted_gadgets.get(device_id) is gadget:
                del self._halted_gadgets[device_id]
            current = self._sessions.get(device_id)
            if current is None or current.gadget is not gadget:
                return
            current.closed = True
            current.pending_uplink.clear()
            del self._sessions[device_id]
            loop = self._loop
        if loop is not None and not loop.is_closed():
            self._cancel_session_safely(loop, current)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._halted_gadgets.clear()
            for session in sessions:
                session.closed = True
                session.pending_uplink.clear()
            loop = self._loop
            thread = self._thread
            self._loop = None
            self._thread = None

        if loop is None or loop.is_closed():
            return

        async def _shutdown_sessions() -> None:
            for session in sessions:
                self._enqueue_on_loop(session, None)
            current = asyncio.current_task()
            pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        try:
            future = asyncio.run_coroutine_threadsafe(_shutdown_sessions(), loop)
            future.result(timeout=2.0)
        except Exception:
            pass
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if (thread is None or not thread.is_alive()) and not loop.is_closed():
            loop.close()

    def _safe_send_json(self, gadget: ConnectedGadget, payload: dict[str, Any]) -> bool:
        if gadget.conn.closed:
            return False
        try:
            gadget.send_json(payload)
            return True
        except OSError:
            return False

    def _safe_send_audio(self, gadget: ConnectedGadget, payload: bytes) -> bool:
        if gadget.conn.closed:
            return False
        try:
            gadget.send_audio(payload)
            return True
        except OSError:
            return False

    def _flush_pcm_tail(self, session: _BridgeSession, frame_size: int) -> None:
        if frame_size > 0 and session.pcm_tail:
            padded = bytes(session.pcm_tail) + b"\x00" * (frame_size - len(session.pcm_tail))
            session.pcm_tail.clear()
            self._safe_send_audio(session.gadget, padded)
        else:
            session.pcm_tail.clear()
        session.speaking = False

    def _handle_normalized_event(self, session: _BridgeSession, norm: dict[str, Any], frame_size: int) -> None:
        gadget = session.gadget
        device_id = gadget.hello.device_id
        if norm["tool_blocked"] is not None:
            self.orchestrator.audit.append(
                actor=f"gadget:{device_id}",
                action="gadget.realtime_tool",
                tier=Tier.TIER_X_FORBIDDEN,
                outcome="denied",
                reason="gemini_home_tools_isolated",
                params={"tool": norm["tool_blocked"]},
            )
            return

        if norm["error"] is not None:
            safe_reason = str(norm["error"])
            self.orchestrator.audit.append(
                actor=f"gadget:{device_id}",
                action="gadget.realtime_error",
                tier=Tier.TIER_0_READ,
                outcome="error",
                reason=safe_reason,
                params={},
            )
            self._safe_send_json(gadget, build_error("realtime_error", safe_reason))
            self._safe_send_json(gadget, build_avatar_state("idle"))
            session.pcm_tail.clear()
            session.speaking = False
            return

        if norm["interrupted"]:
            session.pcm_tail.clear()
            session.speaking = False
            session.suppressed_after_barge_in = False
            self._safe_send_json(
                gadget,
                build_tts_stop(
                    session_id=gadget.active_session_id,
                    turn_id=gadget.active_turn_id,
                    reason="upstream_interrupted",
                ),
            )
            self._safe_send_json(gadget, build_avatar_state("listening"))
            return

        if norm["flush_tail"] and session.suppressed_after_barge_in:
            session.pcm_tail.clear()
            session.speaking = False
            session.suppressed_after_barge_in = False
            next_state = norm["next_state"]
            if isinstance(next_state, str) and next_state in _VALID_AVATAR_STATES:
                self._safe_send_json(gadget, build_avatar_state(next_state))
            return

        audio = norm["audio"]
        if isinstance(audio, bytes) and audio and not session.suppressed_after_barge_in:
            src_rate = norm["audio_rate"] if isinstance(norm["audio_rate"], int) else self._default_output_rate
            dst_rate = gadget.hello.audio.sample_rate
            if (
                gadget.hello.audio.codec == "pcm_s16le"
                and gadget.hello.audio.channels == 1
                and isinstance(src_rate, int)
                and src_rate != dst_rate
            ):
                audio = resample_pcm16_mono(audio, src_rate, dst_rate)
            if audio:
                # Emit speaking BEFORE the first audio frame so clients unmute after barge-in.
                if not session.speaking:
                    session.speaking = True
                    self._safe_send_json(gadget, build_avatar_state("speaking"))
                if frame_size > 0:
                    session.pcm_tail.extend(audio)
                    while len(session.pcm_tail) >= frame_size:
                        chunk = bytes(session.pcm_tail[:frame_size])
                        del session.pcm_tail[:frame_size]
                        if not self._safe_send_audio(gadget, chunk):
                            break
                else:
                    self._safe_send_audio(gadget, audio)

        if norm["flush_tail"]:
            self._flush_pcm_tail(session, frame_size)

        next_state = norm["next_state"]
        if isinstance(next_state, str) and next_state in _VALID_AVATAR_STATES:
            if session.suppressed_after_barge_in and next_state == "speaking":
                return
            session.speaking = next_state == "speaking"
            self._safe_send_json(gadget, build_avatar_state(next_state))

    async def _run_session(self, session: _BridgeSession) -> None:
        gadget = session.gadget
        device_id = gadget.hello.device_id
        frame_size = pcm_frame_bytes(gadget)

        async def _audio_iter() -> AsyncIterator[bytes]:
            while True:
                chunk = await session.queue.get()
                if chunk is None:
                    break
                yield chunk

        def _tool_runner(call: ToolCall) -> dict[str, Any]:
            return self.orchestrator.run_tool_call(call, actor=f"gadget:{device_id}")

        allowed_tools = HOMEVOICE_TOOLS if self.orchestrator.config.brain.allow_tools else []
        kwargs: dict[str, Any] = {
            "tools": allowed_tools,
            "barge_in_event": session.barge_in_event,
            "tool_runner": _tool_runner,
        }
        if self._accepts_session_ids:
            with self._lock:
                raw_sid = session.upstream_session_id or (
                    gadget.active_session_id.strip() if isinstance(gadget.active_session_id, str) else ""
                )
                sid = raw_sid or f"gs-{secrets.token_hex(6)}"
                session.upstream_session_id = sid
            kwargs["session_id"] = sid
            kwargs["connect_id"] = f"gc-{secrets.token_hex(6)}"
        if self._connector is not None:
            kwargs["connector"] = self._connector

        try:
            async for event in self.orchestrator.brain.stream_session(_audio_iter(), **kwargs):
                if session.closed or gadget.conn.closed:
                    break
                if isinstance(event, dict) and event.get("type") == "barge_in_sent":
                    session.pcm_tail.clear()
                    session.speaking = False
                    session.suppressed_after_barge_in = False
                    continue
                norm = extract_realtime_event(event)
                if norm["error"] is not None:
                    session.closed = True
                    with self._lock:
                        if not gadget.conn.closed:
                            self._halted_gadgets[device_id] = gadget
                    self._handle_normalized_event(session, norm, frame_size)
                    break
                self._handle_normalized_event(session, norm, frame_size)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never leak raw exception text (may contain ?key=... URLs or tokens).
            safe_reason = type(exc).__name__
            with self._lock:
                if not gadget.conn.closed:
                    self._halted_gadgets[device_id] = gadget
            self.orchestrator.audit.append(
                actor=f"gadget:{device_id}",
                action="gadget.realtime_error",
                tier=Tier.TIER_0_READ,
                outcome="error",
                reason=safe_reason,
                params={},
            )
            if not session.closed and not gadget.conn.closed:
                self._safe_send_json(gadget, build_error("realtime_error", safe_reason))
                self._safe_send_json(gadget, build_avatar_state("idle"))
        finally:
            session.closed = True
            session.pcm_tail.clear()
            session.speaking = False
            with self._lock:
                session.pending_uplink.clear()
                if self._sessions.get(device_id) is session:
                    del self._sessions[device_id]
