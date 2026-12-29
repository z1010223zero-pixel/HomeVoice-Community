"""Verify source release metadata in CI with Python 3.11+."""
import os
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def main():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf8"))["project"]["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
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
        text = path.read_text("utf8")
        if marker not in text:
            raise SystemExit(f"version mismatch in {name}")
        if path.suffix == ".md":
            for url in re.findall(r"\]\(([^)]+)\)", text):
                target = url.partition("#")[0]
                if target and "://" not in target and not (path.parent / target).is_file():
                    raise SystemExit(f"broken link in {name}: {target}")
    print(f"v{version}: metadata and release links OK")


if __name__ == "__main__":
    main()
