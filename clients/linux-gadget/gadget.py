"""Run the offline protocol probe or a Linux ALSA reference terminal."""
import argparse
import asyncio
import json
import os
import sys
import time
from urllib.parse import urlsplit

from protocol import Gadget, encode, hello, pcm


def report(g):
    print("SIMULATED queue timings (not hardware SLOs)")
    for name, goal in (("wake", 400), ("first", 1500), ("stop", 300)):
        print(f"{name}={g.metrics[name]} ms target<={goal} ms")
    print("UNMEASURED dispatch<=500ms false_wakes<=1/day accuracy>=95% duplicates=0 negative_writes=0")


async def mock(ws):
    g = Gadget()
    await ws.send(hello("probe", "demo"))
    g.receive(await ws.recv())
    await ws.send(g.wake())
    for n in range(3):
        await ws.send(pcm(1, bytes((n + 1, 0)) * 320))
    g.started["first"] = g.clock()
    g.receive(await ws.recv())
    g.receive(await ws.recv())
    if g.state != "speaking" or not g.queue:
        raise ValueError("no playback")
    g.mark("first")
    await ws.send(g.interrupt())
    if g.receive(await ws.recv()) != "tts_stop" or g.queue:
        raise ValueError("playback not flushed")
    if g.receive(await ws.recv()) != "silent" or not g.card:
        raise ValueError("DND or push failure")
    report(g)


async def peer(ws):
    if json.loads(await ws.recv())["type"] != "hello":
        raise ValueError("hello required")
    await ws.send(encode("welcome", accepted_codec="pcm_s16le", dnd_active=True))
    wake = json.loads(await ws.recv())
    ids = {key: wake[key] for key in ("session_id", "turn_id")}
    for _ in range(3):
        frame = await ws.recv()
        if len(frame) != 641 or frame[0] != 1:
            raise ValueError("uplink")
    await ws.send(encode("avatar_state", state="speaking", **ids))
    await ws.send(pcm(2, frame[1:]))
    if json.loads(await ws.recv())["type"] != "barge_in":
        raise ValueError("expected interrupt")
    await ws.send(encode("tts_stop", **ids))
    await ws.send(encode("proactive_push", push_id="sample", priority="low",
                         respect_dnd=True, card=dict(kind="info", card_id="demo", ttl_s=30)))


class Wire:
    def __init__(self):
        self.frames = asyncio.Queue()

    async def send(self, data):
        await self.other.frames.put(data)

    async def recv(self):
        return await self.frames.get()


async def loopback():
    a, b = Wire(), Wire()
    a.other, b.other = b, a
    await asyncio.wait_for(asyncio.gather(mock(a), peer(b)), timeout=5)


async def heartbeat(ws, g, interval=20):
    while True:
        await asyncio.sleep(interval)
        if not g.ready or g.ping is not None:
            raise TimeoutError("handshake or pong timeout")
        g.ping = time.time_ns() // 1000000
        await ws.send(encode("ping", ts=g.ping))


