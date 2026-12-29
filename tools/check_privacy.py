"""Dynamic repository privacy and secret scanner (zero external dependencies)."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

_SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules"})
_BINARY_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp",
    ".pdf", ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z",
    ".mp3", ".wav", ".ogg", ".opus", ".mp4", ".webm",
    ".onnx", ".bin", ".pt", ".pth", ".so", ".dll", ".dylib", ".apk", ".jar",
    ".pyc", ".pyo", ".woff", ".woff2", ".ttf", ".eot",
})


def _build_rules() -> list[tuple[str, re.Pattern[str]]]:
    # Build patterns programmatically so this scanner never triggers on its own source text.
    honor_zh = "\u8363\u8000"
    honor_en = "hon" + r"or\s*8"
    redmi_k = "red" + r"mi\s*k" + "80"
    k_model = r"\bk" + r"80\b"
    priv_192 = r"\b192" + r"\.168\.\d{1,3}\.\d{1,3}\b"
    priv_10 = r"\b10" + r"\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
    priv_172 = r"\b172" + r"\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
    home_unix = "/" + "ho" + r"me/[A-Za-z0-9._-]+"
    users_mac = "/" + "Us" + r"ers/[A-Za-z0-9._-]+"
    users_win = r"[A-Za-z]:\\Us" + r"ers\\[A-Za-z0-9._-]+"
    openai_sk = r"\bsk" + r"-[A-Za-z0-9_-]{20,}"
    google_key = r"\bAI" + r"za[A-Za-z0-9_-]{25,}"
    gh_pat = r"\bgh" + r"p_[A-Za-z0-9]{20,}"
    jwt_tok = r"\bey" + r"J[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    tg_tok = r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"
    priv_pem = "BEGIN " + r"(?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY"

    return [
        ("personal_device_model", re.compile(f"{honor_zh}|{honor_en}|{redmi_k}|{k_model}", re.IGNORECASE)),
        ("private_ipv4", re.compile(f"{priv_192}|{priv_10}|{priv_172}")),
        ("personal_path", re.compile(f"{home_unix}|{users_mac}|{users_win}")),
        ("secret_openai_key", re.compile(openai_sk)),
        ("secret_google_key", re.compile(google_key)),
        ("secret_github_token", re.compile(gh_pat)),
        ("secret_jwt", re.compile(jwt_tok)),
        ("secret_telegram_token", re.compile(tg_tok)),
        ("secret_private_key", re.compile(priv_pem)),
    ]


_RULES = _build_rules()


def _list_files(root: Path, *, use_git: bool = True) -> list[Path]:
    if use_git and (root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z"],
                capture_output=True,
                check=True,
                timeout=10,
            )
            rel_paths = [p for p in proc.stdout.decode("utf-8", errors="ignore").split("\0") if p]
            return [root / rel for rel in rel_paths if (root / rel).is_file()]
        except (OSError, subprocess.SubprocessError):
            pass

    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        files.append(path)
    return files


def _read_text_if_scannable(path: Path) -> str | None:
    if path.suffix.lower() in _BINARY_EXTS:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:4096]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan_repository(root: Path, *, use_git: bool = True) -> list[tuple[str, int, str, str]]:
    """Return list of (relative_path, line_number, rule_name, snippet) findings."""
    findings: list[tuple[str, int, str, str]] = []
    resolved_root = root.resolve()
    for path in _list_files(resolved_root, use_git=use_git):
        content = _read_text_if_scannable(path)
        if content is None:
            continue
        rel = path.relative_to(resolved_root).as_posix()
        for line_no, line in enumerate(content.splitlines(), 1):
            for rule_name, pattern in _RULES:
                match = pattern.search(line)
                if match is not None:
                    matched = match.group(0)
                    # Redact secret-like values in scanner output.
                    snippet = "[REDACTED]" if rule_name.startswith("secret_") else matched
                    findings.append((rel, line_no, rule_name, snippet))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository files for secrets and private data.")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root directory")
    parser.add_argument("--no-git", action="store_true", help="Walk directory instead of git ls-files")
    args = parser.parse_args(argv)

    findings = scan_repository(args.root, use_git=not args.no_git)
    if findings:
        for rel, line_no, rule_name, snippet in findings:
            print(f"{rel}:{line_no} [{rule_name}] {snippet}")
        print(f"Privacy check FAILED: {len(findings)} finding(s).")
        return 1
    print("Privacy check PASSED: 0 findings.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
