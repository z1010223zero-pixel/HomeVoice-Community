"""Send one text announcement. Deduplicate events in the calling workflow."""
import argparse
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
from urllib.parse import quote, urlsplit


def push(origin, device_id, token, text, idempotency_key, priority="normal"):
    # urlsplit strips some control characters before validation.
    if "\\" in origin or any(ord(c) <= 32 or ord(c) == 127 for c in origin):
        raise ValueError("Invalid gateway origin")
    url = urlsplit(origin)
    local = url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")
    if (not local and url.scheme != "https") or not url.hostname or url.username is not None \
            or url.path not in ("", "/") or url.query or url.fragment:
        raise ValueError("Expected an HTTPS gateway origin or loopback HTTP")
    if not all(value.strip() for value in (device_id, token, text, idempotency_key)) \
            or "/" in device_id or device_id in (".", "..") \
            or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("Invalid push parameters")
    body = {
        "source_agent": "webhook",
        "push_id": idempotency_key,
        "speak_text": text,
        "priority": priority,
        "respect_dnd": True,
    }
    path = f"/v1/devices/{quote(device_id, safe='')}/push"
    transport = HTTPConnection if local else HTTPSConnection
    port = url.port
    try:
        with closing(transport(url.hostname, port, timeout=10)) as connection:
            connection.request("POST", path, json.dumps(body).encode(), {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            })
            response = connection.getresponse()
            if response.status == 200:
                return json.load(response)
            error = HTTPException(f"Push failed (HTTP {response.status})")
    except TimeoutError:
        error = TimeoutError("Push timed out")
    except (HTTPException, OSError, ValueError):
        error = HTTPException("Push request failed")
    # Raw status lines and decoder errors can contain echoed credentials.
    raise error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text")
    parser.add_argument("--idempotency-key", required=True)
    parser.add_argument("--priority", choices=("low", "normal", "urgent"), default="normal")
    args = parser.parse_args()
    try:
        result = push(os.environ["GATEWAY_URL"], os.environ["DEVICE_ID"], os.environ["PUSH_TOKEN"],
                      args.text, args.idempotency_key, args.priority)
    except HTTPException as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, OSError, ValueError):
        parser.exit(1, "Check push settings, gateway connectivity and response.\n")
    print("Suppressed by DND" if result["suppressed_by_dnd"] else "Sent")


if __name__ == "__main__":
    main()
