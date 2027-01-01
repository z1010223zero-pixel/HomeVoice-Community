"""Generate an unprivileged candidate config from GET /api/states only.

Set HA_URL (HTTPS origin) and HA_TOKEN in the caller's environment.
Use --output with a new private file, never commit its contents.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_STATE_BYTES = 16 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _reject_nonfinite(value):
    raise ValueError("invalid JSON number")


def states(origin, credential):
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username is not None or
            url.query or url.fragment or url.path not in ("", "/") or not credential.strip()):
        raise ValueError("expected an HTTPS origin and credential")
    request = Request(f"https://{url.netloc}/api/states", method="GET",
                      headers={"Authorization": "Bearer " + credential, "Accept": "application/json"})
    with build_opener(NoRedirect).open(request, timeout=10) as response:
        raw = response.read(MAX_STATE_BYTES + 1)
    if len(raw) > MAX_STATE_BYTES:
        raise ValueError("state list too large")
    data = json.loads(raw, parse_constant=_reject_nonfinite)
    if not isinstance(data, list):
        raise ValueError("invalid state list")
    return data


def candidate(rows, credential):
    devices = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        entity = row.get("entity_id")
        if not isinstance(entity, str) or not re.fullmatch(r"(light|climate|switch|remote)\.[a-z0-9_]+", entity):
            continue
        attrs = row.get("attributes")
        if not isinstance(attrs, dict):
            continue
        name = attrs.get("friendly_name")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            continue
        if not all(c.isprintable() for c in name):
            continue
        if "bearer " in name.lower() or (credential and (credential in name or credential in entity)):
            continue
        # A name is not evidence for room membership or a control capability.
        devices[entity] = {"aliases": [name.strip()], "room": "", "capabilities": []}
    if not devices:
        raise ValueError("no candidates")
    return {
        "devices": dict(sorted(devices.items())),
        "policy": {"read_entities": [], "safe_control_entities": [],
                   "confirm_required_entities": [], "protected_entities": [],
                   "allow_inline_demo_confirm": False},
        "brain": {"provider": "mock", "allow_tools": False},
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    try:
        credential = os.environ["HA_TOKEN"]
        result = candidate(states(os.environ["HA_URL"], credential), credential)
        payload = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
        fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(payload)
        print(f"Draft created: {len(result['devices'])} candidates, no permissions granted.")
        return 0
    except Exception:
        print("Discovery failed. Check HTTPS, access, candidates and a new output file.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
