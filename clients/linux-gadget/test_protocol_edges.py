import json
import struct
import unittest

from protocol import Gadget, encode, pcm


class ProtocolEdges(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.g = Gadget(lambda: self.now)
        self.g.receive(encode("welcome", accepted_codec="pcm_s16le", dnd_active=True))
        self.g.wake()

    def test_signed_extremes_round_trip_little_endian(self):
        samples = struct.pack("<hh", -32768, 32767) * 160
        self.assertEqual(pcm(1, samples), b"\x01" + b"\x00\x80\xff\x7f" * 160)
        self.g.receive(pcm(2, samples))
        self.assertEqual(self.g.queue.pop(), samples)

    def test_off_by_one_and_invalid_directions(self):
        for length in (0, 638, 639, 641, 642):
            with self.subTest(length=length):
                with self.assertRaises(ValueError):
                    pcm(1, bytes(length))
                with self.assertRaises(ValueError):
                    self.g.receive(b"\x02" + bytes(length))
        for direction in (0, 3, True, 1.0):
            with self.subTest(direction=direction), self.assertRaises(ValueError):
                pcm(direction, bytes(640))
        self.assertFalse(self.g.queue)

    def test_silent_push_during_stop_drops_late_audio_until_wake(self):
        g = self.g
        frame = pcm(2, bytes(640))
        g.receive(frame)
        g.interrupt()
        self.assertEqual(g.receive(encode("proactive_push", push_id="quiet")), "silent")
        g.receive(encode("tts_stop", **g.turn))
        g.receive(encode("avatar_state", state="speaking", **g.turn))
        g.receive(frame)
        self.assertFalse(g.queue)
        g.wake()
        g.receive(frame)
        self.assertEqual(len(g.queue), 1)

    def test_duplicate_push_at_deadline_cannot_extend_confirmation(self):
        card = dict(kind="confirm_tier2", card_id="card", confirm_id="decision",
                    ttl_s=2, actions=[{"id": "approve"}])
        push = encode("proactive_push", push_id="quiet", card=card)
        self.g.receive(push)
        self.now = 2
        self.g.receive(push)
        with self.assertRaises(ValueError):
            self.g.action(True, "sample")
        self.g.receive(json.dumps(dict(card, type="ui_card", card_id="next", confirm_id="fresh")))
        self.now = 3.999
        self.assertEqual(json.loads(self.g.action(True, "sample"))["confirm_id"], "fresh")
        with self.assertRaises(ValueError):
            self.g.action(True, "sample")
