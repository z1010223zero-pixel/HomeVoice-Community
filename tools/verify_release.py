"""Verify source release metadata. Python 3.10 can use tomli or pip's bundled copy."""
import os
from pathlib import Path
import re
try:
    import tomllib
except ModuleNotFoundError:
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        try:
            from pip._vendor import tomli as tomllib
        except ImportError:
            tomllib = None

ROOT = Path(__file__).resolve().parents[1]


def main():
    if tomllib is None:
        raise SystemExit("install tomli to verify releases on Python 3.10")
    try:
        version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]["version"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise SystemExit("missing or invalid pyproject.toml metadata") from None
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version, re.ASCII):
        raise SystemExit("expected a three-part version")
    if os.environ.get("GITHUB_REF_TYPE") == "tag" and os.environ.get("GITHUB_REF_NAME") != "v" + version:
        raise SystemExit("tag and package version differ")
    markers = {
        "README.md": f"版本 {version}",
        "CHANGELOG.md": f"## {version}\n",
        "docs/RELEASE.md": f"源码版本为 {version}。",
        "homevoice/mcp_bridge.py": f'"version": "{version}"',
        "clients/android-gadget/build.gradle.kts": f'versionName = "{version}"',
    }
    for name, marker in markers.items():
        path = ROOT / name
        try:
            text = path.read_text("utf8")
        except (OSError, UnicodeError):
            raise SystemExit(f"missing or unreadable release file: {name}") from None
        if name == "README.md":
            matches = re.search(re.escape(marker) + r"(?![\w.+-])", text)
        elif name == "CHANGELOG.md":
            matches = marker.rstrip() in text.splitlines()
        else:
            matches = marker in text
        if not matches:
            raise SystemExit(f"version mismatch in {name}")
        if path.suffix == ".md":
            for url in re.findall(r"\]\(([^)]+)\)", text):
                target = url.partition("#")[0]
                if not target or "://" in target:
                    continue
                try:
                    exists = (path.parent / target).is_file()
                except (OSError, ValueError):
                    exists = False
                if not exists:
                    raise SystemExit(f"broken local link in {name}")
    print(f"v{version}: metadata and release links OK")


if __name__ == "__main__":
    main()
