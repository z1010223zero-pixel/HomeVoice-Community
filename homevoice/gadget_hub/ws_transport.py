"""Zero-dependency RFC 6455 WebSocket framing, upgrade handshake, and client helper."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import socket
import ssl
import struct
import threading
from typing import Any, Mapping

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
DEFAULT_MAX_FRAME_BYTES = 1024 * 1024  # 1 MiB

OPCODE_CONT = 0x0
OPCODE_TEXT = 0x1
OPCODE_BINARY = 0x2
OPCODE_CLOSE = 0x8
OPCODE_PING = 0x9
OPCODE_PONG = 0xA


class WebSocketError(Exception):
    """Base error for WebSocket transport operations."""


class WebSocketProtocolError(WebSocketError):
    """Raised on malformed, unmasked, or oversized WebSocket frames."""


def compute_accept_key(sec_key: str) -> str:
    """Compute RFC 6455 Sec-WebSocket-Accept response value."""
    digest = hashlib.sha1((sec_key.strip() + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def parse_upgrade_headers(headers: Mapping[str, str]) -> str:
    """Validate incoming HTTP Upgrade headers and return Sec-WebSocket-Key."""
    lowered = {str(k).lower(): str(v).strip() for k, v in headers.items()}
    if lowered.get("upgrade", "").lower() != "websocket":
        raise WebSocketProtocolError("missing or invalid Upgrade: websocket header")
    conn_tokens = {tok.strip().lower() for tok in lowered.get("connection", "").split(",")}
    if "upgrade" not in conn_tokens:
        raise WebSocketProtocolError("missing Connection: Upgrade header")
    version = lowered.get("sec-websocket-version", "")
    if version != "13":
        raise WebSocketProtocolError(f"missing or unsupported Sec-WebSocket-Version: {version}")
    sec_key = lowered.get("sec-websocket-key", "")
    if not sec_key:
        raise WebSocketProtocolError("missing Sec-WebSocket-Key header")
    try:
        raw_key = base64.b64decode(sec_key, validate=True)
    except Exception as exc:
        raise WebSocketProtocolError("invalid Sec-WebSocket-Key base64") from exc
    if len(raw_key) != 16:
        raise WebSocketProtocolError("Sec-WebSocket-Key must decode to 16 bytes")
    return sec_key


def _apply_mask(data: bytes, mask: bytes) -> bytes:
    if not data:
        return b""
    out = bytearray(len(data))
    for i, b in enumerate(data):
        out[i] = b ^ mask[i & 3]
    return bytes(out)


def encode_frame(opcode: int, payload: bytes, *, mask: bool = False) -> bytes:
    """Encode a single unfragmented RFC 6455 WebSocket frame."""
    first = 0x80 | (opcode & 0x0F)
    length = len(payload)
    mask_bit = 0x80 if mask else 0x00
    parts: list[bytes] = []
    if length < 126:
        parts.append(bytes([first, mask_bit | length]))
    elif length <= 0xFFFF:
        parts.append(bytes([first, mask_bit | 126]) + struct.pack(">H", length))
    else:
        parts.append(bytes([first, mask_bit | 127]) + struct.pack(">Q", length))
    if mask:
        mask_key = os.urandom(4)
        parts.append(mask_key)
        parts.append(_apply_mask(payload, mask_key))
    else:
        parts.append(payload)
    return b"".join(parts)


class WebSocketConnection:
    """Thread-safe RFC 6455 WebSocket connection wrapping a TCP socket."""

    def __init__(
        self,
        sock: socket.socket,
        *,
        rfile: Any | None = None,
        initial_buffer: bytes = b"",
        require_masked: bool = True,
        mask_outgoing: bool = False,
        max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
    ) -> None:
        self._sock = sock
        self._rfile = rfile
        self._buf = bytearray(initial_buffer)
        self._require_masked = require_masked
        self._mask_outgoing = mask_outgoing
        self._max_frame_bytes = max_frame_bytes
        self._send_lock = threading.Lock()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def get_timeout(self) -> float | None:
        try:
            return self._sock.gettimeout()
        except OSError:
            return None

    def set_timeout(self, timeout: float | None) -> None:
        try:
            self._sock.settimeout(timeout)
        except OSError:
            pass

    def _read_exact(self, n: int) -> bytes:
        if n == 0:
            return b""
        chunks: list[bytes] = []
        remaining = n
        if self._buf:
            take = min(remaining, len(self._buf))
            chunks.append(bytes(self._buf[:take]))
            del self._buf[:take]
            remaining -= take
        while remaining > 0:
            if self._rfile is not None:
                data = self._rfile.read(remaining)
            else:
                data = self._sock.recv(remaining)
            if not data:
                raise EOFError("websocket peer closed connection")
            chunks.append(data)
            remaining -= len(data)
        return b"".join(chunks)

    def _send_raw(self, opcode: int, payload: bytes) -> None:
        frame = encode_frame(opcode, payload, mask=self._mask_outgoing)
        with self._send_lock:
            if self._closed:
                return
            self._sock.sendall(frame)

    def send_text(self, text: str) -> None:
        self._send_raw(OPCODE_TEXT, text.encode("utf-8"))

    def send_binary(self, payload: bytes) -> None:
        self._send_raw(OPCODE_BINARY, payload)

    def send_ping(self, payload: bytes = b"") -> None:
        self._send_raw(OPCODE_PING, payload[:125])

    def send_pong(self, payload: bytes = b"") -> None:
        self._send_raw(OPCODE_PONG, payload[:125])

    def recv_frame(self) -> tuple[int, bytes] | None:
        """Read the next data frame (opcode, payload). Returns None on clean close/EOF."""
        frag_opcode: int | None = None
        frag_parts: list[bytes] = []
        frag_size = 0

        while not self._closed:
            try:
                header = self._read_exact(2)
            except (EOFError, OSError):
                return None
            b0, b1 = header[0], header[1]
            fin = bool(b0 & 0x80)
            rsv = b0 & 0x70
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F

            if rsv != 0:
                self.close(code=1002, reason="reserved bits set")
                raise WebSocketProtocolError("non-zero RSV bits are not supported")
            if self._require_masked and not masked:
                self.close(code=1002, reason="unmasked client frame")
                raise WebSocketProtocolError("client frames must be masked")
            if not self._require_masked and masked:
                self.close(code=1002, reason="masked server frame")
                raise WebSocketProtocolError("server frames must not be masked")

            try:
                if length == 126:
                    length = struct.unpack(">H", self._read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack(">Q", self._read_exact(8))[0]
                if length > self._max_frame_bytes:
                    self.close(code=1009, reason="frame too large")
                    raise WebSocketProtocolError(f"frame length {length} exceeds limit {self._max_frame_bytes}")
                if opcode >= 0x8 and (not fin or length > 125):
                    self.close(code=1002, reason="invalid control frame")
                    raise WebSocketProtocolError("invalid WebSocket control frame")
                mask_key = self._read_exact(4) if masked else b""
                payload = self._read_exact(length)
            except (EOFError, OSError):
                return None

            if masked:
                payload = _apply_mask(payload, mask_key)

            if opcode == OPCODE_PING:
                try:
                    self.send_pong(payload)
                except OSError:
                    return None
                continue
            if opcode == OPCODE_PONG:
                continue
            if opcode == OPCODE_CLOSE:
                try:
                    close_code = payload[:2] if len(payload) >= 2 else struct.pack(">H", 1000)
                    self._send_raw(OPCODE_CLOSE, close_code)
                except OSError:
                    pass
                self.close()
                return None

            if opcode == OPCODE_CONT:
                if frag_opcode is None:
                    self.close(code=1002, reason="unexpected continuation")
                    raise WebSocketProtocolError("unexpected continuation frame")
                frag_size += len(payload)
                if frag_size > self._max_frame_bytes:
                    self.close(code=1009, reason="message too large")
                    raise WebSocketProtocolError("fragmented message exceeds limit")
                frag_parts.append(payload)
                if fin:
                    full = b"".join(frag_parts)
                    return frag_opcode, full
                continue

            if opcode not in (OPCODE_TEXT, OPCODE_BINARY):
                self.close(code=1003, reason="unsupported opcode")
                raise WebSocketProtocolError(f"unsupported opcode: {opcode}")

            if frag_opcode is not None:
                self.close(code=1002, reason="interleaved data frame")
                raise WebSocketProtocolError("expected continuation frame before new data frame")

            if fin:
                return opcode, payload

            frag_opcode = opcode
            frag_parts = [payload]
            frag_size = len(payload)

        return None

    def close(self, *, code: int | None = None, reason: str = "") -> None:
        with self._send_lock:
            if self._closed:
                return
            if code is not None:
                try:
                    payload = struct.pack(">H", code) + reason.encode("utf-8")[:120]
                    self._sock.sendall(encode_frame(OPCODE_CLOSE, payload, mask=self._mask_outgoing))
                except OSError:
                    pass
            self._closed = True
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass


def connect_websocket(
    host: str,
    port: int,
    path: str = "/v1/gadget/ws",
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = 5.0,
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES,
    use_tls: bool = False,
    ssl_context: ssl.SSLContext | None = None,
    server_hostname: str | None = None,
) -> WebSocketConnection:
    """Open a pure-stdlib RFC 6455 WebSocket client connection over TCP or TLS (WSS)."""
    sock: socket.socket = socket.create_connection((host, port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        if use_tls or ssl_context is not None:
            ctx = ssl_context or ssl.create_default_context()
            sock = ctx.wrap_socket(sock, server_hostname=server_hostname or host)
            sock.settimeout(timeout)
        if "\r" in path or "\n" in path:
            raise WebSocketProtocolError("CRLF not allowed in WebSocket handshake")
        sec_key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        req_headers: dict[str, str] = {
            "Host": f"{host}:{port}",
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": sec_key,
            "Sec-WebSocket-Version": "13",
        }
        if headers:
            lower_map = {k.lower(): k for k in req_headers}
            for k, v in headers.items():
                key_str = str(k)
                val_str = str(v)
                if "\r" in key_str or "\n" in key_str or "\r" in val_str or "\n" in val_str:
                    raise WebSocketProtocolError("CRLF not allowed in WebSocket handshake")
                existing_key = lower_map.get(key_str.lower())
                if existing_key is not None and existing_key != key_str:
                    del req_headers[existing_key]
                req_headers[key_str] = val_str
                lower_map[key_str.lower()] = key_str

        lines = [f"GET {path} HTTP/1.1"]
        lines.extend(f"{k}: {v}" for k, v in req_headers.items())
        raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")
        sock.sendall(raw_req)

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise WebSocketError("connection closed before HTTP upgrade response")
            buf.extend(chunk)
            if len(buf) > 32768:
                raise WebSocketProtocolError("HTTP upgrade response headers too large")

        head_end = buf.index(b"\r\n\r\n")
        head_bytes = bytes(buf[:head_end])
        leftover = bytes(buf[head_end + 4 :])
        header_lines = head_bytes.decode("iso-8859-1").split("\r\n")
        status_line = header_lines[0]
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or parts[0] != "HTTP/1.1" or parts[1] != "101":
            raise WebSocketError(f"WebSocket upgrade rejected: {status_line}")

        resp_headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                resp_headers[k.strip().lower()] = v.strip()
        expected_accept = compute_accept_key(sec_key)
        if resp_headers.get("sec-websocket-accept") != expected_accept:
            raise WebSocketProtocolError("invalid Sec-WebSocket-Accept header")
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise

    return WebSocketConnection(
        sock,
        initial_buffer=leftover,
        require_masked=False,
        mask_outgoing=True,
        max_frame_bytes=max_frame_bytes,
    )
