"""One sequential session. A retry must reuse its original turn ID."""
from dataclasses import dataclass
from hashlib import sha256
from threading import RLock
from typing import Protocol

from .config import Config
from .parser import parse


class Conversation(Protocol):
    def respond(self, text: str) -> str: ...


class EchoFreeChat:
    def respond(self, text: str) -> str:
        return "模拟对话已接收"


@dataclass(frozen=True)
class Result:
    route: str
    device: str | None = None
    readback: str | None = None
    reply: str | None = None


class Session:
    def __init__(self, config: Config, chat: Conversation | None = None):
        self.config = config
        self.chat = chat if chat is not None else EchoFreeChat()
        self.state = {}
        self.writes = self.chat_calls = 0
        self.handed_off = False
        self.history = {}
        self._lock = RLock()

    def turn(self, key: str, text: str, *, uncertain: bool = False) -> Result:
        if not isinstance(key, str) or not key.strip() or not isinstance(text, str) or not text.strip():
            raise ValueError("non-empty turn ID and text required")
        stamp = (sha256(text.encode()).digest(), uncertain)
        # Serialize the whole turn, including handoff and publication to retries.
        with self._lock:
            if key in self.history:
                old, result = self.history[key]
                if old != stamp:
                    raise ValueError("turn ID already used")
                return result
            # Reserve before dispatch. A failed backend never causes local replay.
            self.history[key] = (stamp, Result("unknown"))
            result = Result("clarify") if uncertain else self._route(text)
            self.history[key] = (stamp, result)
            return result

    def _route(self, text: str) -> Result:
        if not self.handed_off:
            route, target, action = parse(text, self.config.aliases)
            if route == "control":
                if target not in self.config.allow or action not in ("on", "off"):
                    return Result("denied")
                self.state[target] = action
                self.writes += 1
                return Result("control", target, self.state[target])
            if route != "chat":
                return Result(route)
        if not self.config.mock_chat:
            return Result("disabled")
        self.handed_off = True
        self.chat_calls += 1
        try:
            return Result("chat", reply=self.chat.respond(text))
        except TimeoutError:
            return Result("timeout")
