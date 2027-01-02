"""The simulator accepts no endpoints, credentials or executable extensions."""
import json
import re
from dataclasses import dataclass
from pathlib import Path


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate configuration key")
        result[key] = value
    return result


@dataclass
class Config:
    aliases: dict[str, list[str]]
    allow: frozenset[str]
    mock_chat: bool


def load(path: Path) -> Config:
    raw = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw, object_pairs_hook=unique)
    except RecursionError:
        raise ValueError("configuration nested too deeply") from None
    if not isinstance(data, dict) or data.keys() - {"devices", "allow", "mock_chat"}:
        raise ValueError("unknown configuration")
    devices = data.get("devices", {})
    allow = data.get("allow", [])
    chat = data.get("mock_chat", False)
    if not isinstance(devices, dict) or not isinstance(chat, bool):
        raise ValueError("invalid devices or mock_chat")
    aliases = {}
    for device, names in devices.items():
        if not re.fullmatch(r"demo\.[a-z][a-z0-9_]{0,47}", device):
            raise ValueError("invalid mock ID")
        if not isinstance(names, list) or not names:
            raise ValueError("expected list of aliases")
        for name in names:
            if not isinstance(name, str) or not re.fullmatch(r"[一-鿿]{1,24}", name):
                raise ValueError("expected Chinese alias")
            ids = aliases.setdefault(name, [])
            if device in ids:
                raise ValueError("duplicate alias on one device")
            ids.append(device)
    if not isinstance(allow, list) or any(not isinstance(x, str) or x not in devices for x in allow):
        raise ValueError("allow must reference known devices")
    return Config(aliases, frozenset(allow), chat)
