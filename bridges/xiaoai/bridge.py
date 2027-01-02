"""Opt-in polling bridge. Only the community SDK handles speaker access."""
import argparse
import asyncio
from collections import deque
import hashlib
import json
import logging
from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid


def config(file):
    fields = {"MI_USER", "MI_PASS", "MI_DEVICE_ID", "GATEWAY_URL", "GADGET_TOKEN", "PREFIX"}
    values = {}
    for raw in file.read_text(encoding="utf-8-sig").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        name, sep, value = raw.partition("=")
        if not sep or name not in fields or name in values or not value.strip():
            raise ValueError("invalid bridge settings")
        values[name] = value.strip()
    if values.keys() != fields:
        raise ValueError("incomplete settings")
    _validate_gateway(values["GATEWAY_URL"], values["GADGET_TOKEN"])
    return values


def _validate_gateway(origin, credential):
    try:
        url = urlsplit(origin)
        if (url.scheme == "https" and url.hostname and url.username is None
                and url.path in ("", "/") and url.port != 0 and not url.netloc.endswith(":")
                and "%" not in url.netloc and ("[" not in url.netloc or
                    (url.netloc.startswith("[") and url.netloc.partition("]")[2] in ("", f":{url.port}")))
                and origin.isprintable() and not any(c.isspace() or c in "\\?#" for c in origin)
                and credential and all(33 <= ord(c) <= 126 for c in credential)):
            return
    except ValueError:
        # Never forward parser diagnostics containing the supplied origin.
        pass
    raise ValueError("Invalid HTTPS gateway or credential")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _has_tier2_or_code(data):
    if not isinstance(data, dict):
        return False
    if data.get("pending_confirm") or data.get("code"):
        return True
    action_result = data.get("action_result")
    if isinstance(action_result, dict) and (action_result.get("pending_confirm") or action_result.get("code")):
        return True
    tool_results = data.get("tool_results")
    if isinstance(tool_results, list):
        for item in tool_results:
            if isinstance(item, dict) and (item.get("pending_confirm") or item.get("code")):
                return True
    return False


def _safe_error(exc, credentials):
    # Decoder exceptions retain the original response even when str(exc) is safe.
    if isinstance(exc, json.JSONDecodeError):
        return json.JSONDecodeError("Invalid gateway response", "", 0)
    if isinstance(exc, UnicodeDecodeError):
        return UnicodeDecodeError("utf-8", b"", 0, 1, "Invalid gateway response")
    details = (str(exc), repr(exc), *getattr(exc, "__notes__", ()))
    if (exc.__cause__ is None and exc.__context__ is None
            and not any(value and value in detail for value in credentials for detail in details)):
        raise
    error = TimeoutError if isinstance(exc, TimeoutError) else RuntimeError
    return error("Bridge request failed")


def _invalid_constant(value):
    raise ValueError("Invalid gateway JSON")


def ask(origin, credential, text, session, turn):
    _validate_gateway(origin, credential)
    payload = json.dumps({"session_id": session, "turn_id": turn, "text": text}).encode()
    req = Request(origin.rstrip("/") + "/v1/chat", data=payload, method="POST", headers={
        "Authorization": "Bearer " + credential, "Content-Type": "application/json"})
    try:
        with build_opener(NoRedirect).open(req, timeout=12) as response:
            body = response.read(65537)
        if len(body) > 65536:
            return None
        data = json.loads(body.decode("utf-8"), parse_constant=_invalid_constant)
    except RecursionError:
        error = ValueError("Invalid gateway JSON")
    except Exception as exc:
        if isinstance(exc, HTTPError):
            # open() raised before the response context manager was entered.
            exc.close()
        # Raise after leaving the handler to avoid retaining a sensitive __context__.
        error = _safe_error(exc, (credential,))
    else:
        if isinstance(data, dict) and (data.get("session_id", session) != session
                                       or data.get("turn_id", turn) != turn):
            return None
        return _reply(data, credential)
    raise error


def _reply(data, credential):
    if not isinstance(data, dict):
        return None
    reply = data.get("reply")
    if (data.get("ok") is not True or not isinstance(reply, str) or not reply.strip()
            or _has_tier2_or_code(data) or credential in reply):
        return None
    return reply[:300]


class Bridge:
    def __init__(self, speaker, device, prefix, gateway, clock=time.time):
        self.speaker, self.device = speaker, device
        self.prefix, self.gateway = prefix, gateway
        self.clock = clock
        self.after = int(clock() * 1000)
        self.seen = deque(maxlen=256)
        self.session = uuid.uuid4().hex

    async def poll(self):
        items = await self.speaker.get_latest_ask(self.device)
        now = int(self.clock() * 1000)
        selected = []
        for item in items:
            if not isinstance(item, dict):
                continue
            stamp = item.get("timestamp_ms")
            key = item.get("request_id")
            if (type(stamp) is not int or not isinstance(key, str) or not key.strip()
                    or not key.isprintable() or stamp <= self.after
                    or stamp <= now - 15000 or stamp > now + 1000):
                continue
            turn = hashlib.sha256(key.encode()).hexdigest()
            if turn in self.seen:
                continue
            self.seen.append(turn)
            response = item.get("response")
            if not isinstance(response, dict) or not isinstance(response.get("answer"), list):
                continue
            for answer in response["answer"]:
                if not isinstance(answer, dict):
                    continue
                text = answer.get("question")
                if isinstance(text, str) and text.startswith(self.prefix):
                    question = text[len(self.prefix):].strip()
                    if 0 < len(question) <= 512:
                        selected.append((stamp, turn, question))
                    break
        if not selected:
            return False
        # Only speak the newest request. Never replay a stale queue or retry TTS.
        selected_stamp, turn, text = max(selected)
        self.after = selected_stamp
        reply = await self.gateway(text, self.session, turn)
        if not reply or self.after != selected_stamp:
            return False
        return await self.speaker.text_to_speech(self.device, reply)


async def run():
    values = config(Path(__file__).with_name(".env"))
    credentials = tuple(values.get(k) for k in ("MI_USER", "MI_PASS", "MI_DEVICE_ID", "GADGET_TOKEN"))
    try:
        return await _run(values, credentials)
    except Exception as exc:
        error = _safe_error(exc, credentials)
    raise error


async def _run(values, credentials):
    from miservice import MiAccount, MiNAService
    account = MiAccount(None, values["MI_USER"], values["MI_PASS"],
                        token_store=None, otp_callback=None)
    speaker = MiNAService(account)

    async def gateway(text, session, turn):
        reply = await asyncio.to_thread(ask, values["GATEWAY_URL"], values["GADGET_TOKEN"],
                                        text, session, turn)
        if reply and not any(value and value in reply for value in credentials):
            return reply
        return None

    bridge = Bridge(speaker, values["MI_DEVICE_ID"], values["PREFIX"], gateway)
    failures = 0
    while True:
        try:
            await asyncio.wait_for(bridge.poll(), 25)
            failures = 0
        except Exception:
            failures += 1
            if failures >= 3:
                raise
            print("Poll failed. Backing off.", file=sys.stderr)
        await asyncio.sleep(2.5 * (2 ** failures))


class BridgeParser(argparse.ArgumentParser):
    def error(self, message):
        super().error("invalid arguments; see --help")


if __name__ == "__main__":
    cli = BridgeParser(allow_abbrev=False)
    cli.add_argument("--enable-cloud", action="store_true")
    if not cli.parse_args().enable_cloud:
        cli.exit(message="Cloud bridge disabled.\n")
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except Exception:
        sys.exit("Bridge stopped. Check settings and provider access.")
