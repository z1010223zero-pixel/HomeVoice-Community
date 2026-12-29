"""HomeVoice Gadget Hub: zero-dependency RFC 6455 WebSocket hub for Gadget Wire Protocol v0.1."""

from .hub import ConnectedGadget, GadgetHub
from .realtime_bridge import GadgetRealtimeBridge, pcm_frame_bytes, resample_pcm16_mono
from .protocol import (
    AUDIO_PREFIX_DOWNLINK,
    AUDIO_PREFIX_UPLINK,
    PROTOCOL_VERSION,
    AudioSpec,
    GadgetCapabilities,
    GadgetHello,
    ProactivePushRequest,
    decode_audio_frame,
    encode_audio_frame,
)
from .ws_transport import WebSocketConnection, WebSocketError, WebSocketProtocolError, connect_websocket

__all__ = [
    "AUDIO_PREFIX_DOWNLINK",
    "AUDIO_PREFIX_UPLINK",
    "AudioSpec",
    "ConnectedGadget",
    "GadgetCapabilities",
    "GadgetHello",
    "GadgetHub",
    "GadgetRealtimeBridge",
    "PROTOCOL_VERSION",
    "ProactivePushRequest",
    "WebSocketConnection",
    "WebSocketError",
    "WebSocketProtocolError",
    "connect_websocket",
    "decode_audio_frame",
    "encode_audio_frame",
    "pcm_frame_bytes",
    "resample_pcm16_mono",
]
