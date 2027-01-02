"""Gadget v0.1, single negotiated PCM stream. No audio or tokens persisted."""
import json
import sys
import time
import uuid
from collections import deque


def _invalid_constant(value):
    raise ValueError("invalid event JSON")


def encode(kind, /, **fields):
    return json.dumps(dict(v=1, type=kind, **fields), ensure_ascii=False)


def hello(device, room):
    return encode("hello", device_id=device, room=room, device_type="linux_daemon",
                  fw_version="0.1.0", audio=dict(codec="pcm_s16le", sample_rate=16000,
                  channels=1, frame_ms=20), capabilities=dict(audio_in=True, audio_out=True,
                  screen=True, hardware_aec=False, camera=False, ir_blaster=False,
                  local_mcp_tools=[], proactive_push=True, battery_monitor=False))


def pcm(direction, samples):
    if type(direction) is not int or direction not in (1, 2) or len(samples) != 640:
        raise ValueError("expected 20 ms mono PCM16")
    return bytes([direction]) + samples


class Gadget:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.seen = deque(maxlen=256)
        self.reset()

    def reset(self):
        self.ping = None
        self.ready = self.muted = False
        self.dnd = True
        self.urgent = []
        self._push_silenced = False
        self.state = "idle"
        self.turn = {}
        self.queue = deque(maxlen=100)
        self.card = None
        self.metrics = {}
        self.started = {}

    def mark(self, name):
        if name in self.started:
            self.metrics[name] = round((self.clock() - self.started.pop(name)) * 1000, 3)

    def wake(self):
        if not self.ready:
            raise ValueError("not connected")
        self.started = {"wake": self.clock()}
        self.metrics.clear()
        self.card = None
        self.turn = dict(session_id=uuid.uuid4().hex, turn_id=uuid.uuid4().hex)
        self.queue.clear()
        self.muted = False
        self._push_silenced = False
        self.state = "listening"
        self.mark("wake")
        return encode("wake_detected", **self.turn, keyword="manual", confidence=1.0)

    def interrupt(self):
        if not self.turn:
            raise ValueError("no active turn")
        self.started["stop"] = self.clock()
        self.muted = True
        return encode("barge_in", **self.turn, reason="user_speech")

    def show(self, card):
        if not isinstance(card, dict):
            raise ValueError("invalid card")
        ttl = card.get("ttl_s", 60)
        if not card.get("card_id") or type(ttl) is not int or ttl <= 0:
            return
        if card.get("kind") == "confirm_tier2":
            actions = card.get("actions", [])
            if not isinstance(actions, list) or not all(isinstance(a, dict) for a in actions):
                raise ValueError("invalid actions")
            ttl = min(ttl, 60)
        if ttl > sys.float_info.max:
            raise ValueError("invalid lifetime")
        self.card = card, self.clock() + ttl

    def action(self, approve, code):
        if type(approve) is not bool or not isinstance(code, str) or not code.strip():
            raise ValueError("decision and code required")
        if not self.card or self.clock() >= self.card[1]:
            raise ValueError("missing or expired card")
        card = self.card[0]
        button = "approve" if approve else "reject"
        if (card.get("kind") != "confirm_tier2" or not card.get("confirm_id") or
                not any(a.get("id") == button for a in card.get("actions", []))):
            raise ValueError("unbound decision")
        self.card = None
        return encode("ui_action", card_id=card["card_id"], confirm_id=card["confirm_id"],
                      action="tier2_confirm", approve=approve, code=code)

    def receive(self, frame):
        if isinstance(frame, bytes):
            if not self.ready or frame[:1] != bytes([2]) or len(frame) != 641:
                raise ValueError("bad downlink")
            if not self.muted:
                self.queue.append(frame[1:])
            return
        try:
            if not isinstance(frame, str) or len(frame) > 65536 or len(frame.encode()) > 65536:
                raise ValueError("invalid frame size")
            event = json.loads(frame, parse_constant=_invalid_constant)
        except (ValueError, RecursionError):
            # Drop the decoder's reference to the untrusted payload.
            event = None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str) or not event["type"].strip():
            raise ValueError("expected an event with a non-empty type")
        if type(event.get("v", 1)) is not int or event.get("v", 1) != 1:
            raise ValueError("incompatible protocol")
        kind = event["type"]
        if kind == "welcome":
            if self.ready or event.get("accepted_codec") != "pcm_s16le":
                raise ValueError("PCM negotiation failed")
            self.ready = True
            self.dnd = event.get("dnd_active", True) is not False
            self.urgent = event.get("urgent_sources", [])
            if not isinstance(self.urgent, list):
                self.urgent = []
        elif not self.ready:
            raise ValueError("welcome required")
        elif any(k in event and (k not in self.turn or event[k] != self.turn[k])
                 for k in ("session_id", "turn_id")):
            return
        elif "utterance_id" in event and (not self.turn or event["utterance_id"] != self.turn["turn_id"]):
            return
        elif kind == "tts_stop":
            if not self.turn or not self.turn.keys() <= event.keys():
                return
            self.queue.clear()
            self.muted = True
            self.state = "listening"
            self.mark("stop")
        elif kind == "avatar_state":
            if event.get("state") not in ("idle", "listening", "thinking", "speaking", "alert"):
                raise ValueError("unknown state")
            self.state = event["state"]
            if (self.state == "speaking" and self.turn and not self._push_silenced
                    and "stop" not in self.started):
                self.muted = False
        elif kind == "ui_card":
            self.show(event)
        elif kind == "proactive_push":
            if not event.get("push_id") or event["push_id"] in self.seen:
                return
            if event.get("card"):
                self.show(event["card"])
            self.seen.append(event["push_id"])
            override = (event.get("priority") == "urgent" and
                        event.get("respect_dnd") is False and
                        event.get("source_agent") in self.urgent)
            self.muted = self.dnd and not override
            if self.muted:
                self._push_silenced = True
                self.queue.clear()
                return "silent"
            self._push_silenced = False
            self.state = "alert"
            return "alert"
        return kind
