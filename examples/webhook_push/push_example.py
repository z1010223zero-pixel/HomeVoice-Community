"""Send one text announcement. Deduplicate events in the calling workflow."""
import argparse
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
from urllib.parse import quote, urlsplit


def push(origin, device_id, token, text, idempotency_key, priority="normal"):
    url = urlsplit(origin)
    local = url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")
    if (not local and url.scheme != "https") or not url.hostname or url.username is not None \
            or url.path not in ("", "/") or url.query or url.fragment:
        raise ValueError("Expected an HTTPS gateway origin or loopback HTTP")
    if not all(value.strip() for value in (device_id, token, text, idempotency_key)) \
            or "/" in device_id or device_id in (".", ".."):
        raise ValueError("Invalid push parameters")
    body = {
        "source_agent": "webhook",
        "push_id": idempotency_key,
        "speak_text": text,
        "priority": priority,
        "respect_dnd": True,
    }
    path = f"/v1/devices/{quote(device_id, safe='')}/push"
    connection = (HTTPConnection if local else HTTPSConnection)(url.hostname, url.port, timeout=10)
    try:
        connection.request("POST", path, json.dumps(body).encode(), {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise HTTPException(f"Push failed (HTTP {response.status})")
        return json.load(response)
    finally:
        connection.close()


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
