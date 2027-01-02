# Linux / PC reference Gadget v0.1

From this directory use Python 3.10+.

    python gadget.py --mock-audio
    python -m unittest discover -v

The offline run needs only the standard library. Two in-memory peers exchange
hello/welcome, three synthetic 20 ms PCM16 frames, avatar, playback, barge-in,
tts_stop and a silent push. With the optional transport installed the test suite
also runs the same exchange over a local WebSocket. No audio files are stored.

For live Linux operation install ALSA utilities (arecord, aplay) and
`python -m pip install 'websockets>=15,<18'`. Export GADGET_TOKEN from your
device secret store. For this repository's gateway, it must match
`HOMEVOICE_API_TOKEN`. Use a trusted gateway with a valid TLS certificate.
See [connection troubleshooting](../../docs/TROUBLESHOOTING.md).

    python gadget.py --url wss://gateway.example/v1/gadget/ws --device desk --room study

After `welcome`, enter `wake` to open capture. During a turn, `stop` mutes
new playback and sends `barge_in`. Buffered audio may continue until the
gateway returns `tts_stop`, which clears the queue and stops the player.
Capture stays open until `end`. Enter `wake` again for a new turn.
A blank line or EOF exits. This is a manual wake/interrupt probe,
not acoustic wake detection. Use a headset. No AEC, camera or local tools.
For the active bound Tier-2 card, type approve or reject followed by a space
and the one-time code in a private terminal. Do not record the terminal.
Confirmation cards expire locally after at most 60 seconds. The gateway must provide confirm_id
and verify device binding, TTL, single use and code. During DND only urgent
sources explicitly listed in welcome.urgent_sources with respect_dnd=false
can speak. Text is displayed locally and speech requires gateway PCM.
Use a single ordered audio stream. Send tts_stop before switching turns.

PCM is mono signed little-endian 16 kHz, 640 bytes per frame after the tag.
Heartbeats require echoed timestamps every 20 s. Reconnect uses 1–30 s backoff
and a fresh manifest. No automatic replay of prior commands.

Simulated wake measures local activation, first measures last synthetic input
to playback queue, stop measures interrupt to queue flush. These exclude actual
speaker latency and cannot certify the 400/1500/300 ms targets. Local dispatch
(500 ms), false wakes (1/day), recognition (95%), duplicate and negative writes
(both zero) need independent measurements.
