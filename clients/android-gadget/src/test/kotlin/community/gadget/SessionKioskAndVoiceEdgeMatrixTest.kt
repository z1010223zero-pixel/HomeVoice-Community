package community.gadget

import java.nio.ByteBuffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class SessionKioskAndVoiceEdgeMatrixTest {
    private val prefs = Budget(false, true, true)

    @Test fun hubRejectsEncodedRoutesAndRedactsMalformedAddresses() {
        fun request(address: String) =
            Connection(Link.HUB, "fixture", address, "desk", "room", prefs).request()
        val base = "wss://hub.invalid"
        for (path in listOf("/v1%2Fgadget/ws", "/v1/gadget/%77s", "/v1/gadget/ws?",
            "/v1/gadget/ws#private", "/bad path/private")) {
            val error = assertThrows(IllegalArgumentException::class.java) { request(base + path) }
            assertFalse(error.stackTraceToString().contains("private"))
        }
        assertEquals("/v1/gadget/ws", request("$base/v1/gadget/ws").url.encodedPath)
    }

    @Test fun lateCallbacksCannotReviveStoppedCardsOrClearBackoff() {
        val voice = VoiceState()
        val card = Card(JSONObject(), 0)
        voice.card = card
        assertNull(voice.card)
        for (delay in listOf(1000L, 2000L, 4000L, 8000L, 16000L, 30000L, 30000L)) {
            voice.begin()
            voice.card = card
            assertSame(card, voice.card)
            voice.stop(10)
            voice.card = card
            voice.connected(Face.ALERT)
            voice.stop()
            assertNull(voice.card)
            assertEquals(Face.IDLE, voice.face)
            assertEquals(10 + delay, voice.reconnect.retryAt)
        }
        assertEquals(7, voice.failures)
    }

    @Test fun disconnectTwiceDiscardsTurnAndBufferedAudio() {
        val wire = Wire("desk", "room")
        val audio = Audio(16000) { fail("unexpected failure") }
        wire.wake("manual")
        assertTrue(wire.turn.isNotEmpty())
        val frame = ByteArray(640)
        assertTrue(audio.play(frame))
        repeat(2) {
            wire.disconnect(audio)
            assertEquals("", wire.turn)
            assertEquals(Face.IDLE, wire.state)
            assertFalse(audio.play(frame))
        }
    }

    @Test fun unpluggingClearsFullLatchWithoutCoolingOrRestoringMotion() {
        val policy = KioskBattery()
        policy.update(true, 100, 420, true)
        policy.update(true, 99, 411, false)
        assertFalse(policy.budget(prefs, false, false).vision)
        policy.update(true, 99, 410, true)
        assertEquals("", policy.warning())
        assertEquals(prefs, policy.budget(prefs, false, false))
    }

    @Test fun boundedReadOnlyFrameStripsMetadataAndRejectsEmptyScans() {
        val header = byteArrayOf(-1, -40, -1, -38, 0, 8, 1, 1, 0, 0, 63, 0)
        val end = byteArrayOf(-1, -39)
        val comment = byteArrayOf(-1, -2, 0, 5, 65, 66, 67)
        val pixels = byteArrayOf(7, -1, 0, 8)
        val frame = header + pixels + comment + end
        val buffer = ByteBuffer.wrap(comment + frame + comment, comment.size, frame.size)
        assertArrayEquals(header + pixels + end, snapshotForDelivery(buffer.asReadOnlyBuffer()))
        assertNull(snapshotForDelivery(ByteBuffer.wrap(header + comment + end)))
    }
}
