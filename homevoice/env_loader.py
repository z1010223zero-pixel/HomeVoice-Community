"""Minimal zero-dependency .env loader matching docker-compose semantics."""

from __future__ import annotations

import os
import re
from pathlib import Path

_DOUBLE_QUOTE_ESC = re.compile(r'\\([nrt"\\])')
_ESC_MAP = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}


def _parse_value(raw: str) -> str:
    value = raw.strip()
    if value and value[0] in ("'", '"'):
        quote = value[0]
        i = 1
        while i < len(value):
            ch = value[i]
            if quote == '"' and ch == "\\" and i + 1 < len(value):
                i += 2
                continue
            if ch == quote:
                inner = value[1:i]
                if quote == '"':
                    return _DOUBLE_QUOTE_ESC.sub(lambda m: _ESC_MAP[m.group(1)], inner)
                return inner
            i += 1
        return value
    # Strip trailing inline comment only when preceded by whitespace.
    for idx, ch in enumerate(value):
        if ch == "#" and idx > 0 and value[idx - 1].isspace():
            return value[:idx].rstrip()
    return value


def load_dotenv_file(path: Path = Path(".env"), *, override: bool = False) -> dict[str, str]:
    """Load key=value pairs from a .env file into os.environ without overriding by default."""
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded

    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].strip()
        if "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        key = key.strip()
        if not key or not all(ch.isalnum() or ch == "_" for ch in key) or key[0].isdigit():
            continue
        value = _parse_value(raw_val)
        loaded[key] = value
        if override or key not in os.environ:
            os.environ[key] = value
    return loaded
