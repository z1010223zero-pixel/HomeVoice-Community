"""Minimal zero-dependency .env loader matching docker-compose semantics."""

from __future__ import annotations

import os
from pathlib import Path


def _parse_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        quote = value[0]
        inner = value[1:-1]
        if quote == '"':
            return (
                inner.replace(r"\n", "\n")
                .replace(r"\r", "\r")
                .replace(r"\t", "\t")
                .replace(r"\"", '"')
                .replace(r"\\", "\\")
            )
        return inner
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
