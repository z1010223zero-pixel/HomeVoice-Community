"""Generate an unprivileged candidate config from GET /api/states only.

Set HA_URL (HTTPS origin) and HA_TOKEN in the caller's environment.
Use --output with a new private file, never commit its contents.
"""
import argparse
import ipaddress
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


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def valid_ha_authority(authority):
    # urlsplit can ignore suffixes after ']' or decode percent escapes later.
    match = re.fullmatch(r"(\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9._-]+)(?::[0-9]+)?", authority)
    if not match:
        return False
    host = match[1]
    if host.startswith("["):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            return False
    return ".." not in host and not host.startswith(".")


def states(origin, credential):
    if (not isinstance(origin, str) or any(ord(c) <= 32 for c in origin)
            or not isinstance(credential, str) or not credential.strip()
            or any(not 32 <= ord(c) <= 126 for c in credential)):
        raise ValueError("expected an HTTPS origin and credential")
    try:
        url = urlsplit(origin)
        port = url.port
    except ValueError:
        raise ValueError("invalid HTTPS origin") from None
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None or
            port == 0 or "?" in origin or "#" in origin or url.path not in ("", "/")
            or not valid_ha_authority(url.netloc)):
        raise ValueError("expected an HTTPS origin and credential")
    cred = credential.strip()
    request = Request(f"https://{url.netloc}/api/states", method="GET",
                      headers={"Authorization": "Bearer " + cred, "Accept": "application/json"})
    with build_opener(NoRedirect).open(request, timeout=10) as response:
        raw = response.read(MAX_STATE_BYTES + 1)
    if len(raw) > MAX_STATE_BYTES:
        raise ValueError("state list too large")
    data = json.loads(raw.decode("utf-8-sig"), parse_constant=_reject_nonfinite,
                      object_pairs_hook=_unique_fields)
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
        cred = credential.strip().lower() if isinstance(credential, str) else ""
        if "bearer " in name.lower() or (cred and (cred in name.lower() or cred in entity.lower())):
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