async def session(ws, g, args, commands):
    g.reset()
    await ws.send(hello(args.device, args.room))
    alsa = ["-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"]
    player = mic = None

    def stop(proc):
        if proc and proc.returncode is None:
            proc.kill()

    async def capture():
        nonlocal mic
        try:
            while True:
                raw = await commands.readline()
                if not raw:
                    raise EOFError
                line = raw.decode().strip()
                if line == "wake" and g.ready and mic is None:
                    mic = await asyncio.create_subprocess_exec("arecord", *alsa,
                                                              stdout=asyncio.subprocess.PIPE)
                    await ws.send(g.wake())
                elif line == "stop" and g.turn:
                    await ws.send(g.interrupt())
                elif line == "end":
                    stop(mic)
                    mic = None
                    g.started["first"] = g.clock()
                elif line.startswith(("approve ", "reject ")):
                    try:
                        await ws.send(g.action(line.startswith("approve "), line.split()[1]))
                    except ValueError:
                        print("Confirmation unavailable")
        finally:
            stop(mic)

    async def uplink():
        while True:
            if not mic:
                await asyncio.sleep(.01)
                continue
            source = mic
            try:
                data = await source.stdout.readexactly(640)
            except asyncio.IncompleteReadError:
                if source is mic:
                    raise
                continue
            if source is mic:
                await ws.send(pcm(1, data))

    async def playback():
        nonlocal player
        while True:
            if g.queue and not g.muted:
                if not player:
                    player = await asyncio.create_subprocess_exec("aplay", *alsa,
                                                                 stdin=asyncio.subprocess.PIPE)
                if g.queue and not g.muted:
                    player.stdin.write(g.queue.popleft())
                    g.mark("first")
                    await player.stdin.drain()
            await asyncio.sleep(.01)

    async def receive():
        nonlocal player
        while True:
            frame = await ws.recv()
            result = g.receive(frame)
            if result == "alert":
                print(repr(json.loads(frame).get("speak_text", "")), flush=True)
            if result == "pong" and json.loads(frame).get("ts") == g.ping:
                g.ping = None
            if result in ("tts_stop", "silent"):
                stop(player)
                player = None
            if result in ("alert", "silent", "ui_card", "avatar_state", "tts_stop", "welcome"):
                print(g.state, g.metrics, flush=True)
                if g.card and result in ("alert", "silent", "ui_card"):
                    print(repr([g.card[0].get(k) for k in ("title", "body")]), flush=True)

    jobs = [asyncio.create_task(task) for task in
            (heartbeat(ws, g), capture(), uplink(), playback(), receive())]
    try:
        await asyncio.gather(*jobs)
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        stop(player)


def live_token(address):
    token = os.environ.get("GADGET_TOKEN", "")
    try:
        url = urlsplit(address)
        if (url.scheme == "wss" and url.hostname and url.username is None
                and url.port != 0 and not url.netloc.endswith(":")
                and "%" not in url.netloc and ("[" not in url.netloc or
                    (url.netloc.startswith("[") and url.netloc.partition("]")[2] in ("", f":{url.port}")))
                and address.isprintable() and not any(c.isspace() or c in "\\?#" for c in address)
                and token and all(33 <= ord(c) <= 126 for c in token)):
            return token
    except ValueError:
        # URL parsing errors can include credentials or the original port.
        pass
    raise SystemExit("Use wss and a separate GADGET_TOKEN")


async def live(args):
    token = live_token(args.url)
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException
    commands = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(commands), sys.stdin)
    try:
        await reconnect(args, commands, connect, WebSocketException, token)
    finally:
        transport.close()


async def reconnect(args, commands, connect, socket_error, token):
    g, delay = Gadget(), 1
    while not commands.at_eof():
        connected_at = None
        try:
            async with connect(args.url, additional_headers={"Authorization": "Bearer " + token},
                               ping_interval=None, max_size=65536) as ws:
                connected_at = g.clock()
                await session(ws, g, args, commands)
        except (socket_error, OSError, ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            # A welcome alone doesn't prove stability. Require one heartbeat interval.
            if g.ready and connected_at is not None and g.clock() - connected_at >= 20:
                delay = 1
            g.reset()
            if commands.at_eof():
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        except EOFError:
            # Command EOF ends the client. IncompleteReadError above is an EOFError too.
            return


class ClientParser(argparse.ArgumentParser):
    def error(self, message):
        super().error("invalid arguments; see --help")


if __name__ == "__main__":
    cli = ClientParser(allow_abbrev=False)
    modes = cli.add_mutually_exclusive_group(required=True)
    modes.add_argument("--mock-audio", action="store_true")
    modes.add_argument("--url")
    cli.add_argument("--device", default="desk")
    cli.add_argument("--room", default="study")
    options = cli.parse_args()
    try:
        asyncio.run(loopback() if options.mock_audio else live(options))
    except KeyboardInterrupt:
        pass
    except Exception:
        sys.exit("Gadget stopped. Check settings and transport.")
